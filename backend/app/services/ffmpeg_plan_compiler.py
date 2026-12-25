"""Deterministic AssemblyPlan -> ffmpeg filter_complex compiler and executor.

Commercial-grade render backend for KNIFE-14 ``AssemblyPlan`` (W233 /
COMMERCIAL-SPRINT-2). This module compiles a verified plan into one
deterministic ffmpeg invocation and optionally executes it.

Contract highlights (all fail-closed):

- **Pure deterministic compilation.** ``compile_assembly_plan_to_ffmpeg``
  receives an ``AssemblyPlan``, a ``media_path_map`` (clip ``media_ref`` ->
  local file path) and an ``output_path``, and returns a ``list[str]`` argv.
  It never builds a shell string; the caller must execute with
  ``shell=False``. Two compilations of the same inputs always yield the same
  argv (fixed option order, 6-decimal second formatting, no locale/time
  dependence).
- **Trim.** Every segment is cut precisely with ``trim=start=S:end=E`` +
  ``setpts=PTS-STARTPTS`` (video) and ``atrim`` + ``asetpts=PTS-STARTPTS``
  (audio/music) from the plan's ``source_in_ms``/``source_out_ms``.
- **Concat and transitions.** Segments on one video track are joined with
  ``concat`` when the incoming segment declares ``transition="cut"``. A
  whitelisted ``xfade`` transition name with ``transition_duration_ms > 0``
  renders a crossfade. Boundary convention (documented deviation): the
  boundary transition between segment i-1 and i is owned by the *incoming*
  segment i and is carved into both declared ranges, so only frames within
  ``[source_in_ms, source_out_ms)`` are ever read and the rendered duration
  is ``sum(durations) - sum(transition durations)``. Audio boundaries use
  ``acrossfade`` under the same convention. Unknown transition names, or
  ``cut`` with a non-zero duration, fail closed.
- **Audio mixing.** Audio tracks are mixed in parallel with
  ``amix=normalize=0`` after per-track sequencing; music segments act as BGM
  layers (default volume 0.22, mirroring the KNIFE-14 built-in adapter) and
  support optional sidechain ducking (``sidechaincompress``) against the
  mixed voice track. Ducking without a voice track fails closed.
- **Subtitles.** Text-based subtitle segments are rendered from a
  deterministically generated SRT sidecar. ``burn_subtitles=True`` burns it
  via the ``subtitles`` filter with strict filtergraph escaping; otherwise
  the SRT stays a sidecar and the video is untouched.
- **Security.** Paths are validated for control characters (including NUL)
  before any filesystem access, must exist as regular files (inputs),
  must live in an existing directory with an ``.mp4`` suffix and not already
  exist (output). Everything is passed as argv elements with
  ``subprocess.run(..., shell=False)``.

The compiler assumes the plan object was produced (and therefore pin-verified)
by ``app.services.studio_assembly.build_plan_from_pin``; it independently
re-verifies the plan digest and segment structure, but never re-reads the
timeline database. Import has no hard ffmpeg dependency; the binary is only
resolved at execution time.
"""

from __future__ import annotations

import hashlib
import math
import os
import shutil
import subprocess
import time
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.services.studio_assembly import AssemblyPlan, compute_plan_digest

FFMPEG_COMPILER_VERSION = 1

#: xfade transition names this compiler is allowed to emit. Anything else
#: (including a non-zero duration on "cut") fails closed.
XFADE_TRANSITIONS = frozenset(
    {
        "fade",
        "fadeblack",
        "fadewhite",
        "dissolve",
        "wipeleft",
        "wiperight",
        "wipeup",
        "wipedown",
        "slideleft",
        "slideright",
        "slideup",
        "slidedown",
        "circleopen",
        "circleclose",
        "radial",
        "smoothleft",
        "smoothright",
        "smoothup",
        "smoothdown",
        "pixelize",
        "distance",
        "hblur",
    }
)

_MUSIC_DEFAULT_VOLUME = 0.22  # mirrors the KNIFE-14 built-in adapter default
_AUDIO_SAMPLE_RATE = 48000

#: Largest single timeline gap ``fill_gaps=True`` may bridge (black frame +
#: silence). Larger gaps fail closed instead of silently padding long pauses.
MAX_GAP_FILL_MS = 30_000
_STDERR_TAIL_CHARS = 4000

_FILTER_ESCAPE_CHARS = "\\'\":[];,"


class FFmpegPlanCompilerError(Exception):
    """Base error with a stable machine-readable ``code``."""

    code = "FFMPEG_PLAN_COMPILER_ERROR"

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        if code:
            self.code = code


class FFmpegPlanInvalidError(FFmpegPlanCompilerError, ValueError):
    """Plan structure is not representable by this compiler (fail-closed)."""

    code = "FFMPEG_PLAN_INVALID"


class FFmpegPlanIntegrityError(FFmpegPlanCompilerError):
    """Plan digest re-verification failed; compilation refused."""

    code = "FFMPEG_PLAN_INTEGRITY_FAILED"


class FFmpegMediaRefError(FFmpegPlanCompilerError, LookupError):
    """A media_ref is missing from the map or resolves to an invalid file."""

    code = "FFMPEG_MEDIA_REF_UNRESOLVED"


class FFmpegBinaryNotFoundError(FFmpegPlanCompilerError, RuntimeError):
    """The ffmpeg executable could not be located; execution refused."""

    code = "FFMPEG_BINARY_NOT_FOUND"


class FFmpegRenderError(FFmpegPlanCompilerError, RuntimeError):
    """ffmpeg exited non-zero."""

    code = "FFMPEG_RENDER_FAILED"


class FFmpegRenderTimeoutError(FFmpegRenderError):
    """ffmpeg exceeded the configured timeout."""

    code = "FFMPEG_RENDER_TIMEOUT"


@dataclass(frozen=True)
class FFmpegRenderEvidence:
    """Honest render evidence for one real ffmpeg execution."""

    output_path: str
    size_bytes: int
    sha256: str
    elapsed_sec: float
    exit_code: int
    ffmpeg_binary: str
    argv: tuple[str, ...]
    stderr_tail: str
    planned_total_duration_ms: int
    expected_duration_ms: int
    subtitle_sidecar_path: str | None
    real_ffmpeg_render: bool = True


# ---------------------------------------------------------------------------
# path / value validation helpers
# ---------------------------------------------------------------------------

def _check_no_control_chars(value: str, field: str, *, allow: str = "") -> str:
    for ch in value:
        if ch in allow:
            continue
        if unicodedata.category(ch) == "Cc" or ch == "\x00":
            raise FFmpegPlanInvalidError(f"{field} contains a control character; refusing")
    return value


def _clean_path_value(value: Any, field: str) -> Path:
    if isinstance(value, Path):
        raw = os.fspath(value)
    elif isinstance(value, str):
        raw = value
    else:
        raise FFmpegPlanInvalidError(f"{field} must be a str or Path, got {type(value).__name__}")
    if not raw.strip():
        raise FFmpegPlanInvalidError(f"{field} must not be empty")
    _check_no_control_chars(raw, field)
    return Path(raw)


def _validate_media_file(value: Any, field: str) -> Path:
    path = _clean_path_value(value, field)
    if not path.is_file():
        raise FFmpegMediaRefError(f"{field} is not an existing file: {path}")
    return path


def _validate_output_path(value: Any) -> Path:
    path = _clean_path_value(value, "output_path")
    if path.suffix.lower() != ".mp4":
        raise FFmpegPlanInvalidError(
            f"output_path must end with .mp4 (contract: MP4 output), got: {path.name}"
        )
    if not path.parent.is_dir():
        raise FFmpegMediaRefError(f"output directory does not exist: {path.parent}")
    if path.exists():
        raise FFmpegMediaRefError(
            f"output_path already exists; refusing to overwrite (fail-closed): {path}"
        )
    return path


def _escape_filter_value(text: str) -> str:
    """Escape one value embedded in a filter_complex string.

    Backslash-prefixing the escape set satisfies both ffmpeg escaping levels:
    the filtergraph scanner (``[ ] , ;``) and the filter option parser
    (``\\ ' :``).
    """
    return "".join("\\" + ch if ch in _FILTER_ESCAPE_CHARS else ch for ch in text)


def _escape_filter_path(path: Path) -> str:
    return _escape_filter_value(os.fspath(path).replace("\\", "/"))


def _sec(ms: int) -> str:
    """Deterministic milliseconds -> seconds formatting (6 decimals)."""
    return f"{int(ms) / 1000.0:.6f}"


def _finite_float(value: Any, field: str, *, minimum: float, maximum: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise FFmpegPlanInvalidError(f"{field} must be a number in [{minimum}, {maximum}]")
    value = float(value)
    if not minimum <= value <= maximum:
        raise FFmpegPlanInvalidError(f"{field} must be in [{minimum}, {maximum}], got {value}")
    return value


# ---------------------------------------------------------------------------
# plan validation
# ---------------------------------------------------------------------------

def _validate_segment_common(seg: Mapping[str, Any], kind: str) -> tuple[int, int, int]:
    try:
        source_in = int(seg["source_in_ms"])
        source_out = int(seg["source_out_ms"])
        timeline_start = int(seg["timeline_start_ms"])
        declared = int(seg["duration_ms"])
    except (KeyError, TypeError, ValueError) as exc:
        raise FFmpegPlanInvalidError(f"{kind} segment missing/invalid numeric fields: {exc}") from exc
    if source_out <= source_in:
        raise FFmpegPlanInvalidError(
            f"{kind} seq={seg.get('seq')} source_out_ms must exceed source_in_ms"
        )
    if declared != source_out - source_in:
        raise FFmpegPlanInvalidError(
            f"{kind} seq={seg.get('seq')} duration_ms != source_out_ms - source_in_ms"
        )
    if timeline_start < 0:
        raise FFmpegPlanInvalidError(f"{kind} seq={seg.get('seq')} timeline_start_ms is negative")
    return source_in, source_out, timeline_start


def _validate_transition(seg: Mapping[str, Any], kind: str) -> tuple[str, int]:
    transition = str(seg.get("transition") or "cut")
    duration = int(seg.get("transition_duration_ms") or 0)
    if duration < 0:
        raise FFmpegPlanInvalidError(f"{kind} seq={seg.get('seq')} negative transition_duration_ms")
    if transition == "cut":
        if duration != 0:
            raise FFmpegPlanInvalidError(
                f"{kind} seq={seg.get('seq')} declares cut with transition_duration_ms={duration}; "
                "cut must carry duration 0"
            )
        return transition, duration
    if transition not in XFADE_TRANSITIONS:
        raise FFmpegPlanInvalidError(
            f"{kind} seq={seg.get('seq')} unsupported transition {transition!r}; "
            f"allowed: cut + {sorted(XFADE_TRANSITIONS)}"
        )
    if duration == 0:
        raise FFmpegPlanInvalidError(
            f"{kind} seq={seg.get('seq')} xfade transition {transition!r} needs transition_duration_ms > 0"
        )
    return transition, duration


def _require_contiguous(segments: list[Mapping[str, Any]], kind: str, track_index: int) -> None:
    for prev, nxt in zip(segments, segments[1:]):
        prev_end = int(prev["timeline_start_ms"]) + int(prev["duration_ms"])
        if int(nxt["timeline_start_ms"]) != prev_end:
            raise FFmpegPlanInvalidError(
                f"{kind}:{track_index} timeline gap/overlap at seq={nxt.get('seq')} "
                f"(expected start {prev_end}, got {nxt.get('timeline_start_ms')}); "
                "unfilled gaps are not representable - split or trim the plan"
            )


def _seg_int(seg: Mapping[str, Any], field: str, kind: str) -> int:
    """Strict finite int-like field for gap math (NaN/inf/bool/non-number fail closed)."""
    try:
        value = seg[field]
    except (KeyError, TypeError) as exc:
        raise FFmpegPlanInvalidError(
            f"{kind} seq={seg.get('seq')} missing numeric field {field}"
        ) from exc
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise FFmpegPlanInvalidError(
            f"{kind} seq={seg.get('seq')} {field} must be a number, got {type(value).__name__}"
        )
    if isinstance(value, float) and not math.isfinite(value):
        raise FFmpegPlanInvalidError(
            f"{kind} seq={seg.get('seq')} {field} must be finite, got {value!r}"
        )
    return int(value)


def _collect_gap_fills(
    segments: list[Mapping[str, Any]], kind: str, track_index: int
) -> dict[int, int]:
    """Return ``{next_segment_index: gap_ms}`` for every positive timeline hole.

    A leading hole (first segment starts after 0) is keyed by index 0. Overlaps
    and gaps above ``MAX_GAP_FILL_MS`` fail closed; callers only use this when
    ``fill_gaps=True``.
    """
    if not segments:
        return {}
    fills: dict[int, int] = {}
    first_start = _seg_int(segments[0], "timeline_start_ms", kind)
    if first_start < 0:
        raise FFmpegPlanInvalidError(
            f"{kind}:{track_index} timeline gap/overlap at seq={segments[0].get('seq')} "
            f"(expected start 0, got {first_start}); overlaps are not fillable"
        )
    if first_start > 0:
        if first_start > MAX_GAP_FILL_MS:
            raise FFmpegPlanInvalidError(
                f"{kind}:{track_index} leading gap {first_start}ms exceeds "
                f"MAX_GAP_FILL_MS={MAX_GAP_FILL_MS}; refusing to pad"
            )
        fills[0] = first_start
    for idx, (prev, nxt) in enumerate(zip(segments, segments[1:]), start=1):
        prev_end = _seg_int(prev, "timeline_start_ms", kind) + _seg_int(prev, "duration_ms", kind)
        nxt_start = _seg_int(nxt, "timeline_start_ms", kind)
        gap = nxt_start - prev_end
        if gap < 0:
            raise FFmpegPlanInvalidError(
                f"{kind}:{track_index} timeline gap/overlap at seq={nxt.get('seq')} "
                f"(expected start {prev_end}, got {nxt_start}); overlaps are not fillable"
            )
        if gap > 0:
            if gap > MAX_GAP_FILL_MS:
                raise FFmpegPlanInvalidError(
                    f"{kind}:{track_index} gap {gap}ms at seq={nxt.get('seq')} exceeds "
                    f"MAX_GAP_FILL_MS={MAX_GAP_FILL_MS}; refusing to pad"
                )
            fills[idx] = gap
    return fills


def _validate_plan_structure(plan: AssemblyPlan, *, fill_gaps: bool = False) -> None:
    if not isinstance(plan, AssemblyPlan):
        raise FFmpegPlanInvalidError("plan must be an AssemblyPlan from app.services.studio_assembly")
    if compute_plan_digest(plan.to_dict()) != plan.digest:
        raise FFmpegPlanIntegrityError(
            "plan digest mismatch; refusing to render a tampered plan"
        )

    videos = list(plan.video_segments)
    if not videos:
        raise FFmpegPlanInvalidError("plan has no video segments")
    video_tracks = {int(seg["track_index"]) for seg in videos}
    if len(video_tracks) > 1:
        raise FFmpegPlanInvalidError(
            f"plan uses multiple video tracks {sorted(video_tracks)}; multi-track video "
            "compositing is not representable by this compiler"
        )
    if fill_gaps:
        _collect_gap_fills(videos, "video", int(videos[0]["track_index"]))
    else:
        _require_contiguous(videos, "video", int(videos[0]["track_index"]))

    for kind, segments in (
        ("audio", plan.audio_segments),
        ("music", plan.music_segments),
    ):
        by_track: dict[int, list[Mapping[str, Any]]] = {}
        for seg in segments:
            by_track.setdefault(int(seg["track_index"]), []).append(seg)
        for track_index, segs in by_track.items():
            if fill_gaps:
                _collect_gap_fills(segs, kind, track_index)
            else:
                _require_contiguous(segs, kind, track_index)

    for seg in plan.subtitle_segments:
        text = str((seg.get("properties") or {}).get("text") or seg.get("label") or "").strip()
        if not text:
            raise FFmpegPlanInvalidError(
                f"subtitle seq={seg.get('seq')} has no text (properties.text/label)"
            )
        _check_no_control_chars(text.replace("\r", ""), "subtitle text", allow="\n")


def _validate_ducking(value: Any) -> dict[str, float] | None:
    if value in (None, "", False):
        return None
    if value is True:
        return {"threshold": 0.05, "ratio": 6.0, "attack": 25.0, "release": 300.0}
    if not isinstance(value, Mapping):
        raise FFmpegPlanInvalidError("music properties.ducking must be a boolean or an object")
    out: dict[str, float] = {"threshold": 0.05, "ratio": 6.0, "attack": 25.0, "release": 300.0}
    for key, lo, hi in (
        ("threshold", 0.0, 1.0),
        ("ratio", 1.0, 64.0),
        ("attack", 0.01, 2000.0),
        ("release", 1.0, 10000.0),
    ):
        if key in value:
            out[key] = _finite_float(value[key], f"ducking.{key}", minimum=lo, maximum=hi)
    return out


# ---------------------------------------------------------------------------
# segment chain builders
# ---------------------------------------------------------------------------

def _video_segment_chain(
    input_index: int,
    seg: Mapping[str, Any],
    label: str,
    *,
    width: int,
    height: int,
    fps: int,
) -> str:
    return (
        f"[{input_index}:v]trim=start={_sec(seg['source_in_ms'])}:end={_sec(seg['source_out_ms'])},"
        f"setpts=PTS-STARTPTS,"
        f"scale=w={width}:h={height}:flags=lanczos,fps={fps},setsar=1,format=yuv420p[{label}]"
    )


def _audio_segment_chain(
    input_index: int, seg: Mapping[str, Any], label: str, *, volume: float
) -> str:
    return (
        f"[{input_index}:a]atrim=start={_sec(seg['source_in_ms'])}:end={_sec(seg['source_out_ms'])},"
        f"asetpts=PTS-STARTPTS,"
        f"aformat=sample_rates={_AUDIO_SAMPLE_RATE}:channel_layouts=stereo,"
        f"volume={volume:.6f}[{label}]"
    )


def _join_chain(
    parts: list[str],
    labels: list[str],
    durations: list[int],
    *,
    kind: str,
    boundaries: list[tuple[str, int]],
    audio: bool,
) -> str:
    """Join per-segment labels sequentially honoring cut/xfade boundaries.

    Returns the final label. ``boundaries[i-1]`` is the transition declared by
    the incoming segment i (carve convention, see module docstring). When a
    non-cut boundary is reached, any pending run of two or more segments is
    first merged with ``concat``, then chained with ``xfade`` (video) or
    ``acrossfade`` (audio).
    """
    acc = durations[0]
    pending: list[str] = [labels[0]]
    group_seq = 0

    def merge_pending() -> str:
        nonlocal group_seq, pending
        if len(pending) == 1:
            return pending[0]
        group_seq += 1
        merged = f"{kind}_group_{group_seq}"
        v = "0" if audio else "1"
        a = "1" if audio else "0"
        parts.append(
            f"{''.join('[' + lab + ']' for lab in pending)}"
            f"concat=n={len(pending)}:v={v}:a={a}[{merged}]"
        )
        pending = [merged]
        return merged

    for i, seg_label in enumerate(labels[1:], start=1):
        transition, t_ms = boundaries[i - 1]
        if transition == "cut":
            pending.append(seg_label)
            acc += durations[i]
            continue
        merged = merge_pending()
        offset = acc - t_ms
        if offset < 0:
            raise FFmpegPlanInvalidError(
                f"{kind} boundary {i}: transition {t_ms}ms exceeds accumulated duration {acc}ms"
            )
        group_seq += 1
        chained = f"{kind}_xfade_{group_seq}"
        if audio:
            parts.append(
                f"[{merged}][{seg_label}]acrossfade=d={_sec(t_ms)}:c1=tri:c2=tri[{chained}]"
            )
        else:
            parts.append(
                f"[{merged}][{seg_label}]xfade=transition={transition}:"
                f"duration={_sec(t_ms)}:offset={_sec(offset)}[{chained}]"
            )
        pending = [chained]
        acc = acc + durations[i] - t_ms
    return merge_pending()


# ---------------------------------------------------------------------------
# compiler
# ---------------------------------------------------------------------------

def _expected_render_duration_ms(plan: AssemblyPlan, *, extra_fill_ms: int = 0) -> int:
    """Rendered video-track duration: sum(video durations) - sum(video transitions).

    ``extra_fill_ms`` adds gap-filler (black frame) durations when
    ``fill_gaps=True``; each real transition still carves once.
    """
    videos = list(plan.video_segments)
    total = sum(int(seg["duration_ms"]) for seg in videos)
    total -= sum(int(seg.get("transition_duration_ms") or 0) for seg in videos[1:])
    return total + int(extra_fill_ms)


def _video_gap_fill_chain(
    input_index: int, gap_ms: int, label: str, *, width: int, height: int, fps: int
) -> str:
    """Black-frame filler for one video gap (lavfi ``color`` input, trimmed)."""
    return (
        f"[{input_index}:v]trim=start=0.000000:end={_sec(gap_ms)},"
        f"setpts=PTS-STARTPTS,"
        f"scale=w={width}:h={height}:flags=lanczos,fps={fps},setsar=1,format=yuv420p[{label}]"
    )


def _audio_gap_fill_chain(input_index: int, gap_ms: int, label: str, *, volume: float) -> str:
    """Silence filler for one audio/music gap (lavfi ``anullsrc`` input, trimmed)."""
    return (
        f"[{input_index}:a]atrim=start=0.000000:end={_sec(gap_ms)},"
        f"asetpts=PTS-STARTPTS,"
        f"aformat=sample_rates={_AUDIO_SAMPLE_RATE}:channel_layouts=stereo,"
        f"volume={volume:.6f}[{label}]"
    )


def compile_assembly_plan_to_ffmpeg(
    plan: AssemblyPlan,
    media_path_map: Mapping[str, Any],
    output_path: Any,
    *,
    ffmpeg_binary: str = "ffmpeg",
    target_width: int = 1920,
    target_height: int = 1080,
    target_fps: int = 30,
    burn_subtitles: bool = True,
    subtitle_path: Any = None,
    fill_gaps: bool = False,
) -> list[str]:
    """Compile a verified ``AssemblyPlan`` into one deterministic ffmpeg argv.

    Returns a ``list[str]`` meant for ``subprocess.run(..., shell=False)``.
    Raises (fail-closed) on: digest mismatch, multi-video-track plans, timeline
    gaps, unknown transitions, missing/invalid media files, bad output path,
    invalid volumes/ducking, or subtitles needing a burn path that is absent.
    With ``fill_gaps=False`` (default) any timeline hole is refused exactly as
    before; with ``True`` each hole (including a leading one) up to
    ``MAX_GAP_FILL_MS`` is bridged by a black-frame / silence filler and
    overlaps still fail closed.
    """
    _validate_plan_structure(plan, fill_gaps=fill_gaps)

    # fail-closed: media refs must be strings without control characters
    for ref in plan.media_refs:
        if not isinstance(ref, str):
            raise FFmpegPlanInvalidError(f"media_ref must be a str, got {type(ref).__name__}")
        _check_no_control_chars(ref, f"media_ref {ref!r}")

    out_path = _validate_output_path(output_path)
    if target_width < 2 or target_height < 2 or target_width % 2 or target_height % 2:
        raise FFmpegPlanInvalidError("target_width/height must be even integers >= 2")
    if not 1 <= int(target_fps) <= 240:
        raise FFmpegPlanInvalidError("target_fps must be an integer in [1, 240]")

    # media resolution: every planned ref must map to an existing file
    missing = [ref for ref in plan.media_refs if ref not in media_path_map]
    if missing:
        raise FFmpegMediaRefError(
            f"media_path_map is missing {len(missing)} referenced media_ref(s): {missing}"
        )
    resolved: dict[str, Path] = {
        ref: _validate_media_file(media_path_map[ref], f"media file for {ref!r}")
        for ref in plan.media_refs
    }

    # subtitle burn target
    burn_filter: str | None = None
    side_reference: Path | None = None
    if plan.subtitle_segments:
        if subtitle_path is None:
            raise FFmpegPlanInvalidError(
                "plan has subtitle segments; subtitle_path (SRT/ASS) is required"
            )
        side_reference = _clean_path_value(subtitle_path, "subtitle_path")
        if side_reference.suffix.lower() not in (".srt", ".ass"):
            raise FFmpegPlanInvalidError(
                f"subtitle_path must be an .srt or .ass file, got: {side_reference.name}"
            )
        if not side_reference.is_file():
            raise FFmpegMediaRefError(f"subtitle file does not exist: {side_reference}")
        if burn_subtitles:
            burn_filter = f"subtitles=filename='{_escape_filter_path(side_reference)}'"

    # deterministic input registration (first-use order over the sorted plan)
    input_index: dict[str, int] = {}
    argv: list[str] = [ffmpeg_binary, "-nostdin", "-hide_banner", "-loglevel", "error"]
    _input_counter = {"next": 0}

    def _alloc_input() -> int:
        idx = _input_counter["next"]
        _input_counter["next"] += 1
        return idx

    def register(ref: str) -> int:
        path_str = os.fspath(resolved[ref])
        if path_str not in input_index:
            input_index[path_str] = _alloc_input()
            argv.extend(["-i", path_str])
        return input_index[path_str]

    def register_lavfi(spec: str) -> int:
        """Register a lavfi virtual input (gap fillers only); returns its index."""
        idx = _alloc_input()
        argv.extend(["-f", "lavfi", "-i", spec])
        return idx

    parts: list[str] = []

    # ---- video track ----
    videos = list(plan.video_segments)
    video_fills = _collect_gap_fills(videos, "video", int(videos[0]["track_index"])) if fill_gaps else {}
    video_labels: list[str] = []
    video_durations: list[int] = []
    video_boundaries: list[tuple[str, int]] = []
    _fill_seq = 0
    _real_seen = 0
    for seg_idx, seg in enumerate(videos):
        if seg_idx in video_fills:
            _fill_seq += 1
            gap_ms = video_fills[seg_idx]
            label = f"gapf_v{_fill_seq}"
            idx = register_lavfi(
                f"color=c=black:size={int(target_width)}x{int(target_height)}:"
                f"rate={int(target_fps)}:duration={_sec(gap_ms)}"
            )
            parts.append(
                _video_gap_fill_chain(
                    idx, gap_ms, label, width=int(target_width),
                    height=int(target_height), fps=int(target_fps),
                )
            )
            video_labels.append(label)
            video_durations.append(gap_ms)
            if video_labels[:-1]:  # filler after a real segment: cut boundary
                video_boundaries.append(("cut", 0))
        _validate_segment_common(seg, "video")
        idx = register(seg["media_ref"])
        label = f"v{int(seg['seq'])}"
        parts.append(
            _video_segment_chain(
                idx, seg, label, width=int(target_width), height=int(target_height), fps=int(target_fps)
            )
        )
        video_labels.append(label)
        video_durations.append(int(seg["duration_ms"]))
        _real_seen += 1
        if _real_seen > 1:  # boundary owned by this incoming segment (first real seg: cut)
            video_boundaries.append(_validate_transition(seg, "video"))
        elif video_labels[:-1]:  # leading filler -> first real segment is a cut
            video_boundaries.append(("cut", 0))
    video_final = _join_chain(
        parts,
        video_labels,
        video_durations,
        kind="v",
        boundaries=video_boundaries,
        audio=False,
    )
    expected_duration_ms = _expected_render_duration_ms(
        plan, extra_fill_ms=sum(video_fills.values())
    )
    if expected_duration_ms <= 0:
        raise FFmpegPlanInvalidError("transitions consume the entire timeline; nothing to render")

    if burn_filter:
        burned = "vout"
        parts.append(f"[{video_final}]{burn_filter}[{burned}]")
        video_final = burned
    video_out_label = video_final

    # ---- voice (audio) tracks ----
    voice_labels: list[str] = []
    voice_by_track: dict[int, list[Mapping[str, Any]]] = {}
    for seg in plan.audio_segments:
        voice_by_track.setdefault(int(seg["track_index"]), []).append(seg)
    for track_index in sorted(voice_by_track):
        segs = voice_by_track[track_index]
        fills = _collect_gap_fills(segs, "audio", track_index) if fill_gaps else {}
        labels: list[str] = []
        durations: list[int] = []
        boundaries: list[tuple[str, int]] = []
        _fill_seq = 0
        _real_seen = 0
        for seg_idx, seg in enumerate(segs):
            if seg_idx in fills:
                _fill_seq += 1
                gap_ms = fills[seg_idx]
                label = f"gapf_a{track_index}_{_fill_seq}"
                idx = register_lavfi("anullsrc=r=48000:cl=stereo")
                parts.append(_audio_gap_fill_chain(idx, gap_ms, label, volume=1.0))
                labels.append(label)
                durations.append(gap_ms)
                if labels[:-1]:
                    boundaries.append(("cut", 0))
            _validate_segment_common(seg, "audio")
            idx = register(seg["media_ref"])
            volume_raw = (seg.get("properties") or {}).get("volume", 1.0)
            volume = _finite_float(volume_raw, f"audio seq={seg.get('seq')} properties.volume", minimum=0.0, maximum=1.0)
            label = f"a{int(seg['seq'])}"
            parts.append(_audio_segment_chain(idx, seg, label, volume=volume))
            labels.append(label)
            durations.append(int(seg["duration_ms"]))
            _real_seen += 1
            if _real_seen > 1:
                boundaries.append(_validate_transition(seg, "audio"))
            elif labels[:-1]:
                boundaries.append(("cut", 0))
        track_final = _join_chain(
            parts, labels, durations, kind=f"a{track_index}", boundaries=boundaries, audio=True
        )
        voice_labels.append(track_final)

    # ---- music (BGM) tracks ----
    music_by_track: dict[int, list[Mapping[str, Any]]] = {}
    for seg in plan.music_segments:
        music_by_track.setdefault(int(seg["track_index"]), []).append(seg)
    music_labels: list[str] = []
    ducking: dict[str, float] | None = None
    for track_index in sorted(music_by_track):
        segs = music_by_track[track_index]
        fills = _collect_gap_fills(segs, "music", track_index) if fill_gaps else {}
        labels: list[str] = []
        durations: list[int] = []
        boundaries: list[tuple[str, int]] = []
        _fill_seq = 0
        _real_seen = 0
        for seg_idx, seg in enumerate(segs):
            if seg_idx in fills:
                _fill_seq += 1
                gap_ms = fills[seg_idx]
                label = f"gapf_m{track_index}_{_fill_seq}"
                idx = register_lavfi("anullsrc=r=48000:cl=stereo")
                parts.append(_audio_gap_fill_chain(idx, gap_ms, label, volume=1.0))
                labels.append(label)
                durations.append(gap_ms)
                if labels[:-1]:
                    boundaries.append(("cut", 0))
            _validate_segment_common(seg, "music")
            idx = register(seg["media_ref"])
            props = seg.get("properties") or {}
            volume_raw = props.get("volume", _MUSIC_DEFAULT_VOLUME)
            volume = _finite_float(volume_raw, f"music seq={seg.get('seq')} properties.volume", minimum=0.0, maximum=1.0)
            track_duck = _validate_ducking(props.get("ducking"))
            if track_duck is not None:
                if ducking is not None:
                    raise FFmpegPlanInvalidError(
                        "multiple music segments request ducking; only one sidechain is representable"
                    )
                ducking = track_duck
            label = f"m{int(seg['seq'])}"
            parts.append(_audio_segment_chain(idx, seg, label, volume=volume))
            labels.append(label)
            durations.append(int(seg["duration_ms"]))
            _real_seen += 1
            if _real_seen > 1:
                boundaries.append(_validate_transition(seg, "music"))
            elif labels[:-1]:
                boundaries.append(("cut", 0))
        track_final = _join_chain(
            parts, labels, durations, kind=f"m{track_index}", boundaries=boundaries, audio=True
        )
        music_labels.append(track_final)

    # ---- audio mixdown ----
    audio_out: str | None = None
    voice_mix: str | None = None
    if len(voice_labels) == 1:
        voice_mix = voice_labels[0]
    elif voice_labels:
        voice_mix = "voice_mix"
        parts.append(
            f"{''.join('[' + lab + ']' for lab in voice_labels)}"
            f"amix=inputs={len(voice_labels)}:duration=longest:normalize=0[voice_mix]"
        )

    bgm_final: str | None = None
    if len(music_labels) == 1:
        bgm_final = music_labels[0]
    elif music_labels:
        bgm_final = "bgm_mix"
        parts.append(
            f"{''.join('[' + lab + ']' for lab in music_labels)}"
            f"amix=inputs={len(music_labels)}:duration=longest:normalize=0[bgm_mix]"
        )

    if ducking is not None:
        if voice_mix is None:
            raise FFmpegPlanInvalidError(
                "music ducking requested but the plan declares no audio (voice) track; "
                "sidechaincompress has no sidechain source"
            )
        ducked = "bgm_ducked"
        parts.append(
            f"[{bgm_final}][{voice_mix}]sidechaincompress="
            f"threshold={ducking['threshold']:.6f}:ratio={ducking['ratio']:.6f}:"
            f"attack={ducking['attack']:.2f}:release={ducking['release']:.2f}[{ducked}]"
        )
        bgm_final = ducked

    if voice_mix and bgm_final:
        audio_out = "aout"
        parts.append(
            f"[{voice_mix}][{bgm_final}]amix=inputs=2:duration=longest:normalize=0[aout]"
        )
    elif voice_mix:
        audio_out = "aout"
        parts.append(f"[{voice_mix}]anull[aout]")
    elif bgm_final:
        audio_out = "aout"
        parts.append(f"[{bgm_final}]anull[aout]")

    argv.extend(["-filter_complex", ";".join(parts)])
    argv.extend(["-map", f"[{video_out_label}]"])
    if audio_out:
        argv.extend(["-map", f"[{audio_out}]"])
    argv.extend(
        [
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "20",
            "-pix_fmt",
            "yuv420p",
        ]
    )
    if audio_out:
        argv.extend(["-c:a", "aac", "-b:a", "192k", "-ar", str(_AUDIO_SAMPLE_RATE)])
    argv.extend(["-movflags", "+faststart", os.fspath(out_path)])
    return argv


# ---------------------------------------------------------------------------
# SRT generation (deterministic)
# ---------------------------------------------------------------------------

def _srt_timecode(ms: int) -> str:
    ms = max(0, int(ms))
    hours, rem = divmod(ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    seconds, millis = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"


def build_srt_from_plan(plan: AssemblyPlan) -> str:
    """Deterministic SRT text from the plan's subtitle segments."""
    lines: list[str] = []
    for index, seg in enumerate(plan.subtitle_segments, start=1):
        text = str((seg.get("properties") or {}).get("text") or seg.get("label") or "").strip()
        if not text:
            raise FFmpegPlanInvalidError(f"subtitle seq={seg.get('seq')} has no text")
        _check_no_control_chars(text.replace("\r", ""), "subtitle text", allow="\n")
        text = "".join(ch for ch in text.replace("\r\n", "\n").replace("\r", "\n") if unicodedata.category(ch) != "Cc" or ch == "\n")
        start = int(seg["timeline_start_ms"])
        end = int(seg["timeline_end_ms"])
        if end <= start:
            raise FFmpegPlanInvalidError(f"subtitle seq={seg.get('seq')} has non-positive duration")
        lines.append(f"{index}\n{_srt_timecode(start)} --> {_srt_timecode(end)}\n{text}\n")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# executor
# ---------------------------------------------------------------------------

def _resolve_ffmpeg_binary(ffmpeg_binary: str) -> str:
    _check_no_control_chars(ffmpeg_binary, "ffmpeg_binary")
    candidate = Path(ffmpeg_binary)
    if candidate.is_absolute() or os.sep in ffmpeg_binary or (os.altsep and os.altsep in ffmpeg_binary):
        if not candidate.is_file():
            raise FFmpegBinaryNotFoundError(f"ffmpeg binary not found at: {ffmpeg_binary}")
        return os.fspath(candidate)
    found = shutil.which(ffmpeg_binary)
    if not found:
        raise FFmpegBinaryNotFoundError(
            f"ffmpeg binary {ffmpeg_binary!r} not found on PATH; real render NOT attempted"
        )
    return found


def render_assembly_plan_with_ffmpeg(
    plan: AssemblyPlan,
    media_path_map: Mapping[str, Any],
    output_path: Any,
    *,
    ffmpeg_binary: str = "ffmpeg",
    timeout_sec: float = 600.0,
    target_width: int = 1920,
    target_height: int = 1080,
    target_fps: int = 30,
    burn_subtitles: bool = True,
    subtitle_path: Any = None,
    fill_gaps: bool = False,
) -> FFmpegRenderEvidence:
    """Execute one real ffmpeg render for a verified plan (fail-closed).

    Compiles the argv first (all validation happens before any process is
    spawned), generates the SRT sidecar when the plan declares subtitles,
    then runs ``subprocess.run(argv, shell=False, capture_output=True)``.
    Returns render evidence; never fakes success.
    """
    binary = _resolve_ffmpeg_binary(ffmpeg_binary)
    out_path = _validate_output_path(output_path)

    sidecar: Path | None = None
    if plan.subtitle_segments:
        if subtitle_path is not None:
            _clean_path_value(subtitle_path, "subtitle_path")
            sidecar = Path(subtitle_path)
            if sidecar.exists():
                raise FFmpegMediaRefError(
                    f"subtitle_path already exists; refusing to overwrite: {sidecar}"
                )
        else:
            sidecar = out_path.with_suffix(".srt")
            if sidecar.exists():
                raise FFmpegMediaRefError(
                    f"default subtitle sidecar already exists; refusing to overwrite: {sidecar}"
                )
        if not sidecar.parent.is_dir():
            raise FFmpegMediaRefError(
                f"subtitle sidecar directory does not exist: {sidecar.parent}"
            )
        sidecar.write_text(build_srt_from_plan(plan), encoding="utf-8", newline="\n")
    elif subtitle_path is not None:
        raise FFmpegPlanInvalidError(
            "subtitle_path given but the plan declares no subtitle segments"
        )

    argv = compile_assembly_plan_to_ffmpeg(
        plan,
        media_path_map,
        output_path,
        ffmpeg_binary=binary,
        target_width=target_width,
        target_height=target_height,
        target_fps=target_fps,
        burn_subtitles=burn_subtitles,
        subtitle_path=sidecar,
        fill_gaps=fill_gaps,
    )

    started = time.perf_counter()
    timed_out = False
    try:
        completed = subprocess.run(
            argv,
            shell=False,
            capture_output=True,
            timeout=float(timeout_sec),
            check=False,
        )
    except subprocess.TimeoutExpired:
        timed_out = True
        completed = None
    elapsed = time.perf_counter() - started

    stderr_tail = ""
    if completed is not None and completed.stderr:
        stderr_tail = completed.stderr.decode("utf-8", errors="replace")[-_STDERR_TAIL_CHARS:]

    if timed_out:
        out_path.unlink(missing_ok=True)
        raise FFmpegRenderTimeoutError(
            f"ffmpeg exceeded timeout of {timeout_sec}s after {elapsed:.3f}s; partial output removed",
            code="FFMPEG_RENDER_TIMEOUT",
        )
    assert completed is not None
    if completed.returncode != 0:
        out_path.unlink(missing_ok=True)
        raise FFmpegRenderError(
            f"ffmpeg exited with code {completed.returncode}; stderr tail: {stderr_tail}",
            code="FFMPEG_RENDER_FAILED",
        )
    if not out_path.is_file():
        raise FFmpegRenderError("ffmpeg exited 0 but produced no output file")

    size = out_path.stat().st_size
    digest = hashlib.sha256()
    with out_path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)

    return FFmpegRenderEvidence(
        output_path=os.fspath(out_path),
        size_bytes=size,
        sha256=digest.hexdigest(),
        elapsed_sec=round(elapsed, 3),
        exit_code=int(completed.returncode),
        ffmpeg_binary=binary,
        argv=tuple(argv),
        stderr_tail=stderr_tail,
        planned_total_duration_ms=int(plan.total_duration_ms),
        expected_duration_ms=_expected_render_duration_ms(plan),
        subtitle_sidecar_path=os.fspath(sidecar) if sidecar is not None else None,
    )


def make_pin_aware_ffmpeg_executor(
    media_path_map: Mapping[str, Any],
    output_path: Any,
    **kwargs: Any,
) -> Callable[[AssemblyPlan], FFmpegRenderEvidence]:
    """Build a sync executor injectable into ``StudioAssemblyService``.

    The returned callable has the pin-aware executor signature
    ``(plan) -> evidence`` expected by ``StudioAssemblyService.execute_plan``.
    """

    def _execute(plan: AssemblyPlan) -> FFmpegRenderEvidence:
        return render_assembly_plan_with_ffmpeg(plan, media_path_map, output_path, **kwargs)

    return _execute


__all__ = [
    "FFMPEG_COMPILER_VERSION",
    "MAX_GAP_FILL_MS",
    "FFmpegBinaryNotFoundError",
    "FFmpegMediaRefError",
    "FFmpegPlanCompilerError",
    "FFmpegPlanIntegrityError",
    "FFmpegPlanInvalidError",
    "FFmpegRenderError",
    "FFmpegRenderEvidence",
    "FFmpegRenderTimeoutError",
    "XFADE_TRANSITIONS",
    "build_srt_from_plan",
    "compile_assembly_plan_to_ffmpeg",
    "make_pin_aware_ffmpeg_executor",
    "render_assembly_plan_with_ffmpeg",
]
