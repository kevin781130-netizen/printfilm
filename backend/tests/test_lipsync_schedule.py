"""CPU tests for the FP180-07 lipsync scheduling contract (pure stdlib)."""

from __future__ import annotations

import math

import pytest

from app.models import Shot
from app.services.lipsync_schedule import (
    MAX_DIALOGUE_LINES_PER_SHOT,
    MAX_SUBTITLE_CHARS,
    MAX_SPEAKERS_PER_SHOT,
    DialogueLine,
    LipsyncError,
    ScenePlan,
    build_first_batch_params,
    build_schedule,
    merge_per_speaker,
    role_restrictions,
    validate_dialogue_duration,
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
) -> DialogueLine:
    return DialogueLine(
        shot_id=shot_id,
        speaker_id=speaker,
        text=text,
        start_ms=start,
        end_ms=end,
        subtitle_text=subtitle,
    )


def _scene(
    shot_id: int,
    dialogues: list[DialogueLine],
    *,
    duration_s: float = 4.0,
    audio_start: float = 0.0,
    audio_end: float | None = None,
    audio_track: str | None = "audio.mp3",
) -> ScenePlan:
    shot = _shot(shot_id, duration_s)
    return ScenePlan.from_shot(
        shot,
        dialogues,
        audio_start_ms=audio_start,
        audio_end_ms=duration_s * 1000.0 if audio_end is None else audio_end,
        audio_track_id=audio_track,
    )


def test_build_schedule_single_speaker_alignment() -> None:
    scene = _scene(1, [_line(1, "alice", 500, 1500, "你好", "你好")])
    schedule = build_schedule(scene, tolerance_ms=40)
    assert len(schedule.entries) == 1
    entry = schedule.entries[0]
    assert entry.shot_id == 1
    assert entry.speaker_id == "alice"
    assert entry.audio_start_ms == 0.0 and entry.audio_end_ms == 4000.0
    assert entry.line_start_ms == 500.0 and entry.line_end_ms == 1500.0
    assert entry.subtitle_start_ms == 500.0 and entry.subtitle_end_ms == 1500.0
    assert entry.tolerance_ms == 40.0
    restrictions = role_restrictions(schedule)
    assert len(restrictions) == 1
    assert restrictions[0].allowed_intervals == ((500.0, 1500.0),)
    assert restrictions[0].speakers[0].speaker_id == "alice"


def test_role_restriction_excludes_other_speaker_and_non_speaking_time() -> None:
    scene = _scene(
        2,
        [
            _line(2, "alice", 0, 800, "A"),
            _line(2, "bob", 1200, 2000, "B"),
        ],
    )
    schedule = build_schedule(scene)
    restrictions = role_restrictions(schedule)[0]
    assert [s.speaker_id for s in restrictions.speakers] == ["alice", "bob"]
    alice = next(s for s in restrictions.speakers if s.speaker_id == "alice")
    bob = next(s for s in restrictions.speakers if s.speaker_id == "bob")
    assert alice.intervals == ((0.0, 800.0),)
    assert bob.intervals == ((1200.0, 2000.0),)
    assert restrictions.allowed_intervals == ((0.0, 800.0), (1200.0, 2000.0))
    # 800..1200 is non-speaking and must not be modified.
    assert all(not (a < 1200 and b > 800) for a, b in restrictions.allowed_intervals)


def test_three_speakers_allowed_four_rejected() -> None:
    dialogues = [
        _line(3, f"speaker{i}", 0, 500, f"L{i}") for i in range(MAX_SPEAKERS_PER_SHOT)
    ]
    assert len(build_schedule(_scene(3, dialogues)).entries) == 3
    dialogues.append(_line(3, "speaker4", 1000, 1500, "L4"))
    with pytest.raises(LipsyncError) as exc:
        build_schedule(_scene(3, dialogues))
    assert exc.value.code == "LIPSYNC_TOO_MANY_SPEAKERS"
    assert exc.value.shot_id == 3


def test_dialogue_outside_audio_fails_closed_with_locator() -> None:
    scene = _scene(4, [_line(4, "alice", 3900, 4100, "late")])
    with pytest.raises(LipsyncError) as exc:
        build_schedule(scene)
    assert exc.value.code == "LIPSYNC_DIALOGUE_OUTSIDE_AUDIO"
    assert exc.value.shot_id == 4
    assert exc.value.timecode == "00:00:03.900"


def test_audio_longer_than_shot_fails_closed() -> None:
    scene = _scene(
        5,
        [_line(5, "alice", 0, 1000, "x")],
        duration_s=3.0,
        audio_end=4000.0,
    )
    with pytest.raises(LipsyncError) as exc:
        build_schedule(scene)
    assert exc.value.code == "LIPSYNC_AUDIO_LONGER_THAN_SHOT"
    assert exc.value.shot_id == 5


def test_missing_audio_track_fails_closed() -> None:
    scene = ScenePlan(
        shot_id=6,
        duration_ms=4000.0,
        audio_start_ms=0.0,
        audio_end_ms=4000.0,
        audio_track_id=None,
        dialogues=(_line(6, "alice", 0, 1000, "x"),),
    )
    with pytest.raises(LipsyncError) as exc:
        build_schedule(scene)
    assert exc.value.code == "LIPSYNC_MISSING_AUDIO_TRACK"


def test_numeric_contract_rejects_bool_string_nan_inf() -> None:
    cases = [
        (True, "LIPSYNC_NON_NUMERIC"),
        ("1000", "LIPSYNC_NON_NUMERIC"),
        (math.nan, "LIPSYNC_NON_FINITE"),
        (math.inf, "LIPSYNC_NON_FINITE"),
    ]
    for value, code in cases:
        scene = _scene(7, [_line(7, "alice", 0, 1000, "x")])
        object.__setattr__(scene, "duration_ms", value)
        with pytest.raises(LipsyncError) as exc:
            build_schedule(scene)
        assert exc.value.code == code, (value, exc.value.code)


def test_subtitle_length_and_zero_width_control_rejected() -> None:
    too_long = _line(8, "alice", 0, 1000, "x", "y" * (MAX_SUBTITLE_CHARS + 1))
    with pytest.raises(LipsyncError) as exc:
        build_schedule(_scene(8, [too_long]))
    assert exc.value.code == "LIPSYNC_TEXT_TOO_LONG"

    zero_width = _line(9, "alice", 0, 1000, "x\u200by")
    with pytest.raises(LipsyncError) as exc:
        build_schedule(_scene(9, [zero_width]))
    assert exc.value.code == "LIPSYNC_CONTROL_OR_ZERO_WIDTH"

    control = _line(10, "alice", 0, 1000, "x\ty")
    with pytest.raises(LipsyncError) as exc:
        build_schedule(_scene(10, [control]))
    assert exc.value.code == "LIPSYNC_CONTROL_OR_ZERO_WIDTH"


def test_blank_and_non_string_text_rejected() -> None:
    with pytest.raises(LipsyncError) as exc:
        build_schedule(_scene(11, [_line(11, "alice", 0, 1000, "   ")]))
    assert exc.value.code == "LIPSYNC_BLANK_TEXT"

    with pytest.raises(LipsyncError) as exc:
        build_schedule(_scene(12, [_line(12, "alice", 0, 1000, 123)]))
    assert exc.value.code == "LIPSYNC_NON_TEXT"


def test_dialogue_end_not_after_start_fails() -> None:
    with pytest.raises(LipsyncError) as exc:
        build_schedule(_scene(13, [_line(13, "alice", 1000, 1000, "x")]))
    assert exc.value.code == "LIPSYNC_INVALID_INTERVAL"


def test_max_lines_per_shot_rejected() -> None:
    dialogues = [
        _line(14, "alice", i * 100, i * 100 + 50, f"L{i}") for i in range(MAX_DIALOGUE_LINES_PER_SHOT + 1)
    ]
    with pytest.raises(LipsyncError) as exc:
        build_schedule(_scene(14, dialogues))
    assert exc.value.code == "LIPSYNC_TOO_MANY_LINES"


def test_validate_dialogue_duration_consistency() -> None:
    scene = _scene(15, [_line(15, "alice", 500, 1500, "x")], duration_s=4.0)
    speech_ms, shot_ms = validate_dialogue_duration(scene)
    assert (speech_ms, shot_ms) == (1000.0, 4000.0)

    mismatched = _scene(
        16,
        [_line(16, "alice", 0, 1000, "x")],
        duration_s=4.0,
        audio_end=3500.0,
    )
    # D4: audio shorter than the shot is allowed (partial track), not an error.
    assert validate_dialogue_duration(mismatched) == (1000.0, 4000.0)
    longer = _scene(
        17,
        [_line(17, "alice", 0, 1000, "x")],
        duration_s=4.0,
        audio_end=4500.0,
    )
    with pytest.raises(LipsyncError) as exc:
        validate_dialogue_duration(longer)
    assert exc.value.code == "LIPSYNC_AUDIO_LONGER_THAN_SHOT"


def test_merge_per_speaker_order_and_missing_reference() -> None:
    scenes = [
        _scene(20, [_line(20, "bob", 1000, 1500, "B")]),
        _scene(21, [_line(21, "alice", 0, 500, "A")]),
    ]
    schedule = merge_per_speaker(scenes, speaker_references={"alice": "ref-a", "bob": "ref-b"})
    assert [e.speaker_id for e in schedule.entries] == ["alice", "bob"]
    assert [e.shot_id for e in schedule.entries] == [21, 20]
    restrictions = {r.shot_id: r for r in schedule.restrictions}
    assert restrictions[20].allowed_intervals == ((1000.0, 1500.0),)
    assert restrictions[21].allowed_intervals == ((0.0, 500.0),)

    with pytest.raises(LipsyncError) as exc:
        merge_per_speaker(scenes, speaker_references={"alice": "ref-a"})
    assert exc.value.code == "LIPSYNC_MISSING_SPEAKER_REFERENCE"
    assert exc.value.shot_id == 20
    assert exc.value.timecode == "00:00:01.000"


def test_merge_missing_audio_and_audio_length_fails_closed() -> None:
    missing_track = ScenePlan(
        shot_id=22,
        duration_ms=4000.0,
        audio_start_ms=0.0,
        audio_end_ms=4000.0,
        audio_track_id=None,
        dialogues=(_line(22, "alice", 0, 1000, "x"),),
    )
    with pytest.raises(LipsyncError) as exc:
        merge_per_speaker([missing_track], speaker_references={"alice": "r"})
    assert exc.value.code == "LIPSYNC_MISSING_AUDIO_TRACK"

    # D4: audio shorter than the shot is valid in merge too (partial track).
    shorter = _scene(
        23,
        [_line(23, "alice", 0, 1000, "x")],
        duration_s=4.0,
        audio_end=3000.0,
    )
    merged = merge_per_speaker([shorter], speaker_references={"alice": "r"})
    assert merged.entries[0].audio_end_ms == 3000.0


def test_merge_count_limits() -> None:
    scenes = [
        _scene(i, [_line(i, "alice", 0, 100, "x")]) for i in range(1, 202)
    ]
    with pytest.raises(LipsyncError) as exc:
        merge_per_speaker(scenes, speaker_references={"alice": "r"})
    assert exc.value.code == "LIPSYNC_TOO_MANY_SHOTS"


def test_first_batch_params_fields_and_validation() -> None:
    params = build_first_batch_params(
        leading_silence_ms=120.0,
        padding_ms=80.0,
        guidance_scale=1.0,
    )
    assert params["first_batch_leading_silence_ms"] == 120.0
    assert params["preroll_padding_ms"] == 80.0
    assert params["boundary_padding_ms"] == 80.0
    assert params["guidance_scale_first_batch"] == 1.0

    for kwargs in (
        {"leading_silence_ms": -1},
        {"padding_ms": -1},
        {"guidance_scale": 0},
        {"leading_silence_ms": math.nan},
        {"guidance_scale": "1.0"},
    ):
        with pytest.raises(LipsyncError):
            build_first_batch_params(**kwargs)


def test_from_shot_uses_real_shot_duration_and_audio_url() -> None:
    shot = _shot(30, duration_s=2.5, audio="dialogue.wav")
    scene = ScenePlan.from_shot(shot, [_line(30, "alice", 0, 1000, "x")])
    assert scene.duration_ms == 2500.0
    assert scene.audio_track_id == "dialogue.wav"
    schedule = build_schedule(scene)
    assert schedule.entries[0].audio_end_ms == 2500.0


def test_schedule_is_deterministic() -> None:
    scenes = [
        _scene(40, [_line(40, "bob", 2000, 2500, "B")]),
        _scene(41, [_line(41, "alice", 0, 1000, "A")]),
        _scene(42, [_line(42, "bob", 0, 800, "B2")]),
    ]
    refs = {"alice": "ra", "bob": "rb"}
    first = merge_per_speaker(scenes, speaker_references=refs)
    second = merge_per_speaker(list(reversed(scenes)), speaker_references=refs)
    assert first == second
    assert [e.line_start_ms for e in first.entries] == [0.0, 0.0, 2000.0]


def test_finite_and_positive_tolerance_required() -> None:
    scene = _scene(50, [_line(50, "alice", 0, 1000, "x")])
    with pytest.raises(LipsyncError) as exc:
        build_schedule(scene, tolerance_ms=True)
    assert exc.value.code == "LIPSYNC_NON_NUMERIC"
    with pytest.raises(LipsyncError) as exc:
        build_schedule(scene, tolerance_ms=math.inf)
    assert exc.value.code == "LIPSYNC_NON_FINITE"


def test_no_dialogue_fails_closed() -> None:
    with pytest.raises(LipsyncError) as exc:
        build_schedule(_scene(51, []))
    assert exc.value.code == "LIPSYNC_NO_DIALOGUE"
