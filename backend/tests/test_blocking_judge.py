"""director-blocking-judge 純函式測試：H1-H5 硬觸發、S1-S4 硬跳過、加權計分、省算力後處理。"""
from __future__ import annotations

import pytest

from app.services.blocking.judge import (
    MAX_WHITEBOX_PER_SCENE,
    VERDICT_REVIEW,
    VERDICT_SKIP,
    VERDICT_WHITEBOX,
    judge_shot,
    judge_shots,
)


def shot(**over):
    base = {"shot_id": "s1", "scene_key": "A", "duration_sec": 3.0,
            "camera_move": "static", "on_screen_characters": 1,
            "moving_characters": 0, "shot_size": "medium", "dialogue": False}
    base.update(over)
    return base


# ----------------------------- 硬觸發 H1-H5 -----------------------------

def test_h1_long_take_is_whitebox():
    assert judge_shot(shot(duration_sec=6.0))["verdict"] == VERDICT_WHITEBOX


def test_h2_tracking_or_arc_is_whitebox():
    for move in ("tracking", "arc"):
        assert judge_shot(shot(camera_move=move))["verdict"] == VERDICT_WHITEBOX


def test_h3_two_plus_moving_is_whitebox():
    r = judge_shot(shot(on_screen_characters=2, moving_characters=2))
    assert r["verdict"] == VERDICT_WHITEBOX and any(r_.startswith("H3") for r_ in r["reasons"])


def test_h4_axis_change_is_whitebox():
    r = judge_shot(shot(axis_change=True))
    assert r["verdict"] == VERDICT_WHITEBOX


def test_h5_large_push_pull_with_motion_is_whitebox():
    r = judge_shot(shot(camera_move="push", move_magnitude="large", moving_characters=1))
    assert r["verdict"] == VERDICT_WHITEBOX


# ----------------------------- 硬跳過 S1-S4 -----------------------------

def test_s1_static_closeup_skips():
    assert judge_shot(shot(shot_size="closeup", camera_move="static"))["verdict"] == VERDICT_SKIP


def test_s2_static_dialogue_skips():
    r = judge_shot(shot(dialogue=True, on_screen_characters=2, moving_characters=0))
    assert r["verdict"] == VERDICT_SKIP


def test_s3_empty_shot_skips():
    assert judge_shot(shot(on_screen_characters=0))["verdict"] == VERDICT_SKIP


def test_s4_insert_shot_skips():
    assert judge_shot(shot(duration_sec=1.2))["verdict"] == VERDICT_SKIP


# ----------------------------- 加權計分 -----------------------------

def test_weighted_score_5_is_whitebox():
    # 兩個移動角色（+4）＋ prop_interaction（+2）＝ 6 ≥ 5。
    r = judge_shot(shot(moving_characters=2, prop_interaction=True))
    assert r["verdict"] == VERDICT_WHITEBOX and any(r_.startswith("weighted_score=6") for r_ in r["reasons"])


def test_weighted_score_3_to_4_is_review():
    # 一個移動角色（+2）＋ pan/tilt（+1）＝ 3 → REVIEW。
    r = judge_shot(shot(moving_characters=1, pan_tilt=True))
    assert r["verdict"] == VERDICT_REVIEW


def test_weighted_score_below_3_is_skip():
    # 全體靜止固定機位（-2）→ 負分 ≤ 2 → SKIP。
    r = judge_shot(shot(all_static_locked=True, on_screen_characters=2))
    assert r["verdict"] == VERDICT_SKIP


# ----------------------------- 後處理 -----------------------------

def test_same_scene_consecutive_whitebox_merges():
    rows = judge_shots([
        shot(shot_id="s1", scene_key="A", duration_sec=7),
        shot(shot_id="s2", scene_key="A", duration_sec=6.5),
        shot(shot_id="s3", scene_key="B", duration_sec=6.4),
    ])
    assert rows[0]["merged_with_previous"] is False
    assert rows[1]["merged_with_previous"] is True
    assert rows[2]["merged_with_previous"] is False


def test_scene_whitebox_cap_downgrades_excess_to_review():
    shots = [shot(shot_id=f"s{i}", scene_key="A", duration_sec=6.0 + i * 0.1)
             for i in range(MAX_WHITEBOX_PER_SCENE + 1)]
    rows = judge_shots(shots)
    white = [r for r in rows if r["verdict"] == VERDICT_WHITEBOX]
    review = [r for r in rows if r["verdict"] == VERDICT_REVIEW and any("SCENE_WHITEBOX_CAP" in x for x in r["reasons"])]
    assert len(white) == MAX_WHITEBOX_PER_SCENE and len(review) == 1


def test_axis_180_suspect_forces_review():
    rows = judge_shots([
        shot(shot_id="s1", camera_side="left", on_screen_characters=2, dialogue=True),
        shot(shot_id="s2", camera_side="right", on_screen_characters=2, dialogue=True),
    ])
    assert rows[1]["verdict"] == VERDICT_REVIEW
    assert any("AXIS_180_SUSPECT" in x for x in rows[1]["reasons"])
    # 宣告 axis_change 的鏡頭吃 H4 硬觸發，不受影響
    rows = judge_shots([
        shot(shot_id="s1", camera_side="left"),
        shot(shot_id="s2", camera_side="right", axis_change=True),
    ])
    assert rows[1]["verdict"] == VERDICT_WHITEBOX


def test_judge_shots_is_deterministic_and_pure():
    shots = [shot(shot_id="s1", duration_sec=7), shot(shot_id="s2", moving_characters=1, pan_tilt=True)]
    first = judge_shots(shots)
    second = judge_shots(shots)
    assert first == second
    with pytest.raises(TypeError):
        judge_shots("not a list")
