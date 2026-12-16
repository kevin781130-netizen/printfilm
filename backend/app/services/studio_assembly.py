"""Studio assembly/export coordination layer (KNIFE-14).

This is the missing studio assembly entry (COMPONENT_OWNERSHIP section 2.2:
generic ffmpeg compose and drama episode compose existed, studio had no
assembly/export入口). It consumes KNIFE-12 ``TimelinePin`` snapshots behind
one unified contract for the studio / drama / project domains:

- **Mandatory pin verification.** Every plan starts from a ``TimelinePin``
  whose SHA-256 digest is re-verified (``verify_timeline_pin``) before any
  manifest content is trusted. A tampered or malformed pin fails closed -
  there is no silent downgrade to assembling from live timeline rows.
- **Deterministic AssemblyPlan.** Enabled video/audio/music/subtitle
  segments are extracted from the pinned manifest (``enabled=False`` clips
  are skipped but reported), normalized, validated again (structure,
  in/out ranges, same-track overlap), and frozen into a plan with its own
  SHA-256 digest over the canonical plan content. Rebuilding a plan from
  the same pin always yields the same digest, and later cut edits can
  never change a plan built from an existing pin.
- **Safe delegation.** ``execute_plan`` delegates to a caller-supplied
  (pin-aware) executor when given one. Without one, studio/project plans
  may use the built-in adapter onto the existing
  ``ffmpeg_compose.compose_project`` - but only when the plan is exactly
  representable by that executor (see ``build_ffmpeg_compose_request``);
  anything else raises ``AssemblyExecutionUnavailableError`` instead of
  silently drifting from the pin. The drama executor
  (``episode_compose.compose_episode_video``) assembles live fragment rows
  with no notion of in/out points, so it cannot consume a pin today;
  drama-domain execution therefore requires an injected pin-aware
  executor and otherwise fails closed. Existing compose callers are
  untouched.

Boundary: this module only reads pins/plans. It never writes timeline
rows, never modifies source media, and hard-depends on no ffmpeg binary
at import or plan time (the ffmpeg import is lazy, execution-time only).
Authorization: ``plan_for_pin`` scopes the pin lookup by ``project_id``
through the timeline service, so a cross-project pin_id is
indistinguishable from a missing one.
"""

from __future__ import annotations

import hashlib
import inspect
import json
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.models_timeline_v3 import TRACK_KINDS, TimelinePin
from app.services import timeline_v3 as timeline_service

ASSEMBLY_PLAN_SCHEMA_VERSION = 1
ASSEMBLY_DOMAINS = ("studio", "drama", "project")

MediaResolver = Callable[[str], "Path | str | None"]
PlanExecutor = Callable[["AssemblyPlan"], Any]


class AssemblyError(Exception):
    """Base error with a stable machine-readable ``code``."""

    code = "ASSEMBLY_ERROR"

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        if code:
            self.code = code


class AssemblyPinNotFoundError(AssemblyError, LookupError):
    """Pin missing, or not visible in the requested project (no existence leak)."""

    code = "ASSEMBLY_PIN_NOT_FOUND"


class AssemblyIntegrityError(AssemblyError):
    """Pin digest verification failed; planning/execution refused."""

    code = "ASSEMBLY_PIN_INTEGRITY_FAILED"


class AssemblyPlanValidationError(AssemblyError, ValueError):
    """Manifest content is structurally invalid for assembly."""

    code = "ASSEMBLY_PLAN_INVALID"


class AssemblyExecutionUnavailableError(AssemblyError, RuntimeError):
    """No faithful executor for this plan; refused instead of downgrading."""

    code = "ASSEMBLY_EXECUTION_UNAVAILABLE"


def compute_plan_digest(plan_content: dict[str, Any]) -> str:
    """SHA-256 over the canonical JSON encoding of an AssemblyPlan content dict."""
    canonical = json.dumps(plan_content, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class AssemblyPlan:
    """Immutable, deterministic assembly plan derived from one verified pin."""

    domain: str
    project_id: int
    pin_id: int | None
    pin_digest: str
    cut_name: str
    cut_version: int
    video_segments: tuple[dict[str, Any], ...]
    audio_segments: tuple[dict[str, Any], ...]
    music_segments: tuple[dict[str, Any], ...]
    subtitle_segments: tuple[dict[str, Any], ...]
    skipped_disabled: tuple[dict[str, Any], ...]
    media_refs: tuple[str, ...]
    total_duration_ms: int
    digest: str = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "digest", compute_plan_digest(self.to_dict()))

    def to_dict(self) -> dict[str, Any]:
        """Canonical plan content (the exact input hashed into ``digest``)."""
        return {
            "schema_version": ASSEMBLY_PLAN_SCHEMA_VERSION,
            "domain": self.domain,
            "project_id": int(self.project_id),
            "pin_id": self.pin_id,
            "pin_digest": self.pin_digest,
            "cut_name": self.cut_name,
            "cut_version": int(self.cut_version),
            "video_segments": deepcopy(list(self.video_segments)),
            "audio_segments": deepcopy(list(self.audio_segments)),
            "music_segments": deepcopy(list(self.music_segments)),
            "subtitle_segments": deepcopy(list(self.subtitle_segments)),
            "skipped_disabled": deepcopy(list(self.skipped_disabled)),
            "media_refs": list(self.media_refs),
            "total_duration_ms": int(self.total_duration_ms),
            "counts": {
                "video": len(self.video_segments),
                "audio": len(self.audio_segments),
                "music": len(self.music_segments),
                "subtitle": len(self.subtitle_segments),
                "skipped_disabled": len(self.skipped_disabled),
            },
        }


# ---------------------------------------------------------------------------
# manifest validation (defense in depth on top of digest verification)
# ---------------------------------------------------------------------------

def _clean_domain(value: Any) -> str:
    if value not in ASSEMBLY_DOMAINS:
        raise AssemblyPlanValidationError(
            f"domain must be one of {list(ASSEMBLY_DOMAINS)}, got {value!r}"
        )
    return str(value)


def _manifest_int(value: Any, field: str, *, minimum: int) -> int:
    if type(value) is not int or value < minimum:
        raise AssemblyPlanValidationError(f"manifest clip {field} must be an integer >= {minimum}")
    return value


def _manifest_str(clip: dict[str, Any], field: str) -> str:
    value = clip.get(field, "")
    if not isinstance(value, str):
        raise AssemblyPlanValidationError(f"manifest clip {field} must be a string")
    return value


def _validate_manifest(pin: TimelinePin, *, expected_project_id: int | None) -> list[dict[str, Any]]:
    """Return the manifest's clip dicts after structural validation."""
    manifest = pin.manifest
    if not isinstance(manifest, dict):
        raise AssemblyPlanValidationError("pin manifest must be an object")
    if manifest.get("schema_version") != timeline_service.PIN_SCHEMA_VERSION:
        raise AssemblyPlanValidationError(
            f"unsupported pin manifest schema_version {manifest.get('schema_version')!r}"
        )
    if manifest.get("project_id") != pin.project_id:
        raise AssemblyPlanValidationError("pin manifest project_id does not match the pin")
    if expected_project_id is not None and int(pin.project_id) != int(expected_project_id):
        raise AssemblyPinNotFoundError("pin not found in the requested project")
    if manifest.get("cut_name") != pin.cut_name:
        raise AssemblyPlanValidationError("pin manifest cut_name does not match the pin")
    if manifest.get("cut_version") != pin.cut_version:
        raise AssemblyPlanValidationError("pin manifest cut_version does not match the pin")
    clips = manifest.get("clips")
    if not isinstance(clips, list):
        raise AssemblyPlanValidationError("pin manifest clips must be a list")
    if manifest.get("clip_count") != len(clips):
        raise AssemblyPlanValidationError("pin manifest clip_count does not match clips")

    for clip in clips:
        if not isinstance(clip, dict):
            raise AssemblyPlanValidationError("pin manifest clips must be objects")
        if clip.get("track_kind") not in TRACK_KINDS:
            raise AssemblyPlanValidationError(f"manifest clip track_kind invalid: {clip.get('track_kind')!r}")
        _manifest_int(clip.get("track_index"), "track_index", minimum=1)
        source_in = _manifest_int(clip.get("source_in_ms"), "source_in_ms", minimum=0)
        source_out = _manifest_int(clip.get("source_out_ms"), "source_out_ms", minimum=0)
        if source_out <= source_in:
            raise AssemblyPlanValidationError("manifest clip source_out_ms must exceed source_in_ms")
        _manifest_int(clip.get("timeline_start_ms"), "timeline_start_ms", minimum=0)
        _manifest_int(clip.get("transition_duration_ms", 0), "transition_duration_ms", minimum=0)
        if not isinstance(clip.get("enabled"), bool):
            raise AssemblyPlanValidationError("manifest clip enabled must be a boolean")
        for ref_field in ("media_ref", "shot_ref", "clip_ref", "source_version", "label", "transition"):
            _manifest_str(clip, ref_field)
        if not isinstance(clip.get("properties", {}), dict):
            raise AssemblyPlanValidationError("manifest clip properties must be an object")

    # Re-check same-track overlap among enabled clips (pins are normally
    # built from validated cuts; a hand-forged manifest must still fail).
    enabled = [c for c in clips if c["enabled"]]
    for i, a in enumerate(enabled):
        a_start = int(a["timeline_start_ms"])
        a_end = a_start + int(a["source_out_ms"]) - int(a["source_in_ms"])
        for b in enabled[i + 1:]:
            if b["track_kind"] != a["track_kind"] or b["track_index"] != a["track_index"]:
                continue
            b_start = int(b["timeline_start_ms"])
            b_end = b_start + int(b["source_out_ms"]) - int(b["source_in_ms"])
            if a_start < b_end and b_start < a_end:
                raise AssemblyPlanValidationError(
                    f"manifest clips overlap on track {a['track_kind']}:{a['track_index']} "
                    f"([{a_start}, {a_end}) vs [{b_start}, {b_end}))"
                )
    return clips


def _segment_sort_key(clip: dict[str, Any]) -> tuple[Any, ...]:
    return (
        int(clip["timeline_start_ms"]),
        int(clip["track_index"]),
        _manifest_str(clip, "media_ref"),
        _manifest_str(clip, "shot_ref"),
        _manifest_str(clip, "clip_ref"),
        int(clip["source_in_ms"]),
        _manifest_str(clip, "label"),
    )


def _segment_out(clip: dict[str, Any], seq: int) -> dict[str, Any]:
    duration = int(clip["source_out_ms"]) - int(clip["source_in_ms"])
    return {
        "seq": seq,
        "track_kind": clip["track_kind"],
        "track_index": int(clip["track_index"]),
        "media_ref": _manifest_str(clip, "media_ref"),
        "shot_ref": _manifest_str(clip, "shot_ref"),
        "clip_ref": _manifest_str(clip, "clip_ref"),
        "source_version": _manifest_str(clip, "source_version"),
        "source_in_ms": int(clip["source_in_ms"]),
        "source_out_ms": int(clip["source_out_ms"]),
        "duration_ms": duration,
        "timeline_start_ms": int(clip["timeline_start_ms"]),
        "timeline_end_ms": int(clip["timeline_start_ms"]) + duration,
        "transition": _manifest_str(clip, "transition") or "cut",
        "transition_duration_ms": int(clip.get("transition_duration_ms", 0)),
        "label": _manifest_str(clip, "label"),
        "properties": deepcopy(clip.get("properties") or {}),
    }


def build_plan_from_pin(
    pin: TimelinePin, *, domain: str = "studio", expected_project_id: int | None = None
) -> AssemblyPlan:
    """Build an AssemblyPlan from a pin object, verifying integrity first."""
    domain = _clean_domain(domain)
    if expected_project_id is not None and int(pin.project_id) != int(expected_project_id):
        raise AssemblyPinNotFoundError("pin not found in the requested project")
    if not timeline_service.verify_timeline_pin(pin):
        raise AssemblyIntegrityError(
            "pin digest verification failed; refusing to plan assembly from a tampered pin"
        )
    clips = _validate_manifest(pin, expected_project_id=expected_project_id)

    by_kind: dict[str, list[dict[str, Any]]] = {kind: [] for kind in TRACK_KINDS}
    skipped: list[dict[str, Any]] = []
    for clip in clips:
        if clip["enabled"]:
            by_kind[clip["track_kind"]].append(clip)
        else:
            skipped.append(
                {
                    "track_kind": clip["track_kind"],
                    "track_index": int(clip["track_index"]),
                    "media_ref": _manifest_str(clip, "media_ref"),
                    "shot_ref": _manifest_str(clip, "shot_ref"),
                    "clip_ref": _manifest_str(clip, "clip_ref"),
                    "timeline_start_ms": int(clip["timeline_start_ms"]),
                }
            )
    if not by_kind["video"]:
        raise AssemblyPlanValidationError("pin contains no enabled video segment to assemble")

    segments: dict[str, tuple[dict[str, Any], ...]] = {}
    for kind in TRACK_KINDS:
        ordered = sorted(by_kind[kind], key=_segment_sort_key)
        segments[kind] = tuple(_segment_out(clip, seq) for seq, clip in enumerate(ordered, start=1))
    skipped_sorted = tuple(
        sorted(
            skipped,
            key=lambda c: (c["timeline_start_ms"], c["track_kind"], c["track_index"], c["media_ref"]),
        )
    )
    media_refs = tuple(
        sorted(
            {
                segment["media_ref"]
                for kind_segments in segments.values()
                for segment in kind_segments
                if segment["media_ref"]
            }
        )
    )
    total = max(
        (segment["timeline_end_ms"] for kind_segments in segments.values() for segment in kind_segments),
        default=0,
    )
    return AssemblyPlan(
        domain=domain,
        project_id=int(pin.project_id),
        pin_id=pin.id,
        pin_digest=pin.digest,
        cut_name=pin.cut_name,
        cut_version=int(pin.cut_version),
        video_segments=segments["video"],
        audio_segments=segments["audio"],
        music_segments=segments["music"],
        subtitle_segments=segments["subtitle"],
        skipped_disabled=skipped_sorted,
        media_refs=media_refs,
        total_duration_ms=int(total),
    )


# ---------------------------------------------------------------------------
# built-in ffmpeg_compose adapter (representability-gated)
# ---------------------------------------------------------------------------

def _resolve_media(resolver: MediaResolver, segment: dict[str, Any]) -> Path:
    ref = segment["media_ref"]
    if not ref:
        raise AssemblyExecutionUnavailableError(
            f"{segment['track_kind']} segment seq={segment['seq']} has no media_ref; "
            "the built-in ffmpeg adapter cannot resolve shot/clip-only references"
        )
    resolved = resolver(ref)
    if resolved is None:
        raise AssemblyExecutionUnavailableError(f"media_ref {ref!r} could not be resolved to a file")
    path = Path(resolved)
    if not path.is_file():
        raise AssemblyExecutionUnavailableError(f"resolved media for {ref!r} is not a file: {path}")
    return path


def build_ffmpeg_compose_request(
    plan: AssemblyPlan, media_resolver: MediaResolver
) -> tuple[list[Any], Any]:
    """Map a plan onto ``(shots, ComposeOptions)`` for ``compose_project``.

    ``compose_project`` fits every shot from its source start with no
    in-point seek, concatenates shots back-to-back, takes one BGM track,
    and has a single subtitle overlay slot per shot. The adapter therefore
    refuses (fail-closed) any plan it cannot represent exactly: video
    in-point > 0, timeline gaps/overlays, misaligned audio, multiple
    music segments, or subtitles that do not fit inside one video shot.
    Returns ``(list[ShotMedia], ComposeOptions)`` without invoking ffmpeg.
    """
    from app.services.ffmpeg_compose import ComposeOptions, ShotMedia

    videos = list(plan.video_segments)
    for seg in videos:
        if seg["track_index"] != 1:
            raise AssemblyExecutionUnavailableError(
                "built-in ffmpeg adapter supports a single video track (track_index=1); "
                f"segment seq={seg['seq']} is on video:{seg['track_index']}"
            )
        if seg["source_in_ms"] != 0:
            raise AssemblyExecutionUnavailableError(
                f"video segment seq={seg['seq']} has source_in_ms={seg['source_in_ms']}; "
                "compose_project has no in-point seek - supply a trim-capable executor"
            )
    cursor = 0
    for seg in videos:
        if seg["timeline_start_ms"] != cursor:
            raise AssemblyExecutionUnavailableError(
                f"video timeline is not contiguous at seq={seg['seq']} "
                f"(starts {seg['timeline_start_ms']}, expected {cursor}); compose_project concatenates"
            )
        cursor = seg["timeline_end_ms"]

    audio_by_seq: dict[int, dict[str, Any]] = {}
    for seg in plan.audio_segments:
        if seg["source_in_ms"] != 0:
            raise AssemblyExecutionUnavailableError(
                f"audio segment seq={seg['seq']} has source_in_ms={seg['source_in_ms']}; "
                "built-in adapter cannot seek audio in-points"
            )
        host = next(
            (v for v in videos if v["timeline_start_ms"] == seg["timeline_start_ms"]), None
        )
        if host is None or seg["timeline_end_ms"] > host["timeline_end_ms"]:
            raise AssemblyExecutionUnavailableError(
                f"audio segment seq={seg['seq']} must start exactly at a video segment start "
                "and end within it for the built-in adapter"
            )
        if host["seq"] in audio_by_seq:
            raise AssemblyExecutionUnavailableError(
                f"multiple audio segments align to video seq={host['seq']}; adapter supports one per shot"
            )
        audio_by_seq[host["seq"]] = seg

    bgm_path: Path | None = None
    bgm_volume = 0.22
    if len(plan.music_segments) > 1:
        raise AssemblyExecutionUnavailableError(
            "built-in adapter supports at most one music segment (single BGM track)"
        )
    if plan.music_segments:
        seg = plan.music_segments[0]
        if seg["timeline_start_ms"] != 0 or seg["source_in_ms"] != 0:
            raise AssemblyExecutionUnavailableError(
                "music segment must start at timeline 0 with source_in_ms=0 for the built-in adapter"
            )
        volume = (seg.get("properties") or {}).get("volume", 0.22)
        if isinstance(volume, bool) or not isinstance(volume, (int, float)) or not 0 <= float(volume) <= 1:
            raise AssemblyExecutionUnavailableError("music properties.volume must be a number in [0, 1]")
        bgm_volume = float(volume)
        bgm_path = _resolve_media(media_resolver, seg)

    subtitle_by_seq: dict[int, str] = {}
    for seg in plan.subtitle_segments:
        text = str((seg.get("properties") or {}).get("text") or seg["label"] or "").strip()
        if not text:
            raise AssemblyExecutionUnavailableError(
                f"subtitle segment seq={seg['seq']} carries no text (properties.text/label)"
            )
        host = next(
            (v for v in videos
             if v["timeline_start_ms"] <= seg["timeline_start_ms"] and seg["timeline_end_ms"] <= v["timeline_end_ms"]),
            None,
        )
        if host is None:
            raise AssemblyExecutionUnavailableError(
                f"subtitle segment seq={seg['seq']} does not fit inside any video segment"
            )
        if host["seq"] in subtitle_by_seq:
            raise AssemblyExecutionUnavailableError(
                f"multiple subtitles fall inside video seq={host['seq']}; adapter has one overlay slot per shot"
            )
        subtitle_by_seq[host["seq"]] = text

    shots: list[Any] = []
    for seg in videos:
        shots.append(
            ShotMedia(
                shot_no=int(seg["seq"]),
                duration=float(seg["duration_ms"]) / 1000.0,
                narration="",  # never synthesize TTS from plan labels
                video_path=_resolve_media(media_resolver, seg),
                audio_path=(
                    _resolve_media(media_resolver, audio_by_seq[seg["seq"]])
                    if seg["seq"] in audio_by_seq
                    else None
                ),
                overlay_subtitle=subtitle_by_seq.get(seg["seq"], ""),
            )
        )
    opts = ComposeOptions(bgm_path=bgm_path, bgm_volume=bgm_volume)
    return shots, opts


# ---------------------------------------------------------------------------
# unified service
# ---------------------------------------------------------------------------

class StudioAssemblyService:
    """One pin-contract entry point for studio / drama / project assembly."""

    def __init__(self, *, executor: PlanExecutor | None = None) -> None:
        # Optional pin-aware executor used by execute_plan when no per-call
        # executor is supplied (required for the drama domain).
        self._executor = executor

    def plan_from_pin_object(
        self, pin: TimelinePin, *, domain: str = "studio", expected_project_id: int | None = None
    ) -> AssemblyPlan:
        return build_plan_from_pin(pin, domain=domain, expected_project_id=expected_project_id)

    async def plan_for_pin(
        self, db: AsyncSession, project_id: int, pin_id: int, *, domain: str = "studio"
    ) -> AssemblyPlan:
        """Load a pin scoped to ``project_id``, verify it, and build the plan.

        Cross-project pins are indistinguishable from missing pins.
        """
        domain = _clean_domain(domain)
        pin = await timeline_service.get_timeline_pin(db, project_id, pin_id)
        if pin is None:
            raise AssemblyPinNotFoundError(f"timeline pin {pin_id} not found in project {project_id}")
        return build_plan_from_pin(pin, domain=domain, expected_project_id=project_id)

    def build_ffmpeg_compose_request(
        self, plan: AssemblyPlan, media_resolver: MediaResolver
    ) -> tuple[list[Any], Any]:
        return build_ffmpeg_compose_request(plan, media_resolver)

    async def execute_plan(
        self,
        plan: AssemblyPlan,
        *,
        executor: PlanExecutor | None = None,
        output_path: Path | str | None = None,
        media_resolver: MediaResolver | None = None,
    ) -> Any:
        """Delegate a verified plan to an executor (fail-closed, no downgrade).

        Resolution order: explicit ``executor`` > constructor executor >
        built-in ffmpeg adapter (studio/project only, when fully
        representable). Drama plans without a pin-aware executor refuse,
        because ``episode_compose`` assembles live rows and would silently
        ignore the pin's segment versions and in/out points.
        """
        chosen = executor or self._executor
        if chosen is not None:
            result = chosen(plan)
            if inspect.isawaitable(result):
                return await result
            return result

        if plan.domain == "drama":
            raise AssemblyExecutionUnavailableError(
                "drama execution requires a pin-aware executor: episode_compose assembles "
                "live fragment rows and cannot honor pinned segment versions/in-out points"
            )
        if output_path is None or media_resolver is None:
            raise AssemblyExecutionUnavailableError(
                "built-in ffmpeg execution requires output_path and media_resolver; "
                "or supply a pin-aware executor"
            )
        shots, opts = build_ffmpeg_compose_request(plan, media_resolver)
        from app.services.ffmpeg_compose import compose_project

        return compose_project(shots, Path(output_path), opts)


async def build_assembly_plan(
    db: AsyncSession, project_id: int, pin_id: int, *, domain: str = "studio"
) -> AssemblyPlan:
    """Convenience wrapper using a default ``StudioAssemblyService``."""
    return await StudioAssemblyService().plan_for_pin(db, project_id, pin_id, domain=domain)


__all__ = [
    "ASSEMBLY_DOMAINS",
    "ASSEMBLY_PLAN_SCHEMA_VERSION",
    "AssemblyError",
    "AssemblyExecutionUnavailableError",
    "AssemblyPinNotFoundError",
    "AssemblyIntegrityError",
    "AssemblyPlan",
    "AssemblyPlanValidationError",
    "MediaResolver",
    "PlanExecutor",
    "StudioAssemblyService",
    "build_assembly_plan",
    "build_ffmpeg_compose_request",
    "build_plan_from_pin",
    "compute_plan_digest",
]
