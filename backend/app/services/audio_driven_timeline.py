"""Audio-driven script -> non-destructive timeline builder (COMMERCIAL-SPRINT-3).

Clean-room scope
----------------
This module turns a *structured script* (an ordered list of scenes with
narration text, visual prompts and opaque media references) into a
non-destructive multi-track timeline on top of the KNIFE-12
``app.services.timeline_v3`` service.

It is deliberately a *builder*, not a second timeline implementation:

- every write goes through ``timeline_v3`` (``create_timeline_cut`` /
  ``create_timeline_clip`` / ``pin_timeline_cut``), so optimistic locking,
  same-track overlap validation, slug rules and the immutable export-pin
  contract stay owned by one service;
- no source media is ever opened, copied, transcoded or modified. Clips
  only carry opaque references (``media_ref`` / ``shot_ref`` / ``clip_ref``)
  plus millisecond in/out points, exactly like the rest of KNIFE-12;
- authorization and transaction boundaries stay with the caller: this
  service flushes, it never commits.

Timing engine
-------------
``measured_audio_ms`` wins whenever the caller already knows the real
length of the narration take (``timing_source="measured_audio"``).
Otherwise the duration is estimated from the narration text and the
fallback speaking rate (``timing_source="estimated_wpm"``):

- Latin text is counted in words and paced at ``wpm_fallback`` words per
  minute;
- CJK text is counted in characters and paced at
  ``wpm_fallback * CHINESE_CPM_FACTOR`` characters per minute (the factor
  encodes that a Chinese character carries roughly 1/1.75 of an English
  word, i.e. ~280 chars/min at the 160 wpm default);
- mixed text is the sum of both parts, rounded up to whole milliseconds.

``min_duration_ms`` is a hard floor for the scene (picture) duration, so a
very short sentence can never produce a zero-length clip.

Track layout
------------
For every scene the builder writes, on dedicated 1-based tracks:

============  =========================================================
track_kind    content
============  =========================================================
``video``     one picture clip per scene, covering the whole scene
``audio``     the narration take, aligned to the scene start
``subtitle``  the narration text, aligned to the narration window
``music``     optional BGM bed spanning the entire timeline
============  =========================================================

Scenes are laid out strictly sequentially (``scene_gap_ms`` inserts blank
separation), so no two enabled clips on the same track can ever overlap -
the KNIFE-12 overlap guard stays green without exceptions. A scene
transition (``transition_type`` / ``transition_ms``) is stored as
non-destructive metadata on the scene's video clip and must fit inside
that scene's duration.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, fields
from typing import Any, Iterable, Mapping, Optional, Sequence

from sqlalchemy.ext.asyncio import AsyncSession

from app.models_timeline_v3 import TimelineClip, TimelineCut, TimelinePin
from app.services import timeline_v3 as tl

__all__ = [
    "AudioDrivenBuildOptions",
    "AudioDrivenPlan",
    "AudioDrivenTimelineError",
    "AudioDrivenTimelineResult",
    "CHINESE_CPM_FACTOR",
    "DEFAULT_CUT_NAME",
    "DEFAULT_WPM",
    "MIN_CLIP_DURATION_MS",
    "ScriptSceneInput",
    "SceneLayout",
    "TextUnits",
    "build_audio_driven_timeline",
    "count_text_units",
    "estimate_narration_duration_ms",
    "plan_audio_driven_layout",
]


# ---------------------------------------------------------------------------
# tunables / constants
# ---------------------------------------------------------------------------

DEFAULT_CUT_NAME = "audio_driven_cut"
DEFAULT_WPM = 160.0

#: A Chinese character is spoken faster than an English word. 1.75 keeps a
#: 160 wpm script at roughly 280 Chinese characters per minute.
CHINESE_CPM_FACTOR = 1.75

#: ``timeline_v3`` rejects empty ranges (``source_out_ms > source_in_ms``),
#: so every generated clip is at least one millisecond long.
MIN_CLIP_DURATION_MS = 1

#: Transitions that cannot carry a duration.
ZERO_DURATION_TRANSITIONS = ("cut", "none")

_CJK_PATTERN = re.compile(r"[㐅-䶿一-鿿豈-﫿々〇]")
_LATIN_WORD_PATTERN = re.compile(r"[A-Za-z0-9]+(?:['’][A-Za-z0-9]+)*")
_TRANSITION_SLUG = re.compile(r"[a-z][a-z0-9_-]{0,31}\Z")

_MS_PER_MINUTE = 60000.0


class AudioDrivenTimelineError(ValueError):
    """Raised for malformed script input / build options.

    Carries a stable ``code`` so API layers can map it to a machine
    readable error without string matching.
    """

    code = "AUDIO_DRIVEN_TIMELINE_ERROR"

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        if code:
            self.code = code


# ---------------------------------------------------------------------------
# structured input / output
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ScriptSceneInput:
    """One scene of a structured script.

    ``measured_audio_ms`` is the real length of the narration take when it
    is already known; leave it ``None`` to let the WPM estimator decide.
    ``min_duration_ms`` is a hard floor for the scene duration.
    ``transition_type`` / ``transition_ms`` describe the transition at the
    end of the scene (e.g. ``"fade"`` / ``500``).
    """

    scene_index: int
    narration_text: str = ""
    visual_prompt: str = ""
    video_asset_ref: str = ""
    audio_asset_ref: str = ""
    measured_audio_ms: Optional[int] = None
    min_duration_ms: int = 0
    transition_type: str = "cut"
    transition_ms: int = 0


@dataclass(frozen=True)
class AudioDrivenBuildOptions:
    """Build-time options for :func:`build_audio_driven_timeline`."""

    cut_name: str = DEFAULT_CUT_NAME
    bgm_asset_ref: str = ""
    wpm_fallback: float = DEFAULT_WPM
    scene_gap_ms: int = 0
    auto_pin: bool = False
    # Optional metadata; harmless additions with safe defaults.
    title: str = ""
    description: str = ""
    actor_id: Optional[int] = None
    bgm_source_version: str = ""


@dataclass(frozen=True)
class TextUnits:
    """Narration text split into speaking units."""

    cjk_chars: int
    latin_words: int

    @property
    def total(self) -> int:
        return int(self.cjk_chars) + int(self.latin_words)


@dataclass(frozen=True)
class SceneLayout:
    """Computed placement of one scene on the timeline."""

    scene_index: int
    timeline_start_ms: int
    timeline_end_ms: int
    scene_duration_ms: int
    narration_duration_ms: int
    timing_source: str
    transition_type: str
    transition_ms: int
    has_audio: bool
    has_subtitle: bool

    @property
    def duration_ms(self) -> int:
        return int(self.scene_duration_ms)


@dataclass(frozen=True)
class AudioDrivenPlan:
    """Pure, DB-free layout plan for a script."""

    scene_layouts: tuple[SceneLayout, ...]
    total_duration_ms: int

    @property
    def scene_count(self) -> int:
        return len(self.scene_layouts)


@dataclass
class AudioDrivenTimelineResult:
    """What the builder produced for one script."""

    cut: TimelineCut
    clips: list[TimelineClip]
    plan: AudioDrivenPlan
    pin: Optional[TimelinePin] = None

    @property
    def total_duration_ms(self) -> int:
        return int(self.plan.total_duration_ms)


# ---------------------------------------------------------------------------
# text measurement / duration estimation
# ---------------------------------------------------------------------------


def count_text_units(narration_text: str) -> TextUnits:
    """Split narration text into CJK characters and Latin words.

    Punctuation and whitespace are ignored; scripts that are neither CJK
    nor Latin (kana, Hangul, ...) are not counted, so their scenes rely on
    ``min_duration_ms`` or a measured take.
    """
    if not isinstance(narration_text, str):
        raise AudioDrivenTimelineError("narration_text must be a string")
    return TextUnits(
        cjk_chars=len(_CJK_PATTERN.findall(narration_text)),
        latin_words=len(_LATIN_WORD_PATTERN.findall(narration_text)),
    )


def _validate_wpm(wpm_fallback: Any) -> float:
    if isinstance(wpm_fallback, bool) or not isinstance(wpm_fallback, (int, float)):
        raise AudioDrivenTimelineError("wpm_fallback must be a number")
    value = float(wpm_fallback)
    if not math.isfinite(value) or value <= 0 or value > 1000:
        raise AudioDrivenTimelineError("wpm_fallback must be > 0 and <= 1000")
    return value


def estimate_narration_duration_ms(
    narration_text: str, wpm_fallback: float = DEFAULT_WPM
) -> int:
    """Estimate how long a narration line takes to speak.

    Latin words are paced at ``wpm_fallback`` words per minute, CJK
    characters at ``wpm_fallback * CHINESE_CPM_FACTOR`` characters per
    minute. The result is rounded up to whole milliseconds; empty text
    estimates to ``0``.
    """
    wpm = _validate_wpm(wpm_fallback)
    units = count_text_units(narration_text)
    if units.total == 0:
        return 0
    english_ms = units.latin_words * _MS_PER_MINUTE / wpm
    chinese_ms = units.cjk_chars * _MS_PER_MINUTE / (wpm * CHINESE_CPM_FACTOR)
    return int(math.ceil(english_ms + chinese_ms))


# ---------------------------------------------------------------------------
# validation helpers
# ---------------------------------------------------------------------------


def _normalize_scene(scene: Any) -> ScriptSceneInput:
    if isinstance(scene, ScriptSceneInput):
        return scene
    if isinstance(scene, Mapping):
        allowed = {f.name for f in fields(ScriptSceneInput)}
        unknown = sorted(set(scene.keys()) - allowed)
        if unknown:
            raise AudioDrivenTimelineError(
                f"unknown scene fields: {unknown}", code="AUDIO_DRIVEN_UNKNOWN_FIELD"
            )
        return ScriptSceneInput(**dict(scene))
    raise AudioDrivenTimelineError(
        "each scene must be a ScriptSceneInput or a mapping",
        code="AUDIO_DRIVEN_INVALID_SCENE",
    )


def _normalize_scenes(scenes: Iterable[Any]) -> list[ScriptSceneInput]:
    if scenes is None:
        raise AudioDrivenTimelineError(
            "scenes must be a non-empty sequence", code="AUDIO_DRIVEN_NO_SCENES"
        )
    if isinstance(scenes, (str, bytes, Mapping)):
        raise AudioDrivenTimelineError(
            "scenes must be a non-empty sequence", code="AUDIO_DRIVEN_NO_SCENES"
        )
    normalized = [_normalize_scene(scene) for scene in scenes]
    if not normalized:
        raise AudioDrivenTimelineError(
            "scenes must be a non-empty sequence", code="AUDIO_DRIVEN_NO_SCENES"
        )
    return normalized


def _validate_scene(scene: ScriptSceneInput) -> None:
    if type(scene.scene_index) is not int or scene.scene_index < 0:
        raise AudioDrivenTimelineError(
            f"scene_index must be an integer >= 0 (scene {scene.scene_index!r})",
            code="AUDIO_DRIVEN_INVALID_SCENE",
        )
    if not isinstance(scene.video_asset_ref, str) or not scene.video_asset_ref.strip():
        raise AudioDrivenTimelineError(
            f"scene {scene.scene_index} requires a non-empty video_asset_ref",
            code="AUDIO_DRIVEN_MISSING_VIDEO_REF",
        )
    if scene.audio_asset_ref is not None and not isinstance(scene.audio_asset_ref, str):
        raise AudioDrivenTimelineError(
            f"scene {scene.scene_index} audio_asset_ref must be a string",
            code="AUDIO_DRIVEN_INVALID_SCENE",
        )
    if scene.measured_audio_ms is not None:
        if type(scene.measured_audio_ms) is not int or scene.measured_audio_ms < 1:
            raise AudioDrivenTimelineError(
                f"scene {scene.scene_index} measured_audio_ms must be an integer >= 1",
                code="AUDIO_DRIVEN_INVALID_SCENE",
            )
    if type(scene.min_duration_ms) is not int or scene.min_duration_ms < 0:
        raise AudioDrivenTimelineError(
            f"scene {scene.scene_index} min_duration_ms must be an integer >= 0",
            code="AUDIO_DRIVEN_INVALID_SCENE",
        )
    transition = scene.transition_type or "cut"
    if not isinstance(transition, str) or not _TRANSITION_SLUG.fullmatch(transition.strip()):
        raise AudioDrivenTimelineError(
            f"scene {scene.scene_index} transition_type must be a lowercase slug",
            code="AUDIO_DRIVEN_INVALID_TRANSITION",
        )
    if type(scene.transition_ms) is not int or scene.transition_ms < 0:
        raise AudioDrivenTimelineError(
            f"scene {scene.scene_index} transition_ms must be an integer >= 0",
            code="AUDIO_DRIVEN_INVALID_TRANSITION",
        )
    if transition.strip() in ZERO_DURATION_TRANSITIONS and scene.transition_ms != 0:
        raise AudioDrivenTimelineError(
            f"scene {scene.scene_index} transition {transition!r} must have zero duration",
            code="AUDIO_DRIVEN_INVALID_TRANSITION",
        )


def _normalize_transition(scene: ScriptSceneInput, scene_duration_ms: int) -> tuple[str, int]:
    transition = (scene.transition_type or "cut").strip()
    transition_ms = int(scene.transition_ms)
    if transition_ms > scene_duration_ms:
        raise AudioDrivenTimelineError(
            f"scene {scene.scene_index} transition_ms ({transition_ms}) exceeds the "
            f"scene duration ({scene_duration_ms})",
            code="AUDIO_DRIVEN_INVALID_TRANSITION",
        )
    return transition, transition_ms


def _narration_duration_ms(scene: ScriptSceneInput, options: AudioDrivenBuildOptions) -> tuple[int, str]:
    if scene.measured_audio_ms is not None:
        return int(scene.measured_audio_ms), "measured_audio"
    estimate = estimate_narration_duration_ms(scene.narration_text or "", options.wpm_fallback)
    return estimate, "estimated_wpm"


# ---------------------------------------------------------------------------
# layout planning (pure)
# ---------------------------------------------------------------------------


def plan_audio_driven_layout(
    scenes: Sequence[Any], options: Optional[AudioDrivenBuildOptions] = None
) -> AudioDrivenPlan:
    """Compute the millisecond layout of a script without touching the DB."""
    opts = options or AudioDrivenBuildOptions()
    if not isinstance(opts, AudioDrivenBuildOptions):
        raise AudioDrivenTimelineError("options must be an AudioDrivenBuildOptions")
    if type(opts.scene_gap_ms) is not int or opts.scene_gap_ms < 0:
        raise AudioDrivenTimelineError(
            "scene_gap_ms must be an integer >= 0", code="AUDIO_DRIVEN_INVALID_OPTIONS"
        )
    _validate_wpm(opts.wpm_fallback)

    normalized = _normalize_scenes(scenes)
    for scene in normalized:
        _validate_scene(scene)
    ordered = sorted(normalized, key=lambda item: item.scene_index)
    seen: set[int] = set()
    for scene in ordered:
        if scene.scene_index in seen:
            raise AudioDrivenTimelineError(
                f"duplicate scene_index {scene.scene_index}",
                code="AUDIO_DRIVEN_DUPLICATE_SCENE",
            )
        seen.add(scene.scene_index)

    layouts: list[SceneLayout] = []
    cursor = 0
    for position, scene in enumerate(ordered):
        narration_ms, timing_source = _narration_duration_ms(scene, opts)
        scene_ms = max(
            int(scene.min_duration_ms), int(narration_ms), MIN_CLIP_DURATION_MS
        )
        transition, transition_ms = _normalize_transition(scene, scene_ms)
        start = cursor if position == 0 else cursor + int(opts.scene_gap_ms)
        end = start + scene_ms
        layouts.append(
            SceneLayout(
                scene_index=int(scene.scene_index),
                timeline_start_ms=int(start),
                timeline_end_ms=int(end),
                scene_duration_ms=int(scene_ms),
                narration_duration_ms=int(narration_ms),
                timing_source=timing_source,
                transition_type=transition,
                transition_ms=int(transition_ms),
                has_audio=bool(scene.audio_asset_ref) and narration_ms > 0,
                has_subtitle=bool((scene.narration_text or "").strip()) and narration_ms > 0,
            )
        )
        cursor = end

    return AudioDrivenPlan(scene_layouts=tuple(layouts), total_duration_ms=int(cursor))


# ---------------------------------------------------------------------------
# build (writes through timeline_v3)
# ---------------------------------------------------------------------------


async def build_audio_driven_timeline(
    db: AsyncSession,
    project_id: int,
    scenes: Sequence[Any],
    options: Optional[AudioDrivenBuildOptions] = None,
) -> AudioDrivenTimelineResult:
    """Build (or extend) a named cut from a structured script.

    Creates the cut named ``options.cut_name`` and writes the video /
    narration / subtitle / BGM clips through ``timeline_v3``. When
    ``options.auto_pin`` is set, the finished revision is frozen into an
    immutable ``TimelinePin`` whose digest satisfies
    ``timeline_v3.verify_timeline_pin``.

    The caller owns the transaction: this function flushes but never
    commits.
    """
    opts = options or AudioDrivenBuildOptions()
    normalized = _normalize_scenes(scenes)
    by_index = {scene.scene_index: scene for scene in normalized}
    plan = plan_audio_driven_layout(normalized, opts)

    cut = await tl.create_timeline_cut(
        db,
        project_id,
        name=opts.cut_name,
        title=opts.title,
        description=opts.description,
        actor_id=opts.actor_id,
    )
    version = int(cut.version)
    created: list[TimelineClip] = []

    for layout in plan.scene_layouts:
        scene = by_index[layout.scene_index]
        scene_properties = {
            "scene_index": int(scene.scene_index),
            "timing_source": layout.timing_source,
            "visual_prompt": scene.visual_prompt or "",
        }
        video_clip = await tl.create_timeline_clip(
            db,
            project_id,
            opts.cut_name,
            expected_version=version,
            track_kind="video",
            track_index=1,
            media_ref=scene.video_asset_ref,
            clip_ref=f"scene_{scene.scene_index:03d}_video",
            source_in_ms=0,
            source_out_ms=layout.scene_duration_ms,
            timeline_start_ms=layout.timeline_start_ms,
            transition=layout.transition_type,
            transition_duration_ms=layout.transition_ms,
            label=f"scene_{scene.scene_index:03d}",
            properties={
                **scene_properties,
                "transition_type": layout.transition_type,
                "transition_ms": layout.transition_ms,
            },
            actor_id=opts.actor_id,
        )
        version += 1
        created.append(video_clip)

        if layout.has_audio:
            audio_clip = await tl.create_timeline_clip(
                db,
                project_id,
                opts.cut_name,
                expected_version=version,
                track_kind="audio",
                track_index=1,
                media_ref=scene.audio_asset_ref,
                clip_ref=f"scene_{scene.scene_index:03d}_narration",
                source_in_ms=0,
                source_out_ms=layout.narration_duration_ms,
                timeline_start_ms=layout.timeline_start_ms,
                label=f"scene_{scene.scene_index:03d}_narration",
                properties=dict(scene_properties),
                actor_id=opts.actor_id,
            )
            version += 1
            created.append(audio_clip)

        if layout.has_subtitle:
            subtitle_clip = await tl.create_timeline_clip(
                db,
                project_id,
                opts.cut_name,
                expected_version=version,
                track_kind="subtitle",
                track_index=1,
                clip_ref=f"scene_{scene.scene_index:03d}_subtitle",
                source_in_ms=0,
                source_out_ms=layout.narration_duration_ms,
                timeline_start_ms=layout.timeline_start_ms,
                label=f"scene_{scene.scene_index:03d}_subtitle",
                properties={
                    **scene_properties,
                    "text": scene.narration_text or "",
                },
                actor_id=opts.actor_id,
            )
            version += 1
            created.append(subtitle_clip)

    if opts.bgm_asset_ref and plan.total_duration_ms > 0:
        music_clip = await tl.create_timeline_clip(
            db,
            project_id,
            opts.cut_name,
            expected_version=version,
            track_kind="music",
            track_index=1,
            media_ref=opts.bgm_asset_ref,
            clip_ref="bgm",
            source_version=opts.bgm_source_version,
            source_in_ms=0,
            source_out_ms=plan.total_duration_ms,
            timeline_start_ms=0,
            label="bgm",
            properties={
                "role": "bgm",
                "total_duration_ms": int(plan.total_duration_ms),
            },
            actor_id=opts.actor_id,
        )
        version += 1
        created.append(music_clip)

    pin: Optional[TimelinePin] = None
    if opts.auto_pin:
        pin = await tl.pin_timeline_cut(
            db,
            project_id,
            opts.cut_name,
            expected_version=version,
            label=opts.title or opts.cut_name,
            actor_id=opts.actor_id,
        )

    return AudioDrivenTimelineResult(
        cut=cut, clips=created, plan=plan, pin=pin
    )
