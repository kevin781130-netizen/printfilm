"""M1 自動分鏡規則引擎單元測試（backend/app/services/blocking/shot_planning.py）。

五規則各至少一綠測；確定性、無 I/O、無 fixtures。
"""
from __future__ import annotations

import math

import pytest

from app.services.blocking.shot_planning import (
    Actor,
    CameraSetup,
    DialogueLine,
    ShotPlanningError,
    ShotSegment,
    Vec2,
    actor_heading,
    coverage_segments,
    dialogue_cameras,
    dialogue_segments,
    estimate_line_seconds,
    find_axis_crossings,
    motion_crosses_axis,
    path_length,
    pick_primary_subject,
    plan_storyboard,
    side_sign,
    three_camera_setup,
)

# ---- 規則 5：台詞語速估切點 ----


def test_estimate_line_seconds_scales_with_length():
    assert estimate_line_seconds("你好你好你好你好你好你好你好你好") > estimate_line_seconds("你好")


def test_estimate_line_seconds_floor_and_line_end_punctuation():
    assert estimate_line_seconds("") == 0.72
    assert estimate_line_seconds("。") == 0.72
    # 行尾標點不計停頓
    assert estimate_line_seconds("你好。") == estimate_line_seconds("你好")


def test_estimate_line_seconds_punctuation_pause_order():
    base = estimate_line_seconds("你好你好")
    comma = estimate_line_seconds("你好，你好")
    ellipsis = estimate_line_seconds("你好…你好")
    assert comma > base
    assert ellipsis > comma


def test_dialogue_segments_speaker_camera_and_contiguous_cut_points():
    lines = [
        DialogueLine(speaker=0, text="你好吗"),
        DialogueLine(speaker=-1, text="△他走近"),
        DialogueLine(speaker=1, text="我很好"),
    ]
    segs = dialogue_segments(lines)
    assert [s.camera for s in segs] == [1, 0, 2]
    assert segs[0].start == 0.0
    for prev, nxt in zip(segs, segs[1:]):
        assert prev.end == nxt.start
    assert segs[0].end == estimate_line_seconds("你好吗")
    # 台詞秒數不受 pace 影響（移植語意）
    segs2 = dialogue_segments(lines, pace=1.6)
    assert [s.end for s in segs2] == [s.end for s in segs]


# ---- 規則 4：主體自動選取 ----


def test_pick_primary_subject_longest_path_wins():
    a = Actor("a", Vec2(0.0, 0.0), (Vec2(0.0, 0.0), Vec2(1.0, 0.0)))
    b = Actor("b", Vec2(5.0, 0.0), (Vec2(5.0, 0.0), Vec2(5.0, 3.0), Vec2(8.0, 3.0)))
    c = Actor("c", Vec2(2.0, 2.0))
    assert pick_primary_subject([a, b, c]) is b


def test_pick_primary_subject_equal_length_takes_first():
    a = Actor("a", Vec2(0.0, 0.0), (Vec2(0.0, 0.0), Vec2(2.0, 0.0)))
    b = Actor("b", Vec2(9.0, 0.0), (Vec2(9.0, 0.0), Vec2(11.0, 0.0)))
    assert pick_primary_subject([a, b]) is a


def test_pick_primary_subject_none_walking_takes_nearest_to_focus():
    a = Actor("a", Vec2(10.0, 0.0))
    b = Actor("b", Vec2(1.0, 0.0))
    assert pick_primary_subject([a, b], Vec2(0.0, 0.0)) is b


def test_actor_heading_follows_longest_leg():
    actor = Actor("a", Vec2(0.0, 0.0), (Vec2(0.0, 0.0), Vec2(1.0, 0.0), Vec2(1.0, 5.0)))
    heading = actor_heading(actor)
    assert heading is not None
    assert math.isclose(heading.x, 0.0, abs_tol=1e-9)
    assert math.isclose(heading.y, 1.0, abs_tol=1e-9)


def test_path_length():
    assert math.isclose(path_length((Vec2(0.0, 0.0), Vec2(3.0, 4.0))), 5.0)
    assert path_length((Vec2(0.0, 0.0),)) == 0.0


# ---- 規則 1：三機位覆蓋（全景→中景→近景→全景收） ----


def test_coverage_segments_long_pattern_and_wide_close():
    segs = coverage_segments(40.0, 1.0)
    assert [s.camera for s in segs][:4] == [0, 1, 2, 1]
    assert segs[-1].camera == 0
    assert segs[0].start == 0.0
    assert math.isclose(segs[-1].end, 40.0)
    for seg in segs:
        assert seg.end > seg.start
    for prev, nxt in zip(segs, segs[1:]):
        assert prev.end == nxt.start


def test_coverage_segments_short_shares_end_wide():
    segs = coverage_segments(12.0)
    assert [s.camera for s in segs] == [0, 1, 2, 0]
    assert segs[-1].end == 12.0


def test_three_camera_setup_keeps_wide_and_same_side_as_wide():
    subject = Actor("s", Vec2(0.0, 0.0), (Vec2(0.0, 0.0), Vec2(4.0, 0.0)))
    axis_a, axis_b = Vec2(0.0, 0.0), Vec2(1.0, 0.0)
    for wide in (Vec2(0.0, 6.0), Vec2(0.0, -6.0)):
        cameras, _ = three_camera_setup(subject, wide, Vec2(0.0, 0.0), 40.0)
        assert cameras[0].position.x == wide.x
        assert cameras[0].position.y == wide.y
        expect = 1 if wide.y > 0 else -1
        for camera in cameras[1:]:
            assert side_sign(camera.position, axis_a, axis_b) * expect > 0


# ---- 規則 2＋3：對話正反打（两人轴线一侧）与 180° 守門 ----


def test_dialogue_cameras_all_on_view_side_of_axis():
    a = Actor("a", Vec2(0.0, 0.0))
    b = Actor("b", Vec2(4.0, 0.0))
    for view in (Vec2(2.0, 5.0), Vec2(2.0, -5.0)):
        cameras = dialogue_cameras(a, b, view)
        assert len(cameras) == 3
        expect = 1 if view.y > 0 else -1
        for camera in cameras:
            assert side_sign(camera.position, a.position, b.position) * expect > 0
    # 过肩机位：一台看 A 的臉、一台看 B 的臉
    cameras = dialogue_cameras(a, b, Vec2(2.0, 5.0))
    assert cameras[1].target == a.position
    assert cameras[2].target == b.position


def test_motion_crosses_axis_detects_side_flip():
    a, b = Vec2(0.0, 0.0), Vec2(4.0, 0.0)
    assert motion_crosses_axis(Vec2(2.0, 1.0), Vec2(2.0, -1.0), a, b)
    assert not motion_crosses_axis(Vec2(2.0, 1.0), Vec2(3.0, 1.0), a, b)
    assert not motion_crosses_axis(Vec2(2.0, 0.0), Vec2(2.0, -1.0), a, b)


def test_find_axis_crossings_flags_camera_side_flip():
    a, b = Vec2(0.0, 0.0), Vec2(4.0, 0.0)
    up = CameraSetup("up", Vec2(2.0, 3.0), Vec2(2.0, 0.0), 35.0)
    down = CameraSetup("down", Vec2(2.0, -3.0), Vec2(2.0, 0.0), 35.0)
    up2 = CameraSetup("up2", Vec2(3.0, 3.0), Vec2(3.0, 0.0), 35.0)
    segs = [ShotSegment(0, 0.0, 4.0), ShotSegment(1, 4.0, 8.0)]
    assert find_axis_crossings([up, down], segs, a, b) == [2]
    assert find_axis_crossings([up, up2], segs, a, b) == []


# ---- 主入口 ----


def test_plan_storyboard_two_actors_with_lines_uses_dialogue():
    a = Actor("a", Vec2(0.0, 0.0))
    b = Actor("b", Vec2(4.0, 0.0))
    lines = [DialogueLine(speaker=0, text="你好"), DialogueLine(speaker=1, text="你好")]
    plan = plan_storyboard([a, b], lines, view_position=Vec2(2.0, 5.0))
    assert len(plan.cameras) == 3
    assert plan.primary_subject is None
    assert plan.axis_crossings == []
    for camera in plan.cameras:
        assert side_sign(camera.position, a.position, b.position) > 0


def test_plan_storyboard_single_subject_picks_longest_path():
    a = Actor("a", Vec2(0.0, 0.0), (Vec2(0.0, 0.0), Vec2(1.0, 0.0)))
    b = Actor("b", Vec2(6.0, 0.0), (Vec2(6.0, 0.0), Vec2(6.0, 4.0)))
    plan = plan_storyboard([a, b])
    assert plan.primary_subject == "b"
    assert [s.camera for s in plan.segments][:3] == [0, 1, 2]
    assert plan.segments[-1].camera == 0


def test_plan_storyboard_empty_cast_raises():
    with pytest.raises(ShotPlanningError):
        plan_storyboard([])
