"""FP180-A11-FIX1 regression tests (D1-D6 and extra hardening)."""

from __future__ import annotations

import math

import pytest

from app.models import Shot
from app.services.lipsync_schedule import (
    MAX_DIALOGUE_LINES_PER_SHOT,
    MAX_SUBTITLE_CHARS,
    DialogueLine,
    LipsyncError,
    ScenePlan,
    build_first_batch_params,
    build_schedule,
    dialogue_from_shot,
    merge_per_speaker,
)


def _shot(shot_id: int, duration_s: float = 4.0, audio: str = "audio.mp3") -> Shot:
    return Shot(id=shot_id, duration=duration_s, audio_url=audio)


def _line(
    shot_id: int,
    speaker: str,
    start: float,
    end: float,
    text: str = "你好",
    subtitle: str | None = None,
    *,
    sub_start: float | None = None,
    sub_end: float | None = None,
) -> DialogueLine:
    return DialogueLine(
        shot_id=shot_id,
        speaker_id=speaker,
        text=text,
        start_ms=start,
        end_ms=end,
        subtitle_text=subtitle,
        subtitle_start_ms=sub_start,
        subtitle_end_ms=sub_end,
    )


def _scene(
    shot_id: int,
    dialogues: list[DialogueLine],
    *,
    duration_s: float = 4.0,
    audio_start: float = 0.0,
    audio_end: float | None = None,
    audio_track: str | None = "audio.mp3",
    offset_ms: float = 0.0,
) -> ScenePlan:
    shot = _shot(shot_id, duration_s)
    return ScenePlan.from_shot(
        shot,
        dialogues,
        audio_start_ms=audio_start,
        audio_end_ms=duration_s * 1000.0 if audio_end is None else audio_end,
        audio_track_id=audio_track,
        offset_ms=offset_ms,
    )


def test_d1_huge_ints_and_nan_raise_contract_errors() -> None:
    huge = 10**400
    for field_name in ("start", "end"):
        kwargs = {"start_ms": 0.0, "end_ms": 1000.0}
        kwargs[f"{field_name}_ms"] = huge
        line = DialogueLine(shot_id=1, speaker_id="a", text="x", **kwargs)
        scene = ScenePlan(
            shot_id=1,
            duration_ms=4000.0,
            audio_start_ms=0.0,
            audio_end_ms=4000.0,
            audio_track_id="a.mp3",
            dialogues=(line,),
        )
        with pytest.raises(LipsyncError) as exc:
            build_schedule(scene)
        assert exc.value.code == "LIPSYNC_NON_FINITE"

    for bad in (math.nan, math.inf, -math.inf):
        scene = _scene(2, [_line(2, "a", 0, 1000, "x")])
        object.__setattr__(scene, "duration_ms", bad)
        with pytest.raises(LipsyncError) as exc:
            build_schedule(scene)
        assert exc.value.code == "LIPSYNC_NON_FINITE"

    scene = _scene(3, [_line(3, "a", 0, 1000, "x")])
    object.__setattr__(scene, "duration_ms", huge)
    with pytest.raises(LipsyncError) as exc:
        build_schedule(scene)
    assert exc.value.code == "LIPSYNC_NON_FINITE"

    with pytest.raises(LipsyncError) as exc:
        build_schedule(scene, tolerance_ms=huge)
    assert exc.value.code == "LIPSYNC_NON_FINITE"


def test_d2_subtitle_independent_39_40_41_boundary() -> None:
    # subtitle starts 39ms before audio: allowed at tol 40, not at 39
    scene = _scene(4, [_line(4, "a", 0, 1000, "x", sub_start=-39.0)])
    assert build_schedule(scene).entries[0].subtitle_start_ms == -39.0
    with pytest.raises(LipsyncError) as exc:
        build_schedule(scene, tolerance_ms=38)
    assert exc.value.code == "LIPSYNC_SUBTITLE_OUTSIDE_AUDIO"

    scene41 = _scene(5, [_line(5, "a", 0, 1000, "x", sub_start=-41.0)])
    with pytest.raises(LipsyncError) as exc:
        build_schedule(scene41)
    assert exc.value.code == "LIPSYNC_SUBTITLE_OUTSIDE_AUDIO"

    # subtitle ends 40ms after audio: allowed at tol 40, 41 fails
    scene_end_ok = _scene(6, [_line(6, "a", 0, 1000, "x", sub_end=4040.0)])
    assert build_schedule(scene_end_ok).entries[0].subtitle_end_ms == 4040.0
    scene_end_bad = _scene(7, [_line(7, "a", 0, 1000, "x", sub_end=4041.0)])
    with pytest.raises(LipsyncError) as exc:
        build_schedule(scene_end_bad)
    assert exc.value.code == "LIPSYNC_SUBTITLE_OUTSIDE_AUDIO"

    # dialogue itself still must lie inside audio without tolerance
    dialogue_bad = _scene(8, [_line(8, "a", 0, 4041, "x")])
    with pytest.raises(LipsyncError) as exc:
        build_schedule(dialogue_bad)
    assert exc.value.code == "LIPSYNC_DIALOGUE_OUTSIDE_AUDIO"


def test_d2_narration_and_overlay_subtitle_used() -> None:
    shot = Shot(id=9, duration=4.0, audio_url="a.mp3", narration="你好", overlay_subtitle="hello")
    line = dialogue_from_shot(shot, "speaker1", 0, 1000)
    assert line.text == "你好"
    assert line.subtitle_text == "hello"
    schedule = build_schedule(ScenePlan.from_shot(shot, [line]))
    assert schedule.entries[0].subtitle_start_ms == 0.0
    assert schedule.entries[0].subtitle_end_ms == 1000.0

    shot2 = Shot(id=10, duration=4.0, audio_url="a.mp3", narration="你好", overlay_subtitle="")
    line2 = dialogue_from_shot(shot2, "speaker1", 0, 1000)
    assert line2.subtitle_text == "你好"


def test_d3_absolute_time_ordering_with_shot_offsets() -> None:
    s1 = _scene(1, [_line(1, "a", 0, 1000, "A")], offset_ms=0)
    s2 = _scene(2, [_line(2, "a", 0, 500, "B")], offset_ms=5000)
    s3 = _scene(3, [_line(3, "b", 0, 1000, "C")], offset_ms=1000)
    scenes = [s2, s1, s3]  # shot order is NOT chronological
    schedule = merge_per_speaker(scenes, speaker_references={"a": "ra", "b": "rb"})
    assert [e.shot_id for e in schedule.entries] == [1, 3, 2]
    assert [e.absolute_start_ms for e in schedule.entries] == [0.0, 1000.0, 5000.0]

    reversed_schedule = merge_per_speaker(
        list(reversed(scenes)), speaker_references={"a": "ra", "b": "rb"}
    )
    assert reversed_schedule == schedule


def test_d4_integer_ms_and_audio_shorter_than_shot() -> None:
    scene = _scene(
        10,
        [_line(10, "a", 0, 1000, "x")],
        duration_s=8.05,
        audio_end=8050.0,
    )
    assert build_schedule(scene).entries[0].audio_end_ms == 8050.0

    shorter = _scene(
        11,
        [_line(11, "a", 0, 1000, "x")],
        duration_s=8.05,
        audio_end=8000.0,
    )
    assert build_schedule(shorter).entries[0].audio_end_ms == 8000.0

    longer = _scene(
        12,
        [_line(12, "a", 0, 1000, "x")],
        duration_s=8.05,
        audio_end=8100.0,
    )
    with pytest.raises(LipsyncError) as exc:
        build_schedule(longer)
    assert exc.value.code == "LIPSYNC_AUDIO_LONGER_THAN_SHOT"


def test_d5_audio_track_id_and_references_validation() -> None:
    for bad_track in ("", "   ", "a\x00b", "x" * 256):
        scene = _scene(20, [_line(20, "a", 0, 1000, "x")], audio_track=bad_track)
        with pytest.raises(LipsyncError) as exc:
            build_schedule(scene)
        assert exc.value.code == "LIPSYNC_INVALID_AUDIO_TRACK"

    good = _scene(21, [_line(21, "a", 0, 1000, "x")])
    with pytest.raises(LipsyncError) as exc:
        merge_per_speaker([good], speaker_references={"a": ""})
    assert exc.value.code == "LIPSYNC_MISSING_SPEAKER_REFERENCE"

    with pytest.raises(LipsyncError) as exc:
        merge_per_speaker([good], speaker_references=["a"])
    assert exc.value.code == "LIPSYNC_INVALID_REFERENCES"

    with pytest.raises(LipsyncError) as exc:
        merge_per_speaker([good, good], speaker_references={"a": "r"})
    assert exc.value.code == "LIPSYNC_DUPLICATE_SHOT"

    mismatched = _scene(22, [_line(99, "a", 0, 1000, "x")])
    with pytest.raises(LipsyncError) as exc:
        build_schedule(mismatched)
    assert exc.value.code == "LIPSYNC_SHOT_MISMATCH"

    spaced = _scene(23, [_line(23, " a", 0, 1000, "x")])
    with pytest.raises(LipsyncError) as exc:
        build_schedule(spaced)
    assert exc.value.code == "LIPSYNC_INVALID_SPEAKER_ID"


def test_d5_generators_none_and_invisible_chars() -> None:
    gen = (line for line in [_line(30, "a", 0, 1000, "x")])
    scene = ScenePlan(
        shot_id=30,
        duration_ms=4000.0,
        audio_start_ms=0.0,
        audio_end_ms=4000.0,
        audio_track_id="a.mp3",
        dialogues=gen,
    )
    assert len(build_schedule(scene).entries) == 1

    none_scene = ScenePlan(
        shot_id=31,
        duration_ms=4000.0,
        audio_start_ms=0.0,
        audio_end_ms=4000.0,
        audio_track_id="a.mp3",
        dialogues=None,
    )
    with pytest.raises(LipsyncError) as exc:
        build_schedule(none_scene)
    assert exc.value.code == "LIPSYNC_NO_DIALOGUE"

    for bad_char in ("\u202e", "\u2028", "\u00ad"):
        scene = _scene(32, [_line(32, "a", 0, 1000, f"x{bad_char}y")])
        with pytest.raises(LipsyncError) as exc:
            build_schedule(scene)
        assert exc.value.code == "LIPSYNC_CONTROL_OR_ZERO_WIDTH"


def test_d6_first_batch_mapping_validation_and_defaults() -> None:
    scene = _scene(40, [_line(40, "a", 0, 1000, "x")])
    default = build_schedule(scene, first_batch={})
    params = default.entries[0].provider_params
    assert params["guidance_scale_first_batch"] == 1.0
    assert params["dtype"] == "fp32"
    assert params["unet_cfg"] == 1.0

    with pytest.raises(LipsyncError) as exc:
        build_schedule(scene, first_batch={"bogus": 1})
    assert exc.value.code == "LIPSYNC_INVALID_FIRST_BATCH"

    with pytest.raises(LipsyncError) as exc:
        build_schedule(scene, first_batch={"leading_silence_ms": math.nan})
    assert exc.value.code == "LIPSYNC_NON_FINITE"

    with pytest.raises(LipsyncError) as exc:
        build_schedule(scene, first_batch={"dtype": "fp16"})
    assert exc.value.code == "LIPSYNC_INVALID_FIRST_BATCH"

    with pytest.raises(LipsyncError) as exc:
        build_schedule(scene, first_batch={"unet_cfg": 0})
    assert exc.value.code == "LIPSYNC_INVALID_FIRST_BATCH"

    bf16 = build_first_batch_params(dtype="bf16", unet_cfg=2.0, guidance_scale=1.0)
    assert bf16["dtype"] == "bf16" and bf16["unet_cfg"] == 2.0
    assert build_schedule(scene, first_batch=bf16).entries[0].provider_params["dtype"] == "bf16"

    with pytest.raises(LipsyncError) as exc:
        build_schedule(scene, first_batch={"guidance_scale_first_batch": 0})
    assert exc.value.code == "LIPSYNC_INVALID_GUIDANCE_SCALE"


def test_boundaries_limits_touching_and_overlap() -> None:
    # line limit: 20 ok, 21 fail
    ok_lines = [_line(50, "a", i * 100, i * 100 + 50, f"L{i}") for i in range(MAX_DIALOGUE_LINES_PER_SHOT)]
    assert len(build_schedule(_scene(50, ok_lines)).entries) == 20
    too_many = ok_lines + [_line(50, "a", 3000, 3100, "extra")]
    with pytest.raises(LipsyncError) as exc:
        build_schedule(_scene(50, too_many))
    assert exc.value.code == "LIPSYNC_TOO_MANY_LINES"

    # subtitle limit boundary: 120 ok, 121 fail
    ok_sub = _line(51, "a", 0, 1000, "x", "y" * MAX_SUBTITLE_CHARS)
    assert len(build_schedule(_scene(51, [ok_sub])).entries) == 1
    bad_sub = _line(52, "a", 0, 1000, "x", "y" * (MAX_SUBTITLE_CHARS + 1))
    with pytest.raises(LipsyncError) as exc:
        build_schedule(_scene(52, [bad_sub]))
    assert exc.value.code == "LIPSYNC_TEXT_TOO_LONG"

    # touching intervals merge (no gap)
    touching = _scene(
        53,
        [_line(53, "a", 0, 1000, "A"), _line(53, "a", 1000, 2000, "B")],
    )
    restrictions = build_schedule(touching).restrictions[0]
    assert restrictions.allowed_intervals == ((0.0, 2000.0),)

    # overlapping speakers: union < sum, still allowed
    overlapping = _scene(
        54,
        [_line(54, "a", 0, 1500, "A"), _line(54, "b", 1000, 2000, "B")],
    )
    restrictions = build_schedule(overlapping).restrictions[0]
    assert restrictions.allowed_intervals == ((0.0, 2000.0),)
    assert len(restrictions.speakers) == 2
