"""K05-B：11 景別＋14 運鏡 Enum、FOV/DOF 純 Python 計算與軸線/正反打/視線/動作匹配檢查器測試（L2）。"""
from __future__ import annotations

import copy
import math

import pytest

from app.director_core.cinematography_rules import (
    CameraMovement,
    CinematographyError,
    CinematographyViolation,
    ShotSize,
    compute_dof_approx,
    compute_horizontal_fov_deg,
    evaluate_sequence_cinematography,
    evaluate_shot_pair_cinematography,
)


def test_enums_cover_all_11_shot_sizes_and_14_movements():
    expected_sizes = {
        "extreme_wide",
        "wide",
        "full",
        "medium_wide",
        "medium",
        "medium_close_up",
        "close_up",
        "extreme_close_up",
        "insert",
        "pov",
        "ots",
    }
    assert {s.value for s in ShotSize} == expected_sizes
    assert len(ShotSize) == 11

    expected_movements = {
        "pan",
        "tilt",
        "dolly_in",
        "dolly_out",
        "truck",
        "tracking",
        "orbit",
        "crane",
        "jib",
        "zoom",
        "handheld",
        "steadicam",
        "whip_pan",
        "rack_focus",
        "follow_focus",
    }
    assert {m.value for m in CameraMovement} == expected_movements


def test_fov_and_dof_approx_calculation_and_invalid_inputs():
    fov_50 = compute_horizontal_fov_deg(50.0, sensor_width_mm=36.0)
    assert math.isclose(fov_50, 39.59775, rel_tol=1e-4)

    dof = compute_dof_approx(focal_mm=50.0, aperture=2.8, focus_distance_m=3.0, coc_mm=0.03)
    assert dof["hyperfocal_m"] > 20.0
    assert 0.0 < dof["near_m"] < 3.0 < dof["far_m"]
    assert math.isclose(dof["total_dof_m"], dof["far_m"] - dof["near_m"], rel_tol=1e-6)

    # 對焦超過超焦距 → 遠景深為無限遠
    dof_inf = compute_dof_approx(focal_mm=24.0, aperture=8.0, focus_distance_m=50.0, coc_mm=0.03)
    assert math.isinf(dof_inf["far_m"])
    assert math.isinf(dof_inf["total_dof_m"])

    for bad in (0.0, -10.0, math.nan, math.inf, -math.inf, True):
        with pytest.raises(CinematographyError) as exc_fov:
            compute_horizontal_fov_deg(bad)  # type: ignore[arg-type]
        assert exc_fov.value.code == "INVALID_OPTICS_PARAM"
        with pytest.raises(CinematographyError) as exc_dof:
            compute_dof_approx(50.0, bad, 3.0)  # type: ignore[arg-type]
        assert exc_dof.value.code == "INVALID_OPTICS_PARAM"


def test_axis_180_compliant_violation_and_on_axis_boundary():
    # 2D 座標法：角色 A=(0,0)、B=(10,0)，軸線為 y=0
    shot_a = {
        "shot_id": "S01",
        "scene_id": "SC1",
        "camera_pos": (5.0, -4.0),
        "subject_a_pos": (0.0, 0.0),
        "subject_b_pos": (10.0, 0.0),
    }
    shot_b_same_side = {
        "shot_id": "S02",
        "scene_id": "SC1",
        "camera_pos": (8.0, -2.5),
        "subject_a_pos": (0.0, 0.0),
        "subject_b_pos": (10.0, 0.0),
    }
    shot_b_crossed = {
        "shot_id": "S03",
        "scene_id": "SC1",
        "camera_pos": (5.0, 4.0),
        "subject_a_pos": (0.0, 0.0),
        "subject_b_pos": (10.0, 0.0),
    }
    shot_b_on_axis = {
        "shot_id": "S04",
        "scene_id": "SC1",
        "camera_pos": (12.0, 0.0),  # 剛好落在軸線上（neutral）
        "subject_a_pos": (0.0, 0.0),
        "subject_b_pos": (10.0, 0.0),
    }

    assert evaluate_shot_pair_cinematography(shot_a, shot_b_same_side) == []
    assert evaluate_shot_pair_cinematography(shot_a, shot_b_on_axis) == []

    violations = evaluate_shot_pair_cinematography(shot_a, shot_b_crossed)
    assert len(violations) == 1
    v = violations[0]
    assert isinstance(v, CinematographyViolation)
    assert v.code == "AXIS_180"
    assert v.severity == "error"
    assert v.shot_a_id == "S01" and v.shot_b_id == "S03"


def test_crossing_exception_with_reason_waives_without_reason_fails_closed():
    shot_a = {"shot_id": "S01", "scene_id": "SC1", "axis_side": "left"}
    shot_b_valid_exc = {
        "shot_id": "S02",
        "scene_id": "SC1",
        "axis_side": "right",
        "crossing_exception": True,
        "crossing_reason": "Deliberate disorientation during betrayal reveal",
    }
    res_waived = evaluate_shot_pair_cinematography(shot_a, shot_b_valid_exc)
    assert len(res_waived) == 1
    assert res_waived[0].code == "AXIS_180"
    assert res_waived[0].severity == "info"
    assert res_waived[0].evidence["waived"] is True

    # 無理由僅設 crossing_exception=True → fail-closed 仍為 error
    shot_b_empty_reason = {
        "shot_id": "S03",
        "scene_id": "SC1",
        "axis_side": "right",
        "crossing_exception": True,
        "crossing_reason": "   ",
    }
    res_fail = evaluate_shot_pair_cinematography(shot_a, shot_b_empty_reason)
    assert len(res_fail) == 1
    assert res_fail[0].code == "AXIS_180"
    assert res_fail[0].severity == "error"
    assert res_fail[0].evidence["reason_missing"] is True


def test_screen_direction_eyeline_and_shot_reverse_shot():
    # 合規正反打 + 畫面方向一致
    ok_a = {
        "shot_id": "S10",
        "scene_id": "SC2",
        "subject_id": "alice",
        "target_id": "bob",
        "eyeline": "screen_right",
        "screen_direction": "left_to_right",
        "is_reverse_shot": True,
        "axis_side": "left",
    }
    ok_b = {
        "shot_id": "S11",
        "scene_id": "SC2",
        "subject_id": "bob",
        "target_id": "alice",
        "eyeline": "screen_left",
        "screen_direction": "left_to_right",
        "is_reverse_shot": True,
        "axis_side": "left",
    }
    assert evaluate_shot_pair_cinematography(ok_a, ok_b) == []

    # 違規：畫面方向反轉 + 互看卻同向視線 + 正反打結構不一致
    bad_b = {
        "shot_id": "S12",
        "scene_id": "SC2",
        "subject_id": "bob",
        "target_id": "alice",
        "eyeline": "screen_right",  # 與 alice 同看右邊 → EYELINE_MISMATCH
        "screen_direction": "right_to_left",  # 方向反轉 → SCREEN_DIRECTION
        "is_reverse_shot": True,
        "axis_side": "right",  # 正反打換邊 → AXIS_180 + SHOT_REVERSE_SHOT_BREAK
    }
    codes = {v.code for v in evaluate_shot_pair_cinematography(ok_a, bad_b)}
    assert "SCREEN_DIRECTION" in codes
    assert "EYELINE_MISMATCH" in codes
    assert "SHOT_REVERSE_SHOT_BREAK" in codes
    assert "AXIS_180" in codes


def test_match_on_action_and_spatial_continuity_and_input_immutability():
    seq = [
        {
            "shot_id": "S20",
            "scene_id": "SC3",
            "action_id": "open_door",
            "action_progress": 0.4,
            "character_positions": {"alice": (1.0, 2.0)},
        },
        {
            "shot_id": "S21",
            "scene_id": "SC3",
            "action_id": "open_door",
            "action_progress": 0.7,
            "character_positions": {"alice": (1.4, 2.2)},
        },
        {
            "shot_id": "S22",
            "scene_id": "SC3",
            "action_id": "open_door",
            "action_progress": 0.1,  # 明顯倒退 → MATCH_ON_ACTION_BREAK
            "character_positions": {"alice": (15.0, 2.2)},  # 瞬移 → SPATIAL_CONTINUITY_BREAK
        },
    ]
    before = copy.deepcopy(seq)
    violations = evaluate_sequence_cinematography(seq)
    assert seq == before, "檢查器不得修改輸入資料"

    codes_21_22 = {v.code for v in violations if v.shot_a_id == "S21" and v.shot_b_id == "S22"}
    assert codes_21_22 == {"MATCH_ON_ACTION_BREAK", "SPATIAL_CONTINUITY_BREAK"}

    # 跨場（不同 scene_id）不報同場連戲錯誤
    cross_scene = [
        {"shot_id": "S30", "scene_id": "SC3", "axis_side": "left", "screen_direction": "left_to_right"},
        {"shot_id": "S31", "scene_id": "SC4", "axis_side": "right", "screen_direction": "right_to_left"},
    ]
    assert evaluate_sequence_cinematography(cross_scene) == []
