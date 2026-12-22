"""Thin lipsync scheduling contract for STEPForge FP180-07.

Pure stdlib: no provider calls, no inference, no GPU. The module only
validates dialogue/subtitle timing and produces per-speaker lip-sync
intervals plus provider parameter fields for the first batch.

Contract:
1. per-shot schedule: speaker, audio span, dialogue span, subtitle timecode
   compared against the AUDIO-TRACK span (not the dialogue span) with a 40ms
   tolerance (A6 timeline_contract precedent); a subtitle may therefore drift
   anywhere inside the audio span and still pass (known limitation, deferred
   to the wiring slice);
2. role/time restriction: lip modification is allowed only inside that
   speaker's speaking intervals; other characters and non-speaking time
   are never modified (1/2/3 speakers per shot);
3. multi-speaker per-speaker single schedule then merge; ordering uses the
   ABSOLUTE time (shot offset + relative time), then speaker_id, shot_id;
   missing reference / missing audio / audio longer than the shot fails
   closed with shot id and timecode;
4. first-batch leading silence / boundary padding / dtype / UNET_CFG provider
   fields (fields and validation only, no inference);
5. dialogue total duration vs shot length consistency;
6. numeric coercion contract (bool/string/NaN/inf/10**400 rejected),
   subtitle length limit, zero-width/control/invisible-format rejection,
   count limits, audio track id limits, duplicate shot ids.

A6 timeline_contract semantics difference (for integrators):
- A6 uses int milliseconds and absolute timeline times, strict int
  truncation; its tolerance is validated by `_finite_real` (a finite real
  number, NOT a strict int) and used as a comparison threshold
  (>tolerance fails);
  this module uses finite floats, per-shot relative times plus an explicit
  shot offset, and rounds only when formatting timecodes.
- Integration conversion: A6 int ms -> float ms unchanged; A6 absolute
  time -> per-shot relative by subtracting the shot offset; A6
  `timecode_ms` floors while this module rounds for display only
  (internal comparisons stay float/integer ms, never the formatted string).
- A6 rejects clip overflow into the video track; A11 does not trim clips,
  it only validates dialogue/subtitle/audio spans.
- A6 `TimelineContractError(code, message)` (attributes `.code`/`.detail`); A11 `LipsyncError(code,
  shot_id, timecode)` — callers must map by code, not type/message.
- A6 REJECTS zero-width/bidi/BOM/C0/C1 control characters in clip text
  (`_BAD_CHARS_RE` + Cc range) — it does not merely count them; A11
  likewise rejects invisible format chars (FIX1), not just limits them,
  and limits dialogue 200 chars and subtitle 120 chars.

Subtitle independence: `DialogueLine.subtitle_start_ms` /
`subtitle_end_ms` are optional; when absent they default to the dialogue
span (old behaviour). `build_schedule`/`merge_per_speaker` compare the
subtitle span with the audio span using tolerance_ms: more than tolerance
outside the audio span fails closed. Subtitles may still be longer or
shorter than the spoken line (normal subtitle behaviour).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Iterable

TOLERANCE_MS = 40.0
MAX_SHOTS = 200
MAX_DIALOGUE_LINES_PER_SHOT = 20
MAX_DIALOGUE_LINES_TOTAL = 400
MAX_SUBTITLE_CHARS = 120
MAX_DIALOGUE_CHARS = 200
MAX_SPEAKERS_PER_SHOT = 3
MAX_SPEAKER_ID_CHARS = 64
MAX_AUDIO_TRACK_ID_CHARS = 255

_ZERO_WIDTH_CHARS = frozenset("\u200b\u200c\u200d\u2060\ufeff")
_INVISIBLE_FORMAT_CHARS = frozenset(
    "\u202e\u202d\u200e\u200f\u00ad\u2028\u2029\u2066\u2067\u2068\u2069"
)
_CONTROL_CHARS = frozenset(chr(code) for code in range(0x20)) | frozenset(
    chr(code) for code in range(0x7F, 0xA0)
)
_REJECTED_TEXT_CHARS = _ZERO_WIDTH_CHARS | _INVISIBLE_FORMAT_CHARS | _CONTROL_CHARS

_FIRST_BATCH_INPUT_KEYS = {
    "leading_silence_ms",
    "padding_ms",
    "guidance_scale",
    "dtype",
    "unet_cfg",
}
_FIRST_BATCH_OUTPUT_KEYS = {
    "first_batch_leading_silence_ms",
    "preroll_padding_ms",
    "boundary_padding_ms",
    "guidance_scale_first_batch",
    "dtype",
    "unet_cfg",
}
_DTYPES = frozenset({"fp32", "bf16"})


class LipsyncError(ValueError):
    """Fail-closed validation error with a stable code and locator."""

    code = "LIPSYNC_INVALID"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        shot_id: object = None,
        timecode: str | None = None,
    ) -> None:
        self.code = code or type(self).code
        self.shot_id = shot_id
        self.timecode = timecode
        parts = [message]
        if shot_id is not None:
            parts.append(f"shot_id={shot_id!r}")
        if timecode is not None:
            parts.append(f"timecode={timecode}")
        super().__init__("; ".join(parts))


def _tc(ms: float) -> str:
    """Format milliseconds for display only; never used for comparisons."""
    if isinstance(ms, bool) or not isinstance(ms, (int, float)):
        raise LipsyncError(
            f"timecode source must be a number, got {type(ms).__name__}",
            code="LIPSYNC_NON_NUMERIC",
        )
    try:
        value = float(ms)
    except OverflowError as exc:  # 10**400 int
        raise LipsyncError(
            f"timecode source not representable: {type(ms).__name__}",
            code="LIPSYNC_NON_FINITE",
        ) from exc
    if not math.isfinite(value) or abs(value) > 1e15:
        raise LipsyncError(
            f"timecode source must be finite and < 1e15, got {ms!r}",
            code="LIPSYNC_NON_FINITE",
        )
    total_ms = int(round(value))
    hours, rem = divmod(total_ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    seconds, millis = divmod(rem, 1_000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}.{millis:03d}"


def _number(
    value: object,
    name: str,
    *,
    shot_id: object = None,
    timecode: str | None = None,
    minimum: float | None = None,
) -> float:
    """Accept only real finite ints/floats; bool/string/NaN/inf/huge int rejected."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise LipsyncError(
            f"{name} must be a finite number, got {type(value).__name__}",
            code="LIPSYNC_NON_NUMERIC",
            shot_id=shot_id,
            timecode=timecode,
        )
    if isinstance(value, int) and abs(value) > 10**308:
        raise LipsyncError(
            f"{name} is not representable as a finite float",
            code="LIPSYNC_NON_FINITE",
            shot_id=shot_id,
            timecode=timecode,
        )
    number = float(value)
    if not math.isfinite(number):
        raise LipsyncError(
            f"{name} must be finite, got {value!r}",
            code="LIPSYNC_NON_FINITE",
            shot_id=shot_id,
            timecode=timecode,
        )
    if minimum is not None and number < minimum:
        raise LipsyncError(
            f"{name} must be >= {minimum}, got {number}",
            code="LIPSYNC_NEGATIVE",
            shot_id=shot_id,
            timecode=timecode,
        )
    return number


def _text(
    value: object,
    name: str,
    *,
    shot_id: object = None,
    timecode: str | None = None,
    max_chars: int,
    allow_empty: bool = False,
) -> str:
    if not isinstance(value, str):
        raise LipsyncError(
            f"{name} must be a string, got {type(value).__name__}",
            code="LIPSYNC_NON_TEXT",
            shot_id=shot_id,
            timecode=timecode,
        )
    if len(value) > max_chars:
        raise LipsyncError(
            f"{name} exceeds {max_chars} chars (got {len(value)})",
            code="LIPSYNC_TEXT_TOO_LONG",
            shot_id=shot_id,
            timecode=timecode,
        )
    bad = [ch for ch in value if ch in _REJECTED_TEXT_CHARS]
    if bad:
        raise LipsyncError(
            f"{name} contains a zero-width/control/invisible character {bad[0]!r}",
            code="LIPSYNC_CONTROL_OR_ZERO_WIDTH",
            shot_id=shot_id,
            timecode=timecode,
        )
    if not allow_empty and not value.strip():
        raise LipsyncError(
            f"{name} must not be blank",
            code="LIPSYNC_BLANK_TEXT",
            shot_id=shot_id,
            timecode=timecode,
        )
    return value


def _shot_id(value: object, *, timecode: str | None = None) -> str | int:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise LipsyncError(
            f"shot_id must be a non-empty string or int, got {type(value).__name__}",
            code="LIPSYNC_INVALID_SHOT_ID",
            shot_id=value,
            timecode=timecode,
        )
    if isinstance(value, str) and not value.strip():
        raise LipsyncError(
            "shot_id must not be blank",
            code="LIPSYNC_INVALID_SHOT_ID",
            shot_id=value,
            timecode=timecode,
        )
    return value


def _audio_track_id(value: object, *, shot_id: object, timecode: str) -> str:
    if not isinstance(value, str):
        raise LipsyncError(
            f"audio_track_id must be a string, got {type(value).__name__}",
            code="LIPSYNC_INVALID_AUDIO_TRACK",
            shot_id=shot_id,
            timecode=timecode,
        )
    if not value.strip():
        raise LipsyncError(
            "audio_track_id must not be blank",
            code="LIPSYNC_INVALID_AUDIO_TRACK",
            shot_id=shot_id,
            timecode=timecode,
        )
    if "\x00" in value:
        raise LipsyncError(
            "audio_track_id contains a NUL character",
            code="LIPSYNC_INVALID_AUDIO_TRACK",
            shot_id=shot_id,
            timecode=timecode,
        )
    if len(value) > MAX_AUDIO_TRACK_ID_CHARS:
        raise LipsyncError(
            f"audio_track_id exceeds {MAX_AUDIO_TRACK_ID_CHARS} chars",
            code="LIPSYNC_INVALID_AUDIO_TRACK",
            shot_id=shot_id,
            timecode=timecode,
        )
    return value


@dataclass(frozen=True)
class DialogueLine:
    """One spoken line inside a shot; times are milliseconds (relative to shot).

    ``subtitle_start_ms``/``subtitle_end_ms`` are optional independent
    subtitle codes; when None they default to the dialogue span.
    """

    shot_id: str | int
    speaker_id: str
    text: str
    start_ms: float
    end_ms: float
    subtitle_text: str | None = None
    subtitle_start_ms: float | None = None
    subtitle_end_ms: float | None = None


@dataclass(frozen=True)
class ScenePlan:
    """One shot's audio/dialogue plan.

    ``offset_ms`` is the shot's absolute start on the master timeline;
    dialogue/subtitle times remain relative to the shot.
    """

    shot_id: str | int
    duration_ms: float
    audio_start_ms: float | None = 0.0
    audio_end_ms: float | None = None
    audio_track_id: str | None = None
    dialogues: tuple[DialogueLine, ...] = field(default_factory=tuple)
    offset_ms: float = 0.0

    @classmethod
    def from_shot(
        cls,
        shot: object,
        dialogues: Sequence[DialogueLine],
        *,
        audio_start_ms: float = 0.0,
        audio_end_ms: float | None = None,
        audio_track_id: str | None = None,
        offset_ms: float = 0.0,
    ) -> "ScenePlan":
        """Build a plan from a real ``Shot``-like object (duration in seconds,
        audio_url as the track id, narration/overlay_subtitle available for
        callers that derive dialogue text)."""
        duration = getattr(shot, "duration", None)
        if isinstance(duration, bool) or not isinstance(duration, (int, float)):
            raise LipsyncError(
                "shot.duration must be a finite number of seconds",
                code="LIPSYNC_NON_NUMERIC",
                shot_id=getattr(shot, "id", None),
            )
        if isinstance(duration, int) and abs(duration) > 10**308:
            raise LipsyncError(
                "shot.duration is not representable",
                code="LIPSYNC_NON_FINITE",
                shot_id=getattr(shot, "id", None),
            )
        duration_f = float(duration)
        if not math.isfinite(duration_f) or duration_f <= 0:
            raise LipsyncError(
                "shot.duration must be finite and > 0",
                code="LIPSYNC_NON_FINITE",
                shot_id=getattr(shot, "id", None),
            )
        track = audio_track_id
        if track is None:
            track = getattr(shot, "audio_url", None)
        dialogues_tuple = tuple(dialogues) if dialogues is not None else ()
        # D1-R：入口即契約驗證（拒 bool／字串數字／None／list／10**400），不靜默轉換
        audio_start = _number(
            audio_start_ms, "audio_start_ms", shot_id=getattr(shot, "id", None)
        )
        audio_end_value = (
            duration_f * 1000.0 if audio_end_ms is None
            else _number(audio_end_ms, "audio_end_ms", shot_id=getattr(shot, "id", None))
        )
        offset = _number(offset_ms, "offset_ms", shot_id=getattr(shot, "id", None))
        return cls(
            shot_id=getattr(shot, "id", None),
            duration_ms=duration_f * 1000.0,
            audio_start_ms=audio_start,
            audio_end_ms=audio_end_value,
            audio_track_id=track,
            dialogues=dialogues_tuple,
            offset_ms=offset,
        )


@dataclass(frozen=True)
class LipSyncEntry:
    shot_id: str | int
    speaker_id: str
    audio_start_ms: float
    audio_end_ms: float
    line_start_ms: float
    line_end_ms: float
    subtitle_start_ms: float
    subtitle_end_ms: float
    tolerance_ms: float
    offset_ms: float = 0.0
    subtitle_text: str | None = None  # FP180-A11-FIX3（D7）：字幕文字入排程輸出
    provider_params: Mapping[str, float | str] = field(default_factory=dict)

    @property
    def absolute_start_ms(self) -> float:
        return self.offset_ms + self.line_start_ms

    @property
    def absolute_end_ms(self) -> float:
        return self.offset_ms + self.line_end_ms


@dataclass(frozen=True)
class SpeakerIntervals:
    speaker_id: str
    intervals: tuple[tuple[float, float], ...]


@dataclass(frozen=True)
class ShotRestrictions:
    shot_id: str | int
    speakers: tuple[SpeakerIntervals, ...]
    allowed_intervals: tuple[tuple[float, float], ...]


@dataclass(frozen=True)
class LipsyncSchedule:
    entries: tuple[LipSyncEntry, ...]
    restrictions: tuple[ShotRestrictions, ...]
    tolerance_ms: float


def _union(intervals: Iterable[tuple[float, float]]) -> tuple[tuple[float, float], ...]:
    ordered = sorted((float(a), float(b)) for a, b in intervals if b > a)
    merged: list[list[float]] = []
    for start, end in ordered:
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return tuple((a, b) for a, b in merged)


def _validate_line(
    line: DialogueLine,
    *,
    audio_start_ms: float,
    audio_end_ms: float,
    tolerance_ms: float,
    shot_id: object,
) -> DialogueLine:
    shot = line.shot_id if shot_id is None else shot_id
    if line.shot_id != shot_id:
        raise LipsyncError(
            f"dialogue shot_id {line.shot_id!r} != scene shot_id {shot_id!r}",
            code="LIPSYNC_SHOT_MISMATCH",
            shot_id=shot_id,
        )
    start = _number(
        line.start_ms, "dialogue.start_ms", shot_id=shot, timecode=None
    )
    end = _number(line.end_ms, "dialogue.end_ms", shot_id=shot, timecode=None)
    if end <= start:
        raise LipsyncError(
            f"dialogue end_ms must be > start_ms (got {_tc(start)}..{_tc(end)})",
            code="LIPSYNC_INVALID_INTERVAL",
            shot_id=shot,
            timecode=_tc(start),
        )
    if start < audio_start_ms or end > audio_end_ms:
        raise LipsyncError(
            f"dialogue must lie inside audio span {_tc(audio_start_ms)}.."
            f"{_tc(audio_end_ms)} (got {_tc(start)}..{_tc(end)})",
            code="LIPSYNC_DIALOGUE_OUTSIDE_AUDIO",
            shot_id=shot,
            timecode=_tc(start),
        )
    text = _text(
        line.text,
        "dialogue.text",
        shot_id=shot,
        timecode=_tc(start),
        max_chars=MAX_DIALOGUE_CHARS,
    )
    subtitle = line.subtitle_text if line.subtitle_text is not None else text
    subtitle = _text(
        subtitle,
        "dialogue.subtitle_text",
        shot_id=shot,
        timecode=_tc(start),
        max_chars=MAX_SUBTITLE_CHARS,
    )
    speaker = _text(
        line.speaker_id,
        "dialogue.speaker_id",
        shot_id=shot,
        timecode=_tc(start),
        max_chars=MAX_SPEAKER_ID_CHARS,
    )
    if speaker != speaker.strip():
        raise LipsyncError(
            "dialogue.speaker_id must not have leading/trailing whitespace",
            code="LIPSYNC_INVALID_SPEAKER_ID",
            shot_id=shot,
            timecode=_tc(start),
        )
    sub_start = _number(
        line.subtitle_start_ms if line.subtitle_start_ms is not None else line.start_ms,
        "dialogue.subtitle_start_ms",
        shot_id=shot,
        timecode=_tc(start),
    )
    sub_end = _number(
        line.subtitle_end_ms if line.subtitle_end_ms is not None else line.end_ms,
        "dialogue.subtitle_end_ms",
        shot_id=shot,
        timecode=_tc(start),
    )
    if sub_end <= sub_start:
        raise LipsyncError(
            f"subtitle span must be > 0 (got {_tc(sub_start)}..{_tc(sub_end)})",
            code="LIPSYNC_INVALID_SUBTITLE_INTERVAL",
            shot_id=shot,
            timecode=_tc(sub_start),
        )
    if sub_start < audio_start_ms - tolerance_ms or sub_end > audio_end_ms + tolerance_ms:
        raise LipsyncError(
            f"subtitle {_tc(sub_start)}..{_tc(sub_end)} exceeds audio "
            f"{_tc(audio_start_ms)}..{_tc(audio_end_ms)} by more than "
            f"{_tc(tolerance_ms)}",
            code="LIPSYNC_SUBTITLE_OUTSIDE_AUDIO",
            shot_id=shot,
            timecode=_tc(sub_start),
        )
    return DialogueLine(
        shot_id=shot,
        speaker_id=speaker,
        text=text,
        start_ms=start,
        end_ms=end,
        subtitle_text=subtitle,
        subtitle_start_ms=sub_start,
        subtitle_end_ms=sub_end,
    )


def _validate_scene(
    scene: ScenePlan,
    *,
    tolerance_ms: float = TOLERANCE_MS,
) -> tuple[DialogueLine, ...]:
    shot = _shot_id(scene.shot_id)
    duration = _number(scene.duration_ms, "scene.duration_ms", shot_id=shot, minimum=1.0)
    if scene.audio_start_ms is None or scene.audio_end_ms is None:
        raise LipsyncError(
            "scene audio track is missing (audio_start_ms/audio_end_ms are None)",
            code="LIPSYNC_MISSING_AUDIO_TRACK",
            shot_id=shot,
        )
    audio_start = _number(
        scene.audio_start_ms, "scene.audio_start_ms", shot_id=shot, minimum=0.0
    )
    audio_end = _number(
        scene.audio_end_ms,
        "scene.audio_end_ms",
        shot_id=shot,
        minimum=audio_start,
    )
    if audio_end <= audio_start:
        raise LipsyncError(
            f"audio span must be > 0 (got {_tc(audio_start)}..{_tc(audio_end)})",
            code="LIPSYNC_INVALID_AUDIO_SPAN",
            shot_id=shot,
            timecode=_tc(audio_start),
        )
    # D4 殘留修復：浮點秒→ms 有捨入誤差（1.001s×1000=1000.999…），以整毫秒比較
    if round(audio_end) > round(duration):
        raise LipsyncError(
            f"audio span {_tc(audio_start)}..{_tc(audio_end)} exceeds shot length "
            f"{_tc(duration)}",
            code="LIPSYNC_AUDIO_LONGER_THAN_SHOT",
            shot_id=shot,
            timecode=_tc(audio_start),
        )
    if scene.audio_track_id is None:
        raise LipsyncError(
            "scene audio_track_id is missing",
            code="LIPSYNC_MISSING_AUDIO_TRACK",
            shot_id=shot,
            timecode=_tc(audio_start),
        )
    _audio_track_id(scene.audio_track_id, shot_id=shot, timecode=_tc(audio_start))
    if scene.dialogues is None:
        raise LipsyncError(
            "scene has no dialogue lines",
            code="LIPSYNC_NO_DIALOGUE",
            shot_id=shot,
            timecode=_tc(audio_start),
        )
    dialogues = tuple(scene.dialogues)
    if not dialogues:
        raise LipsyncError(
            "scene has no dialogue lines",
            code="LIPSYNC_NO_DIALOGUE",
            shot_id=shot,
            timecode=_tc(audio_start),
        )
    if len(dialogues) > MAX_DIALOGUE_LINES_PER_SHOT:
        raise LipsyncError(
            f"too many dialogue lines ({len(dialogues)} > "
            f"{MAX_DIALOGUE_LINES_PER_SHOT})",
            code="LIPSYNC_TOO_MANY_LINES",
            shot_id=shot,
            timecode=_tc(audio_start),
        )
    lines = tuple(
        _validate_line(
            line,
            audio_start_ms=audio_start,
            audio_end_ms=audio_end,
            tolerance_ms=tolerance_ms,
            shot_id=shot,
        )
        for line in dialogues
    )
    speakers = {line.speaker_id for line in lines}
    if len(speakers) > MAX_SPEAKERS_PER_SHOT:
        raise LipsyncError(
            f"too many speakers per shot ({len(speakers)} > "
            f"{MAX_SPEAKERS_PER_SHOT})",
            code="LIPSYNC_TOO_MANY_SPEAKERS",
            shot_id=shot,
            timecode=_tc(audio_start),
        )
    return lines


def _first_batch_values(
    *,
    leading_silence_ms: float,
    padding_ms: float,
    guidance_scale: float,
    dtype: str,
    unet_cfg: float,
    shot_id: object = None,
    timecode: str | None = None,
) -> dict[str, float | str]:
    leading = _number(
        leading_silence_ms,
        "leading_silence_ms",
        shot_id=shot_id,
        timecode=timecode,
        minimum=0.0,
    )
    padding = _number(
        padding_ms, "padding_ms", shot_id=shot_id, timecode=timecode, minimum=0.0
    )
    scale = _number(
        guidance_scale,
        "guidance_scale",
        shot_id=shot_id,
        timecode=timecode,
        minimum=0.0,
    )
    if scale <= 0:
        raise LipsyncError(
            "guidance_scale must be > 0",
            code="LIPSYNC_INVALID_GUIDANCE_SCALE",
            shot_id=shot_id,
            timecode=timecode,
        )
    if not isinstance(dtype, str) or dtype not in _DTYPES:
        raise LipsyncError(
            f"dtype must be one of {sorted(_DTYPES)}, got {dtype!r}",
            code="LIPSYNC_INVALID_FIRST_BATCH",
            shot_id=shot_id,
            timecode=timecode,
        )
    cfg = _number(
        unet_cfg,
        "unet_cfg",
        shot_id=shot_id,
        timecode=timecode,
        minimum=0.0,
    )
    if cfg <= 0:
        raise LipsyncError(
            "unet_cfg must be > 0",
            code="LIPSYNC_INVALID_FIRST_BATCH",
            shot_id=shot_id,
            timecode=timecode,
        )
    return {
        "first_batch_leading_silence_ms": leading,
        "preroll_padding_ms": padding,
        "boundary_padding_ms": padding,
        "guidance_scale_first_batch": scale,
        "dtype": dtype,
        "unet_cfg": cfg,
    }


def _normalize_first_batch(
    mapping: Mapping[str, object] | None,
    *,
    shot_id: object = None,
    timecode: str | None = None,
) -> dict[str, float | str]:
    if mapping is None:
        return {}
    if not isinstance(mapping, Mapping):
        raise LipsyncError(
            "first_batch must be a mapping",
            code="LIPSYNC_INVALID_FIRST_BATCH",
            shot_id=shot_id,
            timecode=timecode,
        )
    keys = set(mapping)
    if not keys:
        return _first_batch_values(
            leading_silence_ms=0.0,
            padding_ms=0.0,
            guidance_scale=1.0,
            dtype="fp32",
            unet_cfg=1.0,
            shot_id=shot_id,
            timecode=timecode,
        )
    if keys <= _FIRST_BATCH_OUTPUT_KEYS and keys & (_FIRST_BATCH_OUTPUT_KEYS - _FIRST_BATCH_INPUT_KEYS):
        values: dict[str, float | str] = {}
        for key in _FIRST_BATCH_OUTPUT_KEYS & keys:
            value = mapping[key]
            if key == "dtype":
                if not isinstance(value, str) or value not in _DTYPES:
                    raise LipsyncError(
                        f"dtype must be one of {sorted(_DTYPES)}, got {value!r}",
                        code="LIPSYNC_INVALID_FIRST_BATCH",
                        shot_id=shot_id,
                        timecode=timecode,
                    )
                values[key] = value
            else:
                values[key] = _number(
                    value,
                    key,
                    shot_id=shot_id,
                    timecode=timecode,
                    minimum=0.0,
                )
        guidance = values.get("guidance_scale_first_batch")
        if guidance is not None and float(guidance) <= 0:
            raise LipsyncError(
                "guidance_scale_first_batch must be > 0",
                code="LIPSYNC_INVALID_GUIDANCE_SCALE",
                shot_id=shot_id,
                timecode=timecode,
            )
        unet = values.get("unet_cfg")
        if unet is not None and float(unet) <= 0:
            raise LipsyncError(
                "unet_cfg must be > 0",
                code="LIPSYNC_INVALID_FIRST_BATCH",
                shot_id=shot_id,
                timecode=timecode,
            )
        # 輸出鍵 mapping 未給的欄位補預設（與 {} 及輸入鍵路徑一致，不回半套參數）
        defaults = _first_batch_values(
            leading_silence_ms=0.0, padding_ms=0.0, guidance_scale=1.0,
            dtype="fp32", unet_cfg=1.0, shot_id=shot_id, timecode=timecode,
        )
        return {**defaults, **values}
    if not keys <= _FIRST_BATCH_INPUT_KEYS:
        unknown = sorted(keys - _FIRST_BATCH_INPUT_KEYS - _FIRST_BATCH_OUTPUT_KEYS)
        raise LipsyncError(
            f"unknown first_batch key(s): {unknown}",
            code="LIPSYNC_INVALID_FIRST_BATCH",
            shot_id=shot_id,
            timecode=timecode,
        )
    return _first_batch_values(
        leading_silence_ms=mapping.get("leading_silence_ms", 0.0),
        padding_ms=mapping.get("padding_ms", 0.0),
        guidance_scale=mapping.get("guidance_scale", 1.0),
        dtype=mapping.get("dtype", "fp32"),
        unet_cfg=mapping.get("unet_cfg", 1.0),
        shot_id=shot_id,
        timecode=timecode,
    )


def build_first_batch_params(
    *,
    leading_silence_ms: float = 0.0,
    padding_ms: float = 0.0,
    guidance_scale: float = 1.0,
    dtype: str = "fp32",
    unet_cfg: float = 1.0,
) -> dict[str, float | str]:
    """Validate and return first-batch provider fields (no inference).

    Fields: leading silence, preroll/boundary padding, guidance for the
    first batch, weight dtype (fp32/bf16) and UNET_CFG. FP180-07 RCA:
    batch 0 leading silence amplified by CFG; guidance 1.0 or boundary
    feature padding is the mitigation. Only fields/values here.
    """
    return _first_batch_values(
        leading_silence_ms=leading_silence_ms,
        padding_ms=padding_ms,
        guidance_scale=guidance_scale,
        dtype=dtype,
        unet_cfg=unet_cfg,
    )


def dialogue_from_shot(
    shot: object,
    speaker_id: str,
    start_ms: float,
    end_ms: float,
    *,
    subtitle_text: str | None = None,
    subtitle_start_ms: float | None = None,
    subtitle_end_ms: float | None = None,
) -> DialogueLine:
    """Derive one dialogue line from a real Shot's narration/overlay_subtitle.

    narration is the dialogue text; overlay_subtitle (when present and
    non-empty) is the subtitle, else narration. Times are relative to the
    shot. Validation happens when the line is scheduled.

    FP180-A11-FIX3（D7 最小修）：可選 ``subtitle_start_ms``／``subtitle_end_ms``
    寫入 line 的獨立字幕時間（None＝沿用對白區間）；``LipSyncEntry.subtitle_text``
    帶字幕文字供下游使用。**限制（誠實載明）**：FIX1 D2 契約＝字幕對整段音軌
    span±tolerance 比較，故字幕在音軌內大幅漂移（如對白 500–1500、字幕 3000 起）
    目前**仍通過**；改為「字幕對對白 span±tolerance」會變更 D2 契約與既有測試，
    需 Chief 決策，本刀不實施。
    """
    shot_id_value = _shot_id(getattr(shot, "id", None))
    narration = getattr(shot, "narration", "") or ""
    overlay = getattr(shot, "overlay_subtitle", "") or None
    text = _text(
        narration,
        "shot.narration",
        shot_id=shot_id_value,
        timecode=_tc(start_ms) if isinstance(start_ms, (int, float)) else None,
        max_chars=MAX_DIALOGUE_CHARS,
    )
    subtitle = subtitle_text if subtitle_text is not None else (overlay or text)
    # D1-R：入口即 _number 契約驗證（拒 bool／字串數字／None／list／10**400）
    start_number = _number(start_ms, "start_ms", shot_id=shot_id_value)
    end_number = _number(end_ms, "end_ms", shot_id=shot_id_value)
    sub_start = (
        _number(subtitle_start_ms, "subtitle_start_ms", shot_id=shot_id_value)
        if subtitle_start_ms is not None else None
    )
    sub_end = (
        _number(subtitle_end_ms, "subtitle_end_ms", shot_id=shot_id_value)
        if subtitle_end_ms is not None else None
    )
    return DialogueLine(
        shot_id=shot_id_value,
        speaker_id=speaker_id,
        text=text,
        start_ms=start_number,
        end_ms=end_number,
        subtitle_text=subtitle,
        subtitle_start_ms=sub_start,
        subtitle_end_ms=sub_end,
    )


def build_schedule(
    scene: ScenePlan,
    *,
    tolerance_ms: float = TOLERANCE_MS,
    first_batch: Mapping[str, object] | None = None,
) -> LipsyncSchedule:
    """Build per-speaker entries for one shot (contracts 1, 2, 4, 5)."""
    tol = _number(tolerance_ms, "tolerance_ms", minimum=0.0)
    lines = _validate_scene(scene, tolerance_ms=tol)
    params = _normalize_first_batch(first_batch, shot_id=scene.shot_id)
    offset = _number(scene.offset_ms, "scene.offset_ms", shot_id=scene.shot_id, minimum=0.0)
    entries = tuple(
        LipSyncEntry(
            shot_id=line.shot_id,
            speaker_id=line.speaker_id,
            audio_start_ms=float(scene.audio_start_ms),
            audio_end_ms=float(scene.audio_end_ms),
            line_start_ms=line.start_ms,
            line_end_ms=line.end_ms,
            subtitle_start_ms=line.subtitle_start_ms,
            subtitle_end_ms=line.subtitle_end_ms,
            subtitle_text=line.subtitle_text,
            tolerance_ms=tol,
            offset_ms=offset,
            provider_params=params,
        )
        for line in lines
    )
    intervals_by_speaker: dict[str, list[tuple[float, float]]] = {}
    for entry in entries:
        intervals_by_speaker.setdefault(entry.speaker_id, []).append(
            (entry.line_start_ms, entry.line_end_ms)
        )
    restrictions = (
        ShotRestrictions(
            shot_id=scene.shot_id,
            speakers=tuple(
                SpeakerIntervals(speaker, _union(intervals_by_speaker[speaker]))
                for speaker in sorted(intervals_by_speaker)
            ),
            allowed_intervals=_union(
                interval
                for intervals in intervals_by_speaker.values()
                for interval in intervals
            ),
        ),
    )
    return LipsyncSchedule(
        entries=tuple(sorted(entries, key=lambda e: (e.absolute_start_ms, e.speaker_id, str(e.shot_id)))),
        restrictions=restrictions,
        tolerance_ms=tol,
    )


def role_restrictions(schedule: LipsyncSchedule) -> tuple[ShotRestrictions, ...]:
    """Per-shot allowed lip-modification intervals by speaker.

    Modification only inside ``speakers[].intervals``; shot
    ``allowed_intervals`` is their union. Anything else is forbidden.
    """
    return schedule.restrictions


def validate_dialogue_duration(scene: ScenePlan) -> tuple[float, float]:
    """Contract 5: total (union) speech vs shot length.

    Returns ``(speech_union_ms, shot_ms)``. Fails closed when speech exceeds
    the shot or the audio span exceeds the shot. Audio shorter than the shot
    is allowed (partial audio track); no equality requirement.
    """
    tol = _number(TOLERANCE_MS, "tolerance_ms", minimum=0.0)
    lines = _validate_scene(scene, tolerance_ms=tol)
    shot = _shot_id(scene.shot_id)
    duration = _number(scene.duration_ms, "scene.duration_ms", shot_id=shot, minimum=1.0)
    speech = _union((line.start_ms, line.end_ms) for line in lines)
    speech_ms = sum(end - start for start, end in speech)
    if speech_ms > duration:
        raise LipsyncError(
            f"dialogue total {_tc(speech_ms)} exceeds shot length {_tc(duration)}",
            code="LIPSYNC_DIALOGUE_DURATION_EXCEEDS_SHOT",
            shot_id=shot,
            timecode=_tc(speech_ms),
        )
    return speech_ms, duration


def _references(
    speaker_references: Mapping[str, object] | None,
) -> dict[str, str]:
    if speaker_references is None:
        return {}
    if not isinstance(speaker_references, Mapping):
        raise LipsyncError(
            "speaker_references must be a mapping",
            code="LIPSYNC_INVALID_REFERENCES",
        )
    refs: dict[str, str] = {}
    for speaker, ref in speaker_references.items():
        if not isinstance(speaker, str) or not speaker.strip():
            raise LipsyncError(
                "speaker_references keys must be non-empty strings",
                code="LIPSYNC_INVALID_REFERENCES",
            )
        if speaker != speaker.strip():
            raise LipsyncError(
                "speaker_references keys must not have surrounding whitespace",
                code="LIPSYNC_INVALID_REFERENCES",
            )
        if not isinstance(ref, str) or not ref.strip():
            raise LipsyncError(
                f"speaker reference for {speaker!r} is empty/missing",
                code="LIPSYNC_MISSING_SPEAKER_REFERENCE",
            )
        refs[speaker] = ref
    return refs


def merge_per_speaker(
    scenes: Sequence[ScenePlan],
    *,
    speaker_references: Mapping[str, str] | None = None,
    tolerance_ms: float = TOLERANCE_MS,
    first_batch: Mapping[str, object] | None = None,
) -> LipsyncSchedule:
    """Contract 3: per-speaker single schedules, then merged deterministically.

    Ordering key is ABSOLUTE time (shot offset + relative time), then
    speaker_id, then shot_id. Missing reference/empty reference value,
    missing audio track, audio longer than shot, duplicate shot ids, and
    count limits fail closed with shot id and timecode.
    """
    tol = _number(tolerance_ms, "tolerance_ms", minimum=0.0)
    refs = _references(speaker_references)
    if scenes is None or isinstance(scenes, (str, bytes)) or not isinstance(scenes, (list, tuple)):
        raise LipsyncError("scenes must be a sequence", code="LIPSYNC_INVALID_SCENES")
    for scene_item in scenes:
        # FIX3：scenes 元素與 shot_id 型別 fail-closed（不洩漏裸 TypeError/AttributeError）
        if not isinstance(scene_item, ScenePlan):
            raise LipsyncError(
                f"scenes elements must be ScenePlan, got {type(scene_item).__name__}",
                code="LIPSYNC_INVALID_SCENES",
            )
        if isinstance(scene_item.shot_id, bool) or not isinstance(scene_item.shot_id, (str, int)):
            raise LipsyncError(
                f"scene.shot_id must be str or int, got {type(scene_item.shot_id).__name__}",
                code="LIPSYNC_INVALID_SHOT_ID",
            )
    scene_list = tuple(scenes)
    if len(scene_list) > MAX_SHOTS:
        raise LipsyncError(
            f"too many shots ({len(scene_list)} > {MAX_SHOTS})",
            code="LIPSYNC_TOO_MANY_SHOTS",
        )
    shot_ids = [scene.shot_id for scene in scene_list]
    if len(set(shot_ids)) != len(shot_ids):
        raise LipsyncError(
            "duplicate shot_id in scenes",
            code="LIPSYNC_DUPLICATE_SHOT",
        )
    if sum(len(scene.dialogues or ()) for scene in scene_list) > MAX_DIALOGUE_LINES_TOTAL:
        raise LipsyncError(
            "too many dialogue lines across scenes",
            code="LIPSYNC_TOO_MANY_LINES",
        )
    params = _normalize_first_batch(first_batch)
    entries: list[LipSyncEntry] = []
    for scene in scene_list:
        lines = _validate_scene(scene, tolerance_ms=tol)
        offset = _number(
            scene.offset_ms, "scene.offset_ms", shot_id=scene.shot_id, minimum=0.0
        )
        for line in lines:
            if line.speaker_id not in refs:
                raise LipsyncError(
                    f"no speaker reference for {line.speaker_id!r}",
                    code="LIPSYNC_MISSING_SPEAKER_REFERENCE",
                    shot_id=line.shot_id,
                    timecode=_tc(line.start_ms),
                )
            entries.append(
                LipSyncEntry(
                    shot_id=line.shot_id,
                    speaker_id=line.speaker_id,
                    audio_start_ms=float(scene.audio_start_ms),
                    audio_end_ms=float(scene.audio_end_ms),
                    line_start_ms=line.start_ms,
                    line_end_ms=line.end_ms,
                    subtitle_start_ms=line.subtitle_start_ms,
                    subtitle_end_ms=line.subtitle_end_ms,
                    subtitle_text=line.subtitle_text,
                    tolerance_ms=tol,
                    offset_ms=offset,
                    provider_params=params,
                )
            )
    entries.sort(
        key=lambda e: (e.absolute_start_ms, e.speaker_id, str(e.shot_id))
    )
    by_shot: dict[object, dict[str, list[tuple[float, float]]]] = {}
    for entry in entries:
        by_shot.setdefault(entry.shot_id, {}).setdefault(entry.speaker_id, []).append(
            (entry.line_start_ms, entry.line_end_ms)
        )
    restrictions: list[ShotRestrictions] = []
    for shot_id in sorted(by_shot, key=lambda s: (str(s), s if isinstance(s, int) else 0)):
        per_speaker = by_shot[shot_id]
        restrictions.append(
            ShotRestrictions(
                shot_id=shot_id,
                speakers=tuple(
                    SpeakerIntervals(speaker, _union(per_speaker[speaker]))
                    for speaker in sorted(per_speaker)
                ),
                allowed_intervals=_union(
                    interval
                    for intervals in per_speaker.values()
                    for interval in intervals
                ),
            )
        )
    return LipsyncSchedule(
        entries=tuple(entries),
        restrictions=tuple(restrictions),
        tolerance_ms=tol,
    )
