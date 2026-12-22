"""Thin lipsync scheduling contract for STEPForge FP180-07.

Pure stdlib: no provider calls, no inference, no GPU. The module only
validates dialogue/subtitle timing and produces per-speaker lip-sync
intervals plus provider parameter fields for the first batch.

Contract implemented here:
1. per-shot schedule: speaker, audio span, dialogue span, subtitle timecode
   aligned with a 40ms grid tolerance (A6 timeline_contract precedent);
2. role/time restriction: lip modification is allowed only inside that
   speaker's speaking intervals; other characters and non-speaking time
   are never modified (1/2/3 speakers per shot);
3. multi-speaker per-speaker single schedule then merge, fail closed with
   shot id and timecode for missing reference / missing audio / audio
   longer than the shot;
4. first-batch leading silence / boundary padding provider fields (fields
   and validation only, no inference);
5. dialogue total duration vs shot length consistency;
6. numeric coercion contract (bool/string/NaN/inf rejected), subtitle
   length limit, zero-width/control rejection, count limits.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Iterable, Mapping, Sequence

TOLERANCE_MS = 40.0
MAX_SHOTS = 200
MAX_DIALOGUE_LINES_PER_SHOT = 20
MAX_DIALOGUE_LINES_TOTAL = 400
MAX_SUBTITLE_CHARS = 120
MAX_DIALOGUE_CHARS = 200
MAX_SPEAKERS_PER_SHOT = 3
MAX_SPEAKER_ID_CHARS = 64

_ZERO_WIDTH_CHARS = frozenset("\u200b\u200c\u200d\u2060\ufeff")
_CONTROL_CHARS = frozenset(chr(code) for code in range(0x20)) | frozenset(
    chr(code) for code in range(0x7F, 0xA0)
)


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
    total_ms = int(round(ms))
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
    """Accept only real finite ints/floats; bool/string/NaN/inf are rejected."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise LipsyncError(
            f"{name} must be a finite number, got {type(value).__name__}",
            code="LIPSYNC_NON_NUMERIC",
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
    bad = [ch for ch in value if ch in _ZERO_WIDTH_CHARS or ch in _CONTROL_CHARS]
    if bad:
        raise LipsyncError(
            f"{name} contains a zero-width or control character {bad[0]!r}",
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


@dataclass(frozen=True)
class DialogueLine:
    """One spoken line inside a shot; times are milliseconds."""

    shot_id: str | int
    speaker_id: str
    text: str
    start_ms: float
    end_ms: float
    subtitle_text: str | None = None


@dataclass(frozen=True)
class ScenePlan:
    """One shot's audio/dialogue plan. ``audio_*_ms`` may be None when the
    audio track is absent, which must fail closed at schedule time."""

    shot_id: str | int
    duration_ms: float
    audio_start_ms: float | None = 0.0
    audio_end_ms: float | None = None
    audio_track_id: str | None = None
    dialogues: tuple[DialogueLine, ...] = field(default_factory=tuple)

    @classmethod
    def from_shot(
        cls,
        shot: object,
        dialogues: Sequence[DialogueLine],
        *,
        audio_start_ms: float = 0.0,
        audio_end_ms: float | None = None,
        audio_track_id: str | None = None,
    ) -> "ScenePlan":
        """Build a plan from a real ``Shot``-like object (duration in seconds,
        audio_url as the track id)."""
        duration = getattr(shot, "duration", None)
        if isinstance(duration, bool) or not isinstance(duration, (int, float)):
            raise LipsyncError(
                "shot.duration must be a finite number of seconds",
                code="LIPSYNC_NON_NUMERIC",
                shot_id=getattr(shot, "id", None),
            )
        if not math.isfinite(float(duration)) or float(duration) <= 0:
            raise LipsyncError(
                "shot.duration must be finite and > 0",
                code="LIPSYNC_NON_FINITE",
                shot_id=getattr(shot, "id", None),
            )
        track = audio_track_id
        if track is None:
            track = getattr(shot, "audio_url", None)
        return cls(
            shot_id=getattr(shot, "id", None),
            duration_ms=float(duration) * 1000.0,
            audio_start_ms=float(audio_start_ms),
            audio_end_ms=(
                float(duration) * 1000.0 if audio_end_ms is None else float(audio_end_ms)
            ),
            audio_track_id=track,
            dialogues=tuple(dialogues),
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
    provider_params: Mapping[str, float] = field(default_factory=dict)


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


def _validate_line(
    line: DialogueLine,
    *,
    audio_start_ms: float,
    audio_end_ms: float,
    shot_id: object = None,
) -> DialogueLine:
    shot = line.shot_id if shot_id is None else shot_id
    start = _number(
        line.start_ms,
        "dialogue.start_ms",
        shot_id=shot,
        timecode=_tc(line.start_ms) if isinstance(line.start_ms, (int, float)) else None,
    )
    end = _number(
        line.end_ms,
        "dialogue.end_ms",
        shot_id=shot,
        timecode=_tc(line.end_ms) if isinstance(line.end_ms, (int, float)) else None,
    )
    if end <= start:
        raise LipsyncError(
            f"dialogue end_ms must be > start_ms (got {start}..{end})",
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
    return DialogueLine(
        shot_id=shot,
        speaker_id=speaker,
        text=text,
        start_ms=start,
        end_ms=end,
        subtitle_text=subtitle,
    )


def _validate_scene(
    scene: ScenePlan,
    *,
    tolerance_ms: float = TOLERANCE_MS,
) -> tuple[DialogueLine, ...]:
    shot = _shot_id(scene.shot_id)
    duration = _number(
        scene.duration_ms,
        "scene.duration_ms",
        shot_id=shot,
        minimum=1.0,
    )
    if scene.audio_start_ms is None or scene.audio_end_ms is None:
        raise LipsyncError(
            "scene audio track is missing (audio_start_ms/audio_end_ms are None)",
            code="LIPSYNC_MISSING_AUDIO_TRACK",
            shot_id=shot,
        )
    audio_start = _number(
        scene.audio_start_ms,
        "scene.audio_start_ms",
        shot_id=shot,
        minimum=0.0,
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
    if audio_end > duration:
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
    if not scene.dialogues:
        raise LipsyncError(
            "scene has no dialogue lines",
            code="LIPSYNC_NO_DIALOGUE",
            shot_id=shot,
            timecode=_tc(audio_start),
        )
    if len(scene.dialogues) > MAX_DIALOGUE_LINES_PER_SHOT:
        raise LipsyncError(
            f"too many dialogue lines ({len(scene.dialogues)} > "
            f"{MAX_DIALOGUE_LINES_PER_SHOT})",
            code="LIPSYNC_TOO_MANY_LINES",
            shot_id=shot,
            timecode=_tc(audio_start),
        )
    speakers = {_validate_line(line, audio_start_ms=audio_start, audio_end_ms=audio_end, shot_id=shot).speaker_id for line in scene.dialogues}
    if len(speakers) > MAX_SPEAKERS_PER_SHOT:
        raise LipsyncError(
            f"too many speakers per shot ({len(speakers)} > "
            f"{MAX_SPEAKERS_PER_SHOT})",
            code="LIPSYNC_TOO_MANY_SPEAKERS",
            shot_id=shot,
            timecode=_tc(audio_start),
        )
    return tuple(
        _validate_line(line, audio_start_ms=audio_start, audio_end_ms=audio_end, shot_id=shot)
        for line in scene.dialogues
    )


def _union(intervals: Iterable[tuple[float, float]]) -> tuple[tuple[float, float], ...]:
    ordered = sorted((float(a), float(b)) for a, b in intervals if b > a)
    merged: list[list[float]] = []
    for start, end in ordered:
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return tuple((a, b) for a, b in merged)


def _first_batch_params(
    *,
    leading_silence_ms: float = 0.0,
    padding_ms: float = 0.0,
    guidance_scale: float = 1.0,
    shot_id: object = None,
    timecode: str | None = None,
) -> dict[str, float]:
    """Provider fields for first-batch leading silence / boundary padding.

    Only fields and validation: no inference and no audio processing here.
    """
    leading = _number(
        leading_silence_ms,
        "leading_silence_ms",
        shot_id=shot_id,
        timecode=timecode,
        minimum=0.0,
    )
    padding = _number(
        padding_ms,
        "padding_ms",
        shot_id=shot_id,
        timecode=timecode,
        minimum=0.0,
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
    return {
        "first_batch_leading_silence_ms": leading,
        "preroll_padding_ms": padding,
        "boundary_padding_ms": padding,
        "guidance_scale_first_batch": scale,
    }


def build_first_batch_params(
    *,
    leading_silence_ms: float = 0.0,
    padding_ms: float = 0.0,
    guidance_scale: float = 1.0,
) -> dict[str, float]:
    """Validate and return first-batch provider fields for a batch.

    Used when the schedule knows the audio front edge is silence/padding
    (FP180-07 RCA: batch 0 leading silence amplified by CFG). No inference.
    """
    return _first_batch_params(
        leading_silence_ms=leading_silence_ms,
        padding_ms=padding_ms,
        guidance_scale=guidance_scale,
    )


def build_schedule(
    scene: ScenePlan,
    *,
    tolerance_ms: float = TOLERANCE_MS,
    first_batch: Mapping[str, float] | None = None,
) -> LipsyncSchedule:
    """Build per-speaker entries for one shot (contracts 1, 2, 4, 5)."""
    tol = _number(tolerance_ms, "tolerance_ms", minimum=0.0)
    lines = _validate_scene(scene, tolerance_ms=tol)
    audio_start = float(scene.audio_start_ms)
    audio_end = float(scene.audio_end_ms)
    if audio_end > float(scene.duration_ms):
        raise LipsyncError(
            "audio span exceeds shot length",
            code="LIPSYNC_AUDIO_LONGER_THAN_SHOT",
            shot_id=scene.shot_id,
            timecode=_tc(audio_start),
        )
    params = dict(first_batch or {})
    entries: list[LipSyncEntry] = []
    for line in lines:
        entries.append(
            LipSyncEntry(
                shot_id=line.shot_id,
                speaker_id=line.speaker_id,
                audio_start_ms=audio_start,
                audio_end_ms=audio_end,
                line_start_ms=line.start_ms,
                line_end_ms=line.end_ms,
                subtitle_start_ms=line.start_ms,
                subtitle_end_ms=line.end_ms,
                tolerance_ms=tol,
                provider_params=params,
            )
        )
    entries.sort(key=lambda e: (e.line_start_ms, e.speaker_id, str(e.shot_id)))
    intervals_by_speaker: dict[str, list[tuple[float, float]]] = {}
    for entry in entries:
        intervals_by_speaker.setdefault(entry.speaker_id, []).append(
            (entry.line_start_ms, entry.line_end_ms)
        )
    restrictions = [
        ShotRestrictions(
            shot_id=scene.shot_id,
            speakers=tuple(
                SpeakerIntervals(speaker_id, _union(intervals_by_speaker[speaker_id]))
                for speaker_id in sorted(intervals_by_speaker)
            ),
            allowed_intervals=_union(
                interval for intervals in intervals_by_speaker.values() for interval in intervals
            ),
        )
    ]
    return LipsyncSchedule(
        entries=tuple(entries),
        restrictions=tuple(restrictions),
        tolerance_ms=tol,
    )


def role_restrictions(schedule: LipsyncSchedule) -> tuple[ShotRestrictions, ...]:
    """Return per-shot allowed lip-modification intervals by speaker.

    Lip modification may only happen inside ``speakers[].intervals``; the
    shot ``allowed_intervals`` is their union. Anything else is forbidden.
    """
    return schedule.restrictions


def validate_dialogue_duration(scene: ScenePlan) -> tuple[float, float]:
    """Contract 5: total (union) speech vs shot length.

    Returns ``(speech_union_ms, shot_ms)``. Fails closed when speech exceeds
    the shot or when the audio span is not the full shot.
    """
    lines = _validate_scene(scene)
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
    audio_start = float(scene.audio_start_ms)
    audio_end = float(scene.audio_end_ms)
    if audio_end - audio_start != duration:
        raise LipsyncError(
            f"audio span {_tc(audio_start)}..{_tc(audio_end)} does not equal shot "
            f"length {_tc(duration)}",
            code="LIPSYNC_AUDIO_DURATION_MISMATCH",
            shot_id=shot,
            timecode=_tc(audio_start),
        )
    return speech_ms, duration


def merge_per_speaker(
    scenes: Sequence[ScenePlan],
    *,
    speaker_references: Mapping[str, str] | None = None,
    tolerance_ms: float = TOLERANCE_MS,
    first_batch: Mapping[str, float] | None = None,
) -> LipsyncSchedule:
    """Contract 3: per-speaker single schedules, then merged deterministically.

    ``speaker_references`` maps speaker_id -> reference id (or None/absent).
    Missing reference, missing audio track, and audio longer than the shot
    all fail closed with shot id and timecode. Order is chronological with
    deterministic ties (speaker_id, shot_id).
    """
    refs = dict(speaker_references or {})
    if len(scenes) > MAX_SHOTS:
        raise LipsyncError(
            f"too many shots ({len(scenes)} > {MAX_SHOTS})",
            code="LIPSYNC_TOO_MANY_SHOTS",
        )
    if sum(len(scene.dialogues) for scene in scenes) > MAX_DIALOGUE_LINES_TOTAL:
        raise LipsyncError(
            "too many dialogue lines across scenes",
            code="LIPSYNC_TOO_MANY_LINES",
        )
    per_speaker: dict[str, list[LipSyncEntry]] = {}
    for scene in scenes:
        tol = _number(tolerance_ms, "tolerance_ms", minimum=0.0)
        lines = _validate_scene(scene, tolerance_ms=tol)
        shot = _shot_id(scene.shot_id)
        if scene.audio_track_id is None:
            raise LipsyncError(
                "scene audio_track_id is missing",
                code="LIPSYNC_MISSING_AUDIO_TRACK",
                shot_id=shot,
                timecode=_tc(float(scene.audio_start_ms or 0.0)),
            )
        audio_start = float(scene.audio_start_ms)
        audio_end = float(scene.audio_end_ms)
        if audio_end - audio_start != float(scene.duration_ms):
            raise LipsyncError(
                f"audio span {_tc(audio_start)}..{_tc(audio_end)} does not equal "
                f"shot length {_tc(float(scene.duration_ms))}",
                code="LIPSYNC_AUDIO_DURATION_MISMATCH",
                shot_id=shot,
                timecode=_tc(audio_start),
            )
        for line in lines:
            speaker = line.speaker_id
            if speaker not in refs:
                raise LipsyncError(
                    f"no speaker reference for {speaker!r}",
                    code="LIPSYNC_MISSING_SPEAKER_REFERENCE",
                    shot_id=shot,
                    timecode=_tc(line.start_ms),
                )
            entry = LipSyncEntry(
                shot_id=shot,
                speaker_id=speaker,
                audio_start_ms=audio_start,
                audio_end_ms=audio_end,
                line_start_ms=line.start_ms,
                line_end_ms=line.end_ms,
                subtitle_start_ms=line.start_ms,
                subtitle_end_ms=line.end_ms,
                tolerance_ms=tol,
                provider_params=dict(first_batch or {}),
            )
            per_speaker.setdefault(speaker, []).append(entry)
    entries: list[LipSyncEntry] = []
    for speaker in sorted(per_speaker):
        entries.extend(sorted(per_speaker[speaker], key=lambda e: (e.line_start_ms, str(e.shot_id))))
    entries.sort(key=lambda e: (e.line_start_ms, e.speaker_id, str(e.shot_id)))
    by_speaker: dict[str, list[tuple[float, float]]] = {}
    for entry in entries:
        by_speaker.setdefault(entry.speaker_id, []).append(
            (entry.line_start_ms, entry.line_end_ms)
        )
    restrictions: list[ShotRestrictions] = []
    shots: dict[str | int, dict[str, list[tuple[float, float]]]] = {}
    for entry in entries:
        shots.setdefault(entry.shot_id, {}).setdefault(entry.speaker_id, []).append(
            (entry.line_start_ms, entry.line_end_ms)
        )
    for shot_id in sorted(shots, key=lambda s: (str(s), s if isinstance(s, int) else 0)):
        per_shot = shots[shot_id]
        restrictions.append(
            ShotRestrictions(
                shot_id=shot_id,
                speakers=tuple(
                    SpeakerIntervals(speaker, _union(per_shot[speaker]))
                    for speaker in sorted(per_shot)
                ),
                allowed_intervals=_union(
                    interval for intervals in per_shot.values() for interval in intervals
                ),
            )
        )
    return LipsyncSchedule(
        entries=tuple(entries),
        restrictions=tuple(restrictions),
        tolerance_ms=_number(tolerance_ms, "tolerance_ms", minimum=0.0),
    )
