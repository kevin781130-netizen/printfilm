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
    TRACK_KINDS,
    timecode_ms,
    validate_av_alignment,
    validate_clip,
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


# ==================== FP180-A6-FIX1 追加测试（F1–F4；既有 25 支零弱化） ====================

from app.models_timeline_v3 import TRACK_KINDS as MODEL_TRACK_KINDS
from app.models_timeline_v3 import TimelineClip


def _real_clip_dict(clip: TimelineClip) -> dict:
    """真实 ORM TimelineClip → 合约 dict（F1：非手写 dict 相容性测试用）。"""
    return {"track_kind": clip.track_kind, "track_index": clip.track_index,
            "shot_ref": clip.shot_ref, "clip_ref": clip.clip_ref,
            "source_version": clip.source_version, "media_ref": clip.media_ref,
            "source_in_ms": clip.source_in_ms, "source_out_ms": clip.source_out_ms,
            "timeline_start_ms": clip.timeline_start_ms,
            "transition": clip.transition,
            "transition_duration_ms": clip.transition_duration_ms,
            "label": clip.label, "enabled": clip.enabled,
            "properties": clip.properties}


def _real_clip(**kw):
    defaults = dict(track_kind="video", track_index=1, media_ref="/fake/v.mp4",
                    shot_ref="s0", clip_ref="", source_version="",
                    source_in_ms=0, source_out_ms=5000, timeline_start_ms=0,
                    transition="cut", transition_duration_ms=0, label="",
                    enabled=True, properties={})
    defaults.update(kw)
    return TimelineClip(**defaults)


def _mc(start_ms, dur_ms, shot="bgm", media="/fake/bgm.wav"):
    return {"track_kind": "music", "track_index": 2, "shot_ref": shot,
            "media_ref": media, "source_in_ms": 0, "source_out_ms": dur_ms,
            "timeline_start_ms": start_ms, "enabled": True, "label": "bgm"}


# ---------- F1：真实 track_kind（含 music）与真实 TimelineClip 相容 ----------

def test_f1_track_kinds_from_model_include_music():
    # 合约 TRACK_KINDS 以模型实际定义为准（不自创）
    assert tuple(MODEL_TRACK_KINDS) == ("video", "audio", "music", "subtitle")
    assert "music" in TRACK_KINDS


def test_f1_real_music_clip_accepted():
    clip = _real_clip(track_kind="music", track_index=2, media_ref="/bgm.wav",
                      shot_ref="bgm", label="bgm", properties={"text": "bgm"})
    d = _real_clip_dict(clip)
    validated = validate_clip(d, 0)
    assert validated["track_kind"] == "music"
    tl = build_and_validate_timeline([d], min_total_sec=0)
    assert tl["clips"][0]["track_kind"] == "music"


def test_f1_real_subtitle_clip_properties_text():
    clip = _real_clip(track_kind="subtitle", track_index=3, label="scene_001_subtitle",
                      properties={"text": "真实旁白文字"}, media_ref="")
    d = _real_clip_dict(clip)
    validated = validate_clip(d, 0)
    assert validated["text"] == "真实旁白文字"  # F2：文字来自 properties.text


def test_f1_real_video_clip_full_fields_ok():
    clip = _real_clip(shot_ref="s1", media_ref="/fake/s1.mp4",
                      properties={"note": "x", "nested": {"a": [1, 2]}})
    d = _real_clip_dict(clip)
    validated = validate_clip(d, 0)
    assert validated["shot_ref"] == "s1"
    assert validated["properties"]["note"] == "x"


# ---------- F2：字幕文字 properties.text 优先、label 回退 ----------

def test_f2_subtitle_text_fallback_to_label():
    with pytest.raises(TimelineContractError) as ctx:
        build_and_validate_timeline(
            [_sc(0, 1000, label="")], min_total_sec=0)  # 无 properties、label 空 → 拒
    assert ctx.value.code == "MISSING_SUBTITLE_TEXT"
    # label 非空、无 properties.text → 回退 label
    tl = build_and_validate_timeline([_sc(0, 1000, label="id_x")],
                                     min_total_sec=0)
    assert tl["clips"][0]["text"] == "id_x"


def test_f2_properties_text_preferred_over_label():
    sub = _sc(0, 1000, label="identifier")
    sub["properties"] = {"text": "真实文字"}
    tl = build_and_validate_timeline([sub], min_total_sec=0)
    assert tl["clips"][0]["text"] == "真实文字"


def test_f2_subtitle_whitespace_text_rejected():
    sub = _sc(0, 1000, label="   ")
    sub["properties"] = {"text": "  "}
    with pytest.raises(TimelineContractError) as ctx:
        build_and_validate_timeline([sub], min_total_sec=0)
    assert ctx.value.code == "MISSING_SUBTITLE_TEXT"


# ---------- F3：上限与键白名单 ----------

def test_f3_unknown_key_rejected():
    bad = _vc(0, 5000)
    bad["sourceOutMs"] = 123  # 拼字错（camelCase）必拒，不静默忽略
    with pytest.raises(TimelineContractError) as ctx:
        build_and_validate_timeline([bad], min_total_sec=0)
    assert ctx.value.code == "SCHEMA_EXTRA_KEYS"
    assert "sourceOutMs" in ctx.value.detail


def test_f3_max_clips_exceeded():
    clips = [_vc(i * 1000, 1000, shot=f"s{i}") for i in range(10001)]
    with pytest.raises(TimelineContractError) as ctx:
        build_and_validate_timeline(clips, min_total_sec=0)
    assert ctx.value.code == "CLIPS_TOO_MANY"


def test_f3_several_thousand_clips_ok():
    # 数千 clip 正常案例不误杀
    clips = [_vc(i * 1000, 1000, shot=f"s{i}", media=f"/fake/s{i}.mp4")
             for i in range(5000)]
    tl = build_and_validate_timeline(clips, min_total_sec=0)
    assert len(tl["clips"]) == 5000


def test_f3_duration_600s_ok_and_cap_rejected():
    tl = build_and_validate_timeline([_vc(0, 600000)], min_total_sec=0)
    assert tl["total_ms"] == 600000
    with pytest.raises(TimelineContractError) as ctx:
        build_and_validate_timeline([_vc(0, 86400001)], min_total_sec=0)
    assert ctx.value.code == "CLIP_DURATION_EXCEEDS"


def _nested(depth):
    node = {"leaf": 1}
    for _ in range(depth):
        node = {"child": node}
    return node


def test_f3_deep_properties_rejected_and_shallow_ok():
    deep = _vc(0, 5000)
    deep["properties"] = _nested(40)
    with pytest.raises(TimelineContractError) as ctx:
        build_and_validate_timeline([deep], min_total_sec=0)
    assert ctx.value.code == "NESTING_TOO_DEEP"
    shallow = _vc(0, 5000)
    shallow["properties"] = _nested(10)
    tl = build_and_validate_timeline([shallow], min_total_sec=0)
    node = tl["clips"][0]["properties"]
    for _ in range(10):  # _nested(10) 包裹 10 层 child
        node = node["child"]
    assert node["leaf"] == 1


def test_f3_properties_non_serializable_rejected():
    bad = _vc(0, 5000)
    bad["properties"] = {"s": {1, 2}}  # set 不可 JSON 序列化
    with pytest.raises(TimelineContractError) as ctx:
        build_and_validate_timeline([bad], min_total_sec=0)
    assert ctx.value.code == "INVALID_PROPERTIES"


def test_f3_properties_non_dict_rejected():
    bad = _vc(0, 5000)
    bad["properties"] = "text"
    with pytest.raises(TimelineContractError) as ctx:
        build_and_validate_timeline([bad], min_total_sec=0)
    assert ctx.value.code == "INVALID_PROPERTIES"


# ---------- F4：边界（39/40/41、180000/180001/179999/600000、NaN/inf、起点偏移、安全区边缘） ----------

def _av_diff_timeline(a_dur):
    return build_and_validate_timeline(
        [_vc(0, 5000, shot="a"), _ac(0, a_dur, "a")], min_total_sec=0)


def test_f4_av_diff_39_40_ok_41_rejected():
    assert validate_av_alignment(_av_diff_timeline(4961))["aligned"][0]["diff_ms"] == 39
    assert validate_av_alignment(_av_diff_timeline(4960))["aligned"][0]["diff_ms"] == 40
    with pytest.raises(TimelineContractError) as ctx:
        validate_av_alignment(_av_diff_timeline(4959))
    assert ctx.value.code == "AV_MISALIGNED"


def test_f4_g1_boundaries():
    for dur, ok in ((180000, True), (180001, True), (600000, True), (179999, False)):
        if ok:
            tl = build_and_validate_timeline([_vc(0, dur)])
            assert tl["total_ms"] == dur
        else:
            with pytest.raises(TimelineContractError) as ctx:
                build_and_validate_timeline([_vc(0, dur)])
            assert ctx.value.code == "TOTAL_BELOW_MIN"


def test_f4_nan_inf_duration_rejected():
    for bad in (float("nan"), float("inf"), float("-inf")):
        clip = _vc(0, 5000)
        clip["source_out_ms"] = bad
        with pytest.raises(TimelineContractError) as ctx:
            build_and_validate_timeline([clip], min_total_sec=0)
        assert ctx.value.code == "INVALID_INT"


def test_f4_av_start_offset_compared():
    # 起点差 30ms ≤ 容差 → 过（含 start_diff_ms 回报）
    tl = build_and_validate_timeline(
        [_vc(0, 5000, shot="a"), _ac(30, 5000, "a")], min_total_sec=0)
    assert validate_av_alignment(tl)["aligned"][0]["start_diff_ms"] == 30
    # 起点差 50ms > 容差 → AV_START_MISALIGNED（时长相同也拒）
    tl2 = build_and_validate_timeline(
        [_vc(0, 5000, shot="a"), _ac(50, 5000, "a")], min_total_sec=0)
    with pytest.raises(TimelineContractError) as ctx:
        validate_av_alignment(tl2)
    assert ctx.value.code == "AV_START_MISALIGNED"


def test_f4_music_excluded_from_av_alignment():
    # music BGM 横跨全片，不参与逐镜对齐（F1）；video+audio 对齐仍过
    tl = build_and_validate_timeline(
        [_vc(0, 5000, shot="a"), _ac(0, 5000, "a"), _mc(0, 180000)],
        min_total_sec=0)
    res = validate_av_alignment(tl)
    assert len(res["aligned"]) == 1
    # music 缺 media 仍 G6 拒
    with pytest.raises(TimelineContractError) as ctx:
        build_and_validate_timeline([_mc(0, 5000, media="")], min_total_sec=0)
    assert ctx.value.code == "MISSING_AUDIO"


def test_f4_subtitle_boundary_inclusive():
    video_end = 5000
    # 边界含入：[0, 5000] 恰等 video 跨度 → 过
    tl = build_and_validate_timeline(
        [_vc(0, video_end, shot="a"), _sc(0, video_end, label="全跨度")],
        min_total_sec=0)
    assert validate_subtitles(tl)["count"] == 1
    # 超 1ms → 孤儿拒
    tl2 = build_and_validate_timeline(
        [_vc(0, video_end, shot="a"), _sc(0, video_end + 1, label="超界")],
        min_total_sec=0)
    with pytest.raises(TimelineContractError) as ctx:
        validate_subtitles(tl2)
    assert ctx.value.code == "SUBTITLE_ORPHAN"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])