# -*- coding: utf-8 -*-
"""FP180-A6｜timeline 合約測試（純 CPU、假素材 dict；不生成真實媒體、禁 GPU）。

覆蓋：>180s 建构/序列化、A/V 对齐容差、字幕安全区、转场不吞镜、
MV 节拍/乐句对齐、缺镜/缺音轨 fail-closed＋时间码、畸形输入。
只追加，不弱化既有测试。
"""
from __future__ import annotations

import pytest

from app.services.timeline_contract import (
    TimelineContractError,
    align_cuts_to_beats,
    align_cuts_to_phrases,
    build_and_validate_timeline,
    deserialize_timeline,
    serialize_timeline,
    timecode_ms,
    validate_av_alignment,
    validate_subtitles,
    validate_transitions,
)


def _vc(start_ms, dur_ms, *, shot=None, media=None, track=1,
        transition="cut", trans_ms=0):
    shot = shot or f"shot_{start_ms}_{dur_ms}"
    return {"track_kind": "video", "track_index": track, "shot_ref": shot,
            "media_ref": media if media is not None else f"/fake/{shot}.mp4",
            "source_in_ms": 0, "source_out_ms": dur_ms,
            "timeline_start_ms": start_ms, "transition": transition,
            "transition_duration_ms": trans_ms, "enabled": True, "label": ""}


def _ac(start_ms, dur_ms, shot, media="/fake/audio.wav"):
    return {"track_kind": "audio", "track_index": 2, "shot_ref": shot,
            "media_ref": media, "source_in_ms": 0, "source_out_ms": dur_ms,
            "timeline_start_ms": start_ms, "enabled": True, "label": ""}


def _sc(start_ms, dur_ms, label="字幕"):
    return {"track_kind": "subtitle", "track_index": 3, "shot_ref": "",
            "media_ref": "", "source_in_ms": 0, "source_out_ms": dur_ms,
            "timeline_start_ms": start_ms, "enabled": True, "label": label}


def _long_timeline(n=4, per=45250):
    # 总长 181000ms > 180s；逐镜 contiguous
    return [_vc(i * per, per, shot=f"s{i}") for i in range(n)]


# ---------- G1：>180s 建构与序列化 ----------

def test_build_over_180s_ok():
    tl = build_and_validate_timeline(_long_timeline())
    assert tl["total_ms"] == 181000
    assert tl["total_sec"] >= 180.0
    assert len(tl["clips"]) == 4


def test_serialize_roundtrip_and_hash_stable():
    tl = build_and_validate_timeline(_long_timeline())
    blob = serialize_timeline(tl)
    assert len(blob["sha256"]) == 64
    data = deserialize_timeline(blob)
    assert data["total_ms"] == 181000
    assert len(data["clips"]) == 4
    # 再序列化指纹稳定
    assert serialize_timeline(data)["sha256"] == blob["sha256"]


def test_deserialize_sha256_mismatch_rejected():
    blob = serialize_timeline(build_and_validate_timeline(_long_timeline()))
    blob["sha256"] = "0" * 64
    with pytest.raises(TimelineContractError) as ctx:
        deserialize_timeline(blob)
    assert ctx.value.code == "SHA256_MISMATCH"


def test_total_below_min_fail_closed_with_gap():
    clips = [_vc(i * 44750, 44750, shot=f"s{i}") for i in range(4)]  # 179000ms
    with pytest.raises(TimelineContractError) as ctx:
        build_and_validate_timeline(clips)
    assert ctx.value.code == "TOTAL_BELOW_MIN"
    assert "1000" in ctx.value.detail  # 缺口毫秒数


# ---------- G2：A/V 对齐＋明确容差 ----------

def test_av_alignment_within_tolerance_ok():
    tl = build_and_validate_timeline([
        _vc(0, 5000, shot="a"),
        _ac(0, 4970, "a"),  # diff 30 ≤ 40
    ], min_total_sec=0)
    res = validate_av_alignment(tl)
    assert res["aligned"][0]["diff_ms"] == 30


def test_av_misaligned_rejected_with_timecode():
    tl = build_and_validate_timeline([
        _vc(0, 5000, shot="a"),
        _ac(0, 5045, "a"),  # diff 45 > 40
    ], min_total_sec=0)
    with pytest.raises(TimelineContractError) as ctx:
        validate_av_alignment(tl)
    assert ctx.value.code == "AV_MISALIGNED"
    assert "00:00:05" in ctx.value.detail or "45" in ctx.value.detail


def test_av_missing_audio_for_shot_fail_closed():
    tl = build_and_validate_timeline([_vc(0, 5000, shot="a")], min_total_sec=0)
    with pytest.raises(TimelineContractError) as ctx:
        validate_av_alignment(tl)
    assert ctx.value.code == "AV_MISSING_AUDIO"


def test_av_orphan_audio_fail_closed():
    # video a 有配對 audio（對齊通過）；ghost audio 無對應 video → 孤兒拒止
    tl = build_and_validate_timeline([
        _vc(0, 5000, shot="a"),
        _ac(0, 5000, "a"),
        _ac(0, 5000, "ghost"),
    ], min_total_sec=0)
    with pytest.raises(TimelineContractError) as ctx:
        validate_av_alignment(tl)
    assert ctx.value.code == "AV_ORPHAN_AUDIO"


# ---------- G6：缺镜/缺音轨 fail-closed＋时间码 ----------

def test_missing_media_fail_closed_with_timecode():
    with pytest.raises(TimelineContractError) as ctx:
        build_and_validate_timeline([_vc(30000, 5000, media="")])
    assert ctx.value.code == "MISSING_MEDIA"
    assert "00:00:30" in ctx.value.detail  # 时间码回报


def test_missing_audio_fail_closed_with_timecode():
    with pytest.raises(TimelineContractError) as ctx:
        build_and_validate_timeline([_ac(12000, 5000, "s", media="")])
    assert ctx.value.code == "MISSING_AUDIO"
    assert "00:00:12" in ctx.value.detail


# ---------- G3：字幕安全区 ----------

def test_subtitle_within_shot_ok():
    tl = build_and_validate_timeline(_long_timeline() + [_sc(1000, 2000)])
    res = validate_subtitles(tl)
    assert res["count"] == 1


def test_orphan_subtitle_rejected_with_timecode():
    tl = build_and_validate_timeline(_long_timeline() + [_sc(200000, 1000)])
    with pytest.raises(TimelineContractError) as ctx:
        validate_subtitles(tl)
    assert ctx.value.code == "SUBTITLE_ORPHAN"
    assert "00:03:20" in ctx.value.detail


def test_subtitle_text_required():
    with pytest.raises(TimelineContractError) as ctx:
        build_and_validate_timeline([_sc(0, 1000, label="  ")])
    assert ctx.value.code == "MISSING_SUBTITLE_TEXT"


# ---------- G4：转场不吞镜 ----------

def test_transition_overlap_within_duration_ok():
    tl = build_and_validate_timeline([
        _vc(0, 5000, shot="a", transition="fade", trans_ms=500),
        _vc(4500, 5000, shot="b", transition="fade", trans_ms=500),  # overlap 500
    ], min_total_sec=0)
    res = validate_transitions(tl)
    assert res["edges"][0]["overlap_ms"] == 500


def test_transition_overlap_exceeds_rejected():
    tl = build_and_validate_timeline([
        _vc(0, 5000, shot="a", transition="fade", trans_ms=500),
        _vc(4400, 5000, shot="b", transition="fade", trans_ms=500),  # overlap 600 > 500
    ], min_total_sec=0)
    with pytest.raises(TimelineContractError) as ctx:
        validate_transitions(tl)
    assert ctx.value.code == "TRANSITION_OVERLAP_EXCEEDS"


def test_transition_swallows_shot_rejected():
    tl = build_and_validate_timeline([
        _vc(0, 60, shot="a", transition="fade", trans_ms=55),
        _vc(10, 60, shot="b", transition="fade", trans_ms=55),  # overlap 50；visible a=35<40
    ], min_total_sec=0)
    with pytest.raises(TimelineContractError) as ctx:
        validate_transitions(tl)
    assert ctx.value.code == "TRANSITION_SWALLOWS_SHOT"


def test_cut_overlap_rejected():
    tl = build_and_validate_timeline([
        _vc(0, 100, shot="a"),
        _vc(50, 100, shot="b"),  # overlap 50，双方 cut
    ], min_total_sec=0)
    with pytest.raises(TimelineContractError) as ctx:
        validate_transitions(tl)
    assert ctx.value.code == "CLIP_OVERLAP"


# ---------- G5：MV 节拍/乐句对齐 ----------

def test_beat_alignment_ok_with_mapping():
    res = align_cuts_to_beats([2000, 4000], [1990, 3000, 4010], tolerance_ms=50)
    assert res["mapping"][0]["beat_index"] == 0
    assert res["mapping"][0]["delta_ms"] == 10
    assert res["mapping"][1]["beat_index"] == 2


def test_beat_out_of_tolerance_rejected_with_nearest():
    with pytest.raises(TimelineContractError) as ctx:
        align_cuts_to_beats([3000], [1000, 2000], tolerance_ms=100)
    assert ctx.value.code == "BEAT_OUT_OF_TOLERANCE"
    assert "2000" in ctx.value.detail  # 最近节拍回报


def test_beats_unsorted_rejected():
    with pytest.raises(TimelineContractError) as ctx:
        align_cuts_to_beats([100], [500, 200], tolerance_ms=50)
    assert ctx.value.code == "BEATS_UNSORTED"


def test_phrase_alignment_ok_and_rejected():
    ok = align_cuts_to_phrases([8000, 16000], [7990, 16020], tolerance_ms=40)
    assert ok["mapping"][0]["phrase_index"] == 0
    with pytest.raises(TimelineContractError) as ctx:
        align_cuts_to_phrases([8000], [16000], tolerance_ms=40)
    assert ctx.value.code == "PHRASE_OUT_OF_TOLERANCE"


# ---------- 畸形输入 fail-closed ----------

def test_bool_int_rejected():
    bad = _vc(0, 5000)
    bad["timeline_start_ms"] = True
    with pytest.raises(TimelineContractError) as ctx:
        build_and_validate_timeline([bad])
    assert ctx.value.code == "INVALID_INT"


def test_source_range_rejected():
    with pytest.raises(TimelineContractError) as ctx:
        build_and_validate_timeline([_vc(0, 0)])
    assert ctx.value.code == "INVALID_SOURCE_RANGE"


def test_invalid_transition_rejected():
    with pytest.raises(TimelineContractError) as ctx:
        build_and_validate_timeline([_vc(0, 5000, transition="zoom")])
    assert ctx.value.code == "INVALID_TRANSITION"


def test_timecode_format():
    assert timecode_ms(3661500) == "01:01:01.500"
    assert timecode_ms(-5) == "00:00:00.000"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])