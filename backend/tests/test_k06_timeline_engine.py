"""K06-A 時間軸引擎測試（L1–L4，純 CPU、零第三方依賴）。

L1 Timebase：24/25/30 整數幀率精確秒；23.976/29.97（24000/1001、30000/1001）長序列
零累積漂移（Fraction 精確＋逐幀 delta 恒等＋timecode roundtrip）；無效 timebase 拒止。
L2 軌道與鎖定：五軌型；鎖定軌對新增/剪輯/刪除/移動一律 TRACK_LOCKED。
L3 剪輯操作：add/cut/split/trim/ripple/slide 正反案例＋CLIP_OVERLAP/CLIP_EXISTS/
INVALID_DURATION/SPLIT_NOT_INSIDE 等拒止碼。
L4 Undo/Redo＋digest：往返還原、digest 回復一致、拒止不入堆疊、插入順序无关確定性。
"""
from __future__ import annotations

from fractions import Fraction

import pytest

from app.services.timeline_engine import (
    TRACK_TYPES,
    Clip,
    Timebase,
    Timeline,
    TimelineError,
    Track,
)

TB_23976 = Timebase(24000, 1001)
TB_2997 = Timebase(30000, 1001)


def _tl(tb: Timebase = Timebase(24, 1)) -> Timeline:
    tl = Timeline(tb)
    tl.add_track("v1", "video")
    return tl


def _code(fn, *args, **kwargs) -> str:
    with pytest.raises(TimelineError) as exc:
        fn(*args, **kwargs)
    return exc.value.code


# ============================================================ L1 Timebase

def test_integer_rate_seconds_exact():
    assert Timebase(24, 1).frames_to_seconds(48) == Fraction(2)
    assert Timebase(25, 1).frames_to_seconds(50) == Fraction(2)
    assert Timebase(30, 1).frames_to_seconds(60) == Fraction(2)
    assert Timebase(48, 2) == Timebase(24, 1), "Fraction 最簡化等價"


def test_pull_down_rates_exact_reference_points():
    # 23.976：2400 幀 = 100.1 秒（精確）；24000 幀 = 1001 秒
    assert TB_23976.frames_to_seconds(2400) == Fraction(1001, 10)
    assert TB_23976.frames_to_seconds(24000) == Fraction(1001)
    # 29.97：3000 幀 = 100.1 秒；30000 幀 = 1001 秒
    assert TB_2997.frames_to_seconds(3000) == Fraction(1001, 10)
    assert TB_2997.frames_to_seconds(30000) == Fraction(1001)


def test_23976_long_sequence_zero_drift():
    """10000 幀長序列：逐幀秒數恒等于精确有理数；逐幀 delta 恒等于 1001/24000。"""
    exact_delta = Fraction(1001, 24000)
    prev = TB_23976.frames_to_seconds(0)
    for i in range(1, 10001):
        cur = TB_23976.frames_to_seconds(i)
        assert cur == Fraction(i * 1001, 24000), f"frame {i} 秒數不精確"
        assert cur - prev == exact_delta, f"frame {i} delta 漂移"
        prev = cur
    total = TB_23976.frames_to_seconds(10000)
    assert total == Fraction(10000 * 1001, 24000)
    assert abs(TB_23976.frames_to_seconds_float(10000) - float(total)) < 1e-9


def test_2997_clip_sequence_total_exact():
    """连续 clip 序列（0-100、100-250、250-400…）总秒数恒等于精确值（无浮点累加漂移）。"""
    tl = Timeline(TB_2997)
    tl.add_track("v1", "video")
    total_frames = 0
    for idx in range(50):
        start, dur = total_frames, 100 + idx
        tl.add_clip("v1", f"c{idx}", start, dur)
        total_frames += dur
    assert tl.frames_to_seconds(total_frames) == Fraction(total_frames * 1001, 30000)
    assert tl.get_clip("c49").end_frame == total_frames


def test_timecode_roundtrip_and_nominal_rates():
    assert TB_23976.nominal_tc_fps == 24 and TB_2997.nominal_tc_fps == 30
    assert Timebase(25, 1).nominal_tc_fps == 25
    tb = Timebase(24, 1)
    assert tb.timecode(3600) == "00:02:30:00"
    assert TB_23976.timecode(24) == "00:00:01:00", "23.976 NDF：FF 欄以名義 24 幀/秒循环"
    for f in (0, 1, 23, 24, 1439, 1440, 86400, 999999):
        assert TB_23976.frames_from_timecode(TB_23976.timecode(f)) == f
        assert TB_2997.frames_from_timecode(TB_2997.timecode(f)) == f
        assert tb.frames_from_timecode(tb.timecode(f)) == f


def test_invalid_timebase_and_frames():
    assert _code(Timebase, 0) == "INVALID_TIMEBASE"
    assert _code(Timebase, -1) == "INVALID_TIMEBASE"
    assert _code(Timebase, 24, 0) == "INVALID_TIMEBASE"
    assert _code(Timebase(24, 1).frames_to_seconds, -5) == "INVALID_FRAME"
    assert _code(Timebase(24, 1).frames_from_timecode, "bad") == "INVALID_TIMECODE"
    assert _code(Timebase(24, 1).frames_from_timecode, "00:00:60:00") == "INVALID_TIMECODE"


def test_seconds_to_frames_float_warns_fraction_silent():
    """K06-FIX-BRIDGE 條件 3：float 輸入觸發 UserWarning（±1 frame 捨入風險）；
    Fraction 不觸發；回傳值行為不變。"""
    import warnings as _warnings
    tb = Timebase(24000, 1001)
    with pytest.warns(UserWarning):
        tb.seconds_to_frames(1.0)
    with _warnings.catch_warnings(record=True) as rec:
        _warnings.simplefilter("always")
        result = tb.seconds_to_frames(Fraction(1001, 24000))
    assert result == 1, "Fraction 精確路徑回傳值不變"
    assert not any(issubclass(w.category, UserWarning) for w in rec), "Fraction 不得觸發警告"


def test_seconds_to_frames_modes_exact():
    tb = Timebase(24, 1)
    assert tb.seconds_to_frames(Fraction(2)) == 48
    assert tb.seconds_to_frames(Fraction(1, 24)) == 1  # 1/24s @24fps = 1 幀精確
    tb23 = TB_23976
    assert tb23.seconds_to_frames(Fraction(1001, 10)) == 2400  # 100.1s @23.976 = 2400 幀精確
    assert tb.seconds_to_frames(Fraction(1, 48), mode="floor") == 0   # 0.5 幀 → 0
    assert tb.seconds_to_frames(Fraction(1, 48), mode="ceil") == 1    # 0.5 幀 → 1
    assert tb.seconds_to_frames(Fraction(1, 48), mode="round") == 1   # half-up
    assert tb.seconds_to_frames(Fraction(1, 24), mode="ceil") == 1    # 恰 1 幀
    assert _code(tb.seconds_to_frames, -1) == "INVALID_SECONDS"


# ============================================================ L2 軌道與鎖定

def test_five_track_types_and_invalid():
    tl = Timeline(Timebase(24, 1))
    for idx, kind in enumerate(TRACK_TYPES):
        tl.add_track(f"t{idx}", kind)
    assert [t.track_type for t in tl.tracks()] == list(TRACK_TYPES)
    assert _code(tl.add_track, "x", "audio") == "TRACK_INVALID_TYPE"
    assert _code(tl.add_track, "t0", "video") == "TRACK_EXISTS"
    assert _code(tl.add_track, "bad id!", "video") == "INVALID_TRACK_ID"


def test_locked_track_rejects_add():
    tl = _tl()
    tl.add_track("d1", "dialogue", locked=True)
    assert _code(tl.add_clip, "d1", "c1", 0, 10) == "TRACK_LOCKED"
    assert tl.clips() == [], "鎖定軌拒止後不得有任何 clip"


def test_locked_track_rejects_edit_delete_move():
    tl = _tl()
    tl.add_clip("v1", "c1", 0, 10)
    tl.add_clip("v1", "c2", 10, 10)
    tl.lock_track("v1")
    assert _code(tl.cut_clip, "c1") == "TRACK_LOCKED"
    assert _code(tl.split_clip, "c1", 5) == "TRACK_LOCKED"
    assert _code(tl.trim_clip, "c1", source_out_frame=5) == "TRACK_LOCKED"
    assert _code(tl.ripple_delete, "c1") == "TRACK_LOCKED"
    assert _code(tl.slide_clip, "c1", 50) == "TRACK_LOCKED"
    assert tl.get_clip("c1").start_frame == 0, "拒止後狀態不变"


def test_ripple_only_affects_same_track():
    tl = _tl()
    tl.add_track("d1", "dialogue")
    tl.add_clip("v1", "a", 0, 10)
    tl.add_clip("v1", "b", 10, 10)
    tl.add_clip("d1", "dialog", 10, 10)
    tl.ripple_delete("a")
    assert tl.get_clip("b").start_frame == 0
    assert tl.get_clip("dialog").start_frame == 10, "其他軌道不受 ripple 影響"


# ============================================================ L3 剪輯操作

def test_add_clip_validation_and_overlap():
    tl = _tl()
    tl.add_clip("v1", "c1", 0, 10)
    assert _code(tl.add_clip, "v1", "c2", 5, 10) == "CLIP_OVERLAP"
    assert _code(tl.add_clip, "v1", "c1", 20, 10) == "CLIP_EXISTS"
    assert _code(tl.add_clip, "v1", "c3", -1, 10) == "INVALID_FRAME"
    assert _code(tl.add_clip, "v1", "c4", 10, 0) == "INVALID_DURATION"
    assert _code(tl.add_clip, "nope", "c5", 0, 10) == "TRACK_NOT_FOUND"
    assert _code(tl.add_clip, "v1", "c6", 0, 10, source_in_frame=0, source_out_frame=5) == "INVALID_SOURCE_RANGE"
    clip = tl.add_clip("v1", "c2", 10, 10, source_in_frame=100, source_out_frame=110)
    assert clip.end_frame == 20 and clip.source_out_frame == 110


def test_cut_clip_leaves_gap():
    tl = _tl()
    tl.add_clip("v1", "c1", 0, 10)
    tl.add_clip("v1", "c2", 10, 10)
    removed = tl.cut_clip("c1")
    assert removed.clip_id == "c1"
    assert tl.get_clip("c2").start_frame == 10, "cut 原位刪除留空、不移動後續"
    assert _code(tl.cut_clip, "ghost") == "CLIP_NOT_FOUND"


def test_split_clip_two_halves():
    tl = _tl()
    tl.add_clip("v1", "c1", 0, 20, source_in_frame=0, source_out_frame=20)
    left, right = tl.split_clip("c1", 8)
    assert (left.start_frame, left.duration_frames) == (0, 8)
    assert (right.start_frame, right.duration_frames) == (8, 12)
    assert right.clip_id == "c1_split"
    assert left.source_out_frame == 8 and right.source_in_frame == 8, "素材範圍同步拆分"
    assert left.duration_frames + right.duration_frames == 20
    assert _code(tl.split_clip, "c1", 0) == "SPLIT_NOT_INSIDE"
    assert _code(tl.split_clip, "c1", 20) == "SPLIT_NOT_INSIDE"
    assert _code(tl.split_clip, "c1", 25) == "SPLIT_NOT_INSIDE"


def test_trim_clip_head_and_tail():
    tl = _tl()
    tl.add_clip("v1", "c1", 0, 20, source_in_frame=0, source_out_frame=20)
    tl.add_clip("v1", "c2", 20, 10)
    # 尾剪：out 20→15 → duration 15、start 不变
    trimmed = tl.trim_clip("c1", source_out_frame=15)
    assert (trimmed.start_frame, trimmed.duration_frames) == (0, 15)
    # 頭剪：in 0→4 → start +4、duration -4
    trimmed = tl.trim_clip("c1", source_in_frame=4)
    assert (trimmed.start_frame, trimmed.duration_frames) == (4, 11)
    assert trimmed.source_out_frame == 15
    # 頭剪反向（in 4→2）→ start -2
    trimmed = tl.trim_clip("c1", source_in_frame=2)
    assert (trimmed.start_frame, trimmed.duration_frames) == (2, 13)
    # 尾剪扩展撞 c2 → CLIP_OVERLAP
    assert _code(tl.trim_clip, "c1", source_out_frame=40) == "CLIP_OVERLAP"
    assert _code(tl.trim_clip, "c1") == "INVALID_TRIM"
    assert _code(tl.trim_clip, "c1", source_in_frame=100) == "INVALID_SOURCE_RANGE"


def test_ripple_delete_shifts_followers():
    tl = _tl()
    tl.add_clip("v1", "a", 0, 10)
    tl.add_clip("v1", "b", 10, 10)
    tl.add_clip("v1", "c", 30, 10)
    tl.ripple_delete("b")
    assert tl.get_clip("a").start_frame == 0
    assert tl.get_clip("c").start_frame == 20, "后续 clip 左移被删时长（10）"
    # 最后一个：无后续可移，删除后 a 仍在
    tl.ripple_delete("c")
    assert [c.clip_id for c in tl.clips()] == ["a"]


def test_slide_clip_overlap_and_bounds():
    tl = _tl()
    tl.add_clip("v1", "a", 0, 10)
    tl.add_clip("v1", "b", 20, 10)
    moved = tl.slide_clip("a", 50)
    assert moved.start_frame == 50
    assert _code(tl.slide_clip, "a", 15) == "CLIP_OVERLAP", "移入 b 区间"
    assert _code(tl.slide_clip, "a", -1) == "INVALID_FRAME"
    assert tl.get_clip("a").start_frame == 50, "拒止後不变"


# ============================================================ L4 Undo/Redo + digest

def test_undo_redo_roundtrip_and_digest_restoration():
    tl = _tl()
    tl.add_track("d1", "dialogue")  # K06-D 修後：add_track/lock_track 已入 undo 面（K06-A QA O1）
    d0 = tl.compute_timeline_digest()
    tl.add_clip("v1", "c1", 0, 10)
    d1 = tl.compute_timeline_digest()
    left, right = tl.split_clip("c1", 4)
    d2 = tl.compute_timeline_digest()
    tl.trim_clip("c1", source_out_frame=3)
    d3 = tl.compute_timeline_digest()
    assert len({d0, d1, d2, d3}) == 4, "每次有效操作 digest 必变"
    tl.undo()
    assert tl.compute_timeline_digest() == d2
    tl.undo()
    assert tl.compute_timeline_digest() == d1
    tl.undo()
    assert tl.compute_timeline_digest() == d0
    assert tl.clips("v1") == [] and tl.tracks() == [Track(track_id="d1", track_type="dialogue", locked=False),
                                                     Track(track_id="v1", track_type="video", locked=False)], \
        "tracks() 按 track_id 排序（d1 < v1）"
    tl.redo()
    assert tl.compute_timeline_digest() == d1
    tl.redo()
    assert tl.compute_timeline_digest() == d2
    tl.redo()
    assert tl.compute_timeline_digest() == d3


def test_rejected_operations_do_not_touch_stacks():
    # K06-D 語意更新（K06-A QA O1 修復连带；如實揭露）：add_track/lock_track 現已入 undo 面，
    # _tl() 的 add_track("v1") 使初始 depth=1；原斷言（track 操作不入堆疊）对应旧語意。
    # 測試意旨不变：拒止操作绝不得入堆疊＋堆疊可耗盡。
    tl = _tl()
    assert tl.undo_depth == 1, "K06-D：_tl() 的 add_track 已入 undo 面"
    tl.add_clip("v1", "c1", 0, 10)
    assert tl.undo_depth == 2
    assert _code(tl.add_clip, "v1", "c2", 5, 10) == "CLIP_OVERLAP"
    assert tl.undo_depth == 2, "拒止操作不得入 undo 堆叠"
    tl.add_track("d1", "dialogue", locked=True)
    assert tl.undo_depth == 3, "K06-D：add_track 入 undo 面"
    assert _code(tl.add_clip, "d1", "c3", 0, 10) == "TRACK_LOCKED"
    assert tl.undo_depth == 3, "拒止操作不得入 undo 堆叠"
    tl.undo()  # undo add_track d1
    tl.undo()  # undo add_clip c1
    tl.undo()  # undo add_track v1
    with pytest.raises(TimelineError) as exc:
        tl.undo()
    assert exc.value.code == "UNDO_STACK_EMPTY"


def test_track_ops_are_on_undo_surface():
    """K06-D（K06-A QA O1）：add_track/lock_track 納入 undo 面——
    undo 不得吞掉未相干的軌道/clip，鎖定可 undo 解除。
    （工單字面 add_track("d","audio")：TRACK_TYPES 無 "audio"→用 "dialogue"，如實揭露。）"""
    tl = Timeline(Timebase(24, 1))
    tl.add_track("v", "video")
    tl.add_clip("v", "c1", 0, 10)
    tl.add_track("d", "dialogue")
    assert {t.track_id for t in tl.tracks()} == {"v", "d"}
    tl.undo()
    assert "d" not in {t.track_id for t in tl.tracks()}, "add_track 可 undo（不被其他操作吞掉）"
    assert [c.clip_id for c in tl.clips()] == ["c1"], "既有 clip 不受影響"
    tl.redo()
    assert "d" in {t.track_id for t in tl.tracks()}, "redo 回復軌道"
    tl.lock_track("v")
    assert tl.get_track("v").locked is True
    tl.undo()
    assert tl.get_track("v").locked is False, "lock_track 可 undo 解除鎖定"


def test_ripple_undo_restores_positions_exactly():
    tl = _tl()
    tl.add_clip("v1", "a", 0, 10)
    tl.add_clip("v1", "b", 10, 10)
    tl.add_clip("v1", "c", 20, 10)
    before = [(c.clip_id, c.start_frame) for c in tl.clips()]
    digest_before = tl.compute_timeline_digest()
    tl.ripple_delete("a")
    tl.undo()
    after = [(c.clip_id, c.start_frame) for c in tl.clips()]
    assert after == before, "ripple undo 后位置逐幀还原"
    assert tl.compute_timeline_digest() == digest_before


def test_digest_deterministic_regardless_of_insertion_order():
    def build(order):
        tl = Timeline(Timebase(30000, 1001))
        tl.add_track("v1", "video")
        for cid, start in order:
            tl.add_clip("v1", cid, start, 10)
        return tl.compute_timeline_digest()

    assert build([("a", 0), ("b", 10), ("c", 20)]) == build([("c", 20), ("a", 0), ("b", 10)])
    assert len(build([("a", 0)])) == 64


def test_undo_restores_after_failed_then_successful_ops():
    tl = _tl()
    tl.add_clip("v1", "c1", 0, 10)
    tl.add_clip("v1", "c2", 10, 10)
    d1 = tl.compute_timeline_digest()
    assert _code(tl.slide_clip, "c1", 15) == "CLIP_OVERLAP"  # [15,25) 与 c2 [10,20) 重叠
    assert _code(tl.cut_clip, "ghost") == "CLIP_NOT_FOUND"
    assert tl.compute_timeline_digest() == d1, "拒止操作不改状态/digest"
    tl.slide_clip("c1", 30)
    d2 = tl.compute_timeline_digest()
    tl.undo()
    assert tl.compute_timeline_digest() == d1
