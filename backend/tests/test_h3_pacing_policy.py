"""H3-P0-A2 tests: pacing contract + still-image (Ken Burns) ban."""
from __future__ import annotations

import pytest

from app.services.pacing_policy import (
    PacingError,
    assert_no_silent_downgrade,
    expected_shot_count_range,
    validate_motion_plan,
    validate_pacing,
)


def shot(d=3.0, **kw):
    s = {"duration_sec": d, "hook": False, "dialogue": False, "render": "i2v",
         "has_character": True, "has_action": True, "empty_plate": False}
    s.update(kw)
    return s


def good_plan(n=30, d=4.0):
    plan = [shot(d) for _ in range(n)]
    plan[0]["hook"] = True
    return plan


def code_of(fn, *a, **kw):
    with pytest.raises(PacingError) as ei:
        fn(*a, **kw)
    return ei.value.code


def test_shot_count_range_for_120s_is_30_to_40():
    assert expected_shot_count_range(120) == (30, 40)


def test_valid_pacing_passes_and_reports_soft_violations():
    plan = good_plan(31, 3.9)
    plan[5]["duration_sec"] = 4.8  # above default band but under hard max
    rep = validate_pacing(plan, target_total_sec=120)
    assert rep["ok"] and rep["shot_count"] == 31 and rep["soft_violations"] == [5]


def test_shot_over_hard_max_rejected_and_boundary_accepted():
    assert code_of(validate_pacing, good_plan(30, 3.9) + [shot(5.01)]) == "SHOT_TOO_LONG"
    assert validate_pacing([shot(5.0, hook=True)])["ok"]
    assert code_of(validate_pacing, [shot(12.0, hook=True)]) == "SHOT_TOO_LONG"


def test_shot_count_out_of_range_for_target():
    assert code_of(validate_pacing, good_plan(12, 10 / 3), target_total_sec=120) == "SHOT_COUNT_OUT_OF_RANGE"
    assert code_of(validate_pacing, good_plan(41, 2.9), target_total_sec=120) == "SHOT_COUNT_OUT_OF_RANGE"


def test_hook_required_within_first_three_seconds():
    plan = [shot(2.0), shot(2.0), shot(2.0, hook=True)]  # hook starts at 4.0s
    assert code_of(validate_pacing, plan) == "HOOK_MISSING"
    plan[1]["hook"] = True  # starts at 2.0s
    assert validate_pacing(plan)["ok"]
    assert code_of(validate_pacing, [shot(3.0), shot(3.0, hook=True)]) == "HOOK_MISSING"  # starts at exactly 3.0


def test_dialogue_shots_must_alternate():
    a = shot(3.0, hook=True, dialogue=True, shot_size="medium", side="A")
    same = shot(3.0, dialogue=True, shot_size="medium", side="A")
    assert code_of(validate_pacing, [a, same]) == "DIALOGUE_NO_ALTERNATION"
    assert validate_pacing([a, shot(3.0, dialogue=True, shot_size="medium", side="B")])["ok"]
    assert validate_pacing([a, shot(3.0, dialogue=True, shot_size="close", side="A")])["ok"]
    bad = shot(3.0, dialogue=True, shot_size="bogus")
    assert code_of(validate_pacing, [a, bad]) == "INVALID_SHOT_SIZE"


@pytest.mark.parametrize("bad", [True, "3", None, float("nan"), float("inf"), 0, -1, 10**400])
def test_invalid_duration_values_rejected(bad):
    assert code_of(validate_pacing, [shot(bad, hook=True)]) == "INVALID_NUMBER"


def test_structural_input_errors():
    assert code_of(validate_pacing, []) == "EMPTY_SHOTS"
    assert code_of(validate_pacing, "abc") == "INVALID_SHOTS"
    assert code_of(validate_pacing, [5]) == "INVALID_SHOTS"
    assert code_of(validate_pacing, [{"hook": True}]) == "MISSING_FIELD"


def test_motion_plan_real_video_passes():
    rep = validate_motion_plan([shot(3.0, render="fl2va"), shot(3.0, render="ref2va")])
    assert rep["ok"] and rep["still_ratio"] == 0.0


def test_ken_burns_on_character_or_action_rejected():
    still = dict(render="ken_burns", empty_plate=True, has_character=False, has_action=False)
    assert validate_motion_plan([shot(2.0, **still)] + [shot(30.0)])["ok"]
    assert code_of(validate_motion_plan, [shot(2.0, **{**still, "has_character": True})]) == "STILL_ON_CHARACTER_SHOT"
    assert code_of(validate_motion_plan, [shot(2.0, **{**still, "has_action": True})]) == "STILL_ON_CHARACTER_SHOT"
    assert code_of(validate_motion_plan, [shot(2.0, render="ken_burns")]) == "STILL_ON_CHARACTER_SHOT"


def test_ken_burns_requires_empty_plate_and_three_second_cap():
    base = dict(render="ken_burns", has_character=False, has_action=False)
    assert code_of(validate_motion_plan, [shot(2.0, empty_plate=False, **base)]) == "STILL_NOT_EMPTY_PLATE"
    assert code_of(validate_motion_plan, [shot(3.01, empty_plate=True, **base), shot(60.0)]) == "STILL_TOO_LONG"
    assert validate_motion_plan([shot(3.0, empty_plate=True, **base), shot(60.0)])["ok"]


def test_still_ratio_cap_ten_percent():
    base = dict(render="ken_burns", has_character=False, has_action=False, empty_plate=True)
    ok = [shot(3.0, **base)] + [shot(3.0) for _ in range(9)]  # exactly 10%
    assert validate_motion_plan(ok)["ok"]
    over = [shot(3.0, **base), shot(3.0, **base)] + [shot(3.0) for _ in range(10)]  # 2/12
    assert code_of(validate_motion_plan, over) == "STILL_RATIO_EXCEEDED"
    assert code_of(validate_motion_plan, [shot(2.0, **base)]) == "STILL_RATIO_EXCEEDED"  # an all-still film


def test_unknown_render_rejected():
    assert code_of(validate_motion_plan, [shot(3.0, render="slideshow")]) == "UNKNOWN_RENDER"
    assert code_of(validate_motion_plan, [shot(3.0, render=None)]) == "UNKNOWN_RENDER"


def test_no_silent_downgrade():
    assert_no_silent_downgrade("i2v", "fl2va")
    assert_no_silent_downgrade("ken_burns", "ken_burns")
    assert code_of(assert_no_silent_downgrade, "i2v", "ken_burns") == "SILENT_DOWNGRADE"
    assert code_of(assert_no_silent_downgrade, "fl2va", None) == "SILENT_DOWNGRADE"
