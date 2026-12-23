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


# ==================== FP180-A6-FIX3 追加測試（原 45 支零改動；真實 ORM／pin manifest 輸入） ====================

import hashlib  # noqa: E402
import json  # noqa: E402
import time  # noqa: E402

from app.models_timeline_v3 import TimelineClip, TimelineCut  # noqa: E402
from app.services import timeline_contract as tcm  # noqa: E402
from app.services.ffmpeg_plan_compiler import XFADE_TRANSITIONS  # noqa: E402
from app.services.timeline_contract import (  # noqa: E402
    MAX_BEATS,
    MAX_BOUNDARIES,
    TRANSITIONS,
    clip_from_manifest,
    clip_from_orm,
    timeline_from_manifest,
    timeline_from_orm,
)
from app.services.timeline_v3 import _build_manifest, _manifest_clip  # noqa: E402


def _orm(**kw):
    d = dict(track_kind="video", track_index=1, media_ref="/fake/v.mp4", shot_ref="s0",
             clip_ref="", source_version="", source_in_ms=0, source_out_ms=5000,
             timeline_start_ms=0, transition="cut", transition_duration_ms=0, label="",
             enabled=True, properties={})
    d.update(kw)
    return TimelineClip(**d)


def _real_timeline_rows():
    """真實 TimelineClip：video×3（連續）＋audio×3＋music＋subtitle（properties.text）。"""
    rows = []
    for i in range(3):
        rows.append(_orm(shot_ref=f"s{i}", media_ref=f"/fake/s{i}.mp4", clip_ref=f"c{i}",
                         source_version=f"v{i}", source_in_ms=1000, source_out_ms=1000 + 60000,
                         timeline_start_ms=i * 60000))
        rows.append(_orm(track_kind="audio", track_index=1, shot_ref=f"s{i}",
                         media_ref=f"/fake/a{i}.wav", source_out_ms=60000,
                         timeline_start_ms=i * 60000))
    rows.append(_orm(track_kind="music", track_index=1, shot_ref="bgm", media_ref="/fake/bgm.wav",
                     source_out_ms=180000, timeline_start_ms=0,
                     properties={"volume": 0.5, "ducking": True}))
    rows.append(_orm(track_kind="subtitle", track_index=1, shot_ref="", media_ref="",
                     source_out_ms=2000, timeline_start_ms=1000, label="sub1",
                     properties={"text": "你好，世界"}))
    return rows


def _real_manifest(rows):
    cut = TimelineCut(project_id=1, name="rough_cut", version=3)
    return _build_manifest(cut, rows)


# ---- 真實 ORM → 合約 ----

def test_fix3_real_orm_full_timeline_roundtrip_keeps_clip_ref_and_source_version():
    rows = _real_timeline_rows()
    tl = timeline_from_orm(rows)
    assert tl["total_sec"] >= 180.0
    v0 = next(c for c in tl["clips"] if c["track_kind"] == "video" and c["shot_ref"] == "s0")
    assert v0["clip_ref"] == "c0" and v0["source_version"] == "v0"
    assert v0["source_in_ms"] == 1000 and v0["duration_ms"] == 60000
    sub = next(c for c in tl["clips"] if c["track_kind"] == "subtitle")
    assert sub["text"] == "你好，世界"
    assert validate_av_alignment(tl)["aligned"]
    assert validate_subtitles(tl)["count"] == 1
    validate_transitions(tl)
    blob = serialize_timeline(tl)
    assert deserialize_timeline(blob)["clips"] == tl["clips"]


def test_fix3_orm_accepts_timelinecut_object_with_clips():
    cut = TimelineCut(project_id=1, name="rough_cut", version=1)
    cut.clips = _real_timeline_rows()
    assert timeline_from_orm(cut)["total_ms"] == 180000


def test_fix3_orm_unflushed_defaults_none_use_column_defaults():
    row = TimelineClip(track_kind="video", media_ref="/fake/v.mp4", shot_ref="s0",
                       source_in_ms=0, source_out_ms=200000, timeline_start_ms=0)
    d = clip_from_orm(row)
    assert d["track_index"] == 1 and d["transition"] == "cut"
    assert d["transition_duration_ms"] == 0 and d["enabled"] is True and d["properties"] == {}
    assert timeline_from_orm([row])["total_ms"] == 200000


def test_fix3_orm_missing_required_numbers_and_wrong_object_rejected():
    row = TimelineClip(track_kind="video", media_ref="/fake/v.mp4", shot_ref="s0")
    with pytest.raises(TimelineContractError) as ctx:
        timeline_from_orm([row])
    assert ctx.value.code == "INVALID_INT"
    with pytest.raises(TimelineContractError) as ctx2:
        validate_clip(_orm(), 0)  # ORM 物件不可直接當 dict
    assert ctx2.value.code == "CLIP_NOT_OBJECT"
    with pytest.raises(TimelineContractError) as ctx3:
        clip_from_orm(object())
    assert ctx3.value.code == "ORM_CLIP_INVALID"


def test_fix3_orm_bad_property_and_none_clip_in_list():
    with pytest.raises(TimelineContractError):
        timeline_from_orm([_orm(properties={"volume": float("nan")})])
    with pytest.raises(TimelineContractError) as ctx:
        timeline_from_orm([None])
    assert ctx.value.code == "ORM_CLIP_INVALID"
    with pytest.raises(TimelineContractError) as ctx2:
        timeline_from_orm("not a list")
    assert ctx2.value.code == "CLIPS_NOT_LIST"


# ---- 真實 pin manifest（_manifest_clip／_build_manifest）→ 合約 ----

def test_fix3_real_manifest_clip_direct_feed_rejected_but_adapter_accepts():
    row = _orm(source_out_ms=200000)
    mc = _manifest_clip(row)
    assert "duration_ms" in mc and "timeline_end_ms" in mc  # 真實輸出含衍生欄
    with pytest.raises(TimelineContractError) as ctx:
        validate_clip(mc, 0)
    assert ctx.value.code == "SCHEMA_EXTRA_KEYS"
    out = clip_from_manifest(mc)
    assert set(out) <= tcm.CLIP_KEYS and "duration_ms" not in out
    assert validate_clip(out, 0)["duration_ms"] == 200000


def test_fix3_real_full_manifest_to_contract_matches_orm_path():
    rows = _real_timeline_rows()
    manifest = _build_manifest(TimelineCut(project_id=1, name="c", version=1), rows)
    assert manifest["clip_count"] == len(rows)
    from_manifest = timeline_from_manifest(manifest)
    from_orm = timeline_from_orm(rows)
    key = lambda c: (c["timeline_start_ms"], c["track_kind"], c["track_index"], c["shot_ref"])  # noqa: E731
    assert sorted(from_manifest["clips"], key=key) == sorted(from_orm["clips"], key=key)
    assert from_manifest["total_ms"] == from_orm["total_ms"]
    assert timeline_from_manifest(manifest["clips"])["total_ms"] == from_orm["total_ms"]


def test_fix3_manifest_adapter_rejects_bad_fields():
    mc = _manifest_clip(_orm(source_out_ms=5000))
    for patch, code in (
        ({"duration_ms": 4000}, "MANIFEST_DURATION_MISMATCH"),
        ({"timeline_end_ms": 9999}, "MANIFEST_DURATION_MISMATCH"),
        ({"duration_ms": True}, "INVALID_INT"),
        ({"duration_ms": "5000"}, "INVALID_INT"),
        ({"timeline_start_ms": 1.5}, "INVALID_INT"),
        ({"bogus": 1}, "SCHEMA_EXTRA_KEYS"),
    ):
        bad = dict(mc, **patch)
        with pytest.raises(TimelineContractError) as ctx:
            clip_from_manifest(bad)
        assert ctx.value.code == code, (patch, ctx.value.code)
    for missing in ("source_out_ms", "duration_ms", "timeline_end_ms"):
        mc.pop(missing)
    with pytest.raises(TimelineContractError) as ctx:
        clip_from_manifest(mc)
    assert ctx.value.code == "MANIFEST_DURATION_MISSING"
    with pytest.raises(TimelineContractError):
        clip_from_manifest("x")
    with pytest.raises(TimelineContractError):
        clip_from_manifest({"track_kind": "video", "source_out_ms": 0, "source_in_ms": 0})


# ---- transition：單一來源（cut + 編譯器 XFADE） ----

def test_fix3_transitions_single_source_is_compiler_vocabulary():
    assert set(TRANSITIONS) == {"cut"} | set(XFADE_TRANSITIONS)
    for name in sorted(XFADE_TRANSITIONS):
        c = validate_clip(_vc(0, 5000, transition=name, trans_ms=500), 0)
        assert c["transition"] == name


def test_fix3_transition_none_maps_to_cut_and_wipe_slide_rejected():
    assert validate_clip(_vc(0, 5000, transition="none"), 0)["transition"] == "cut"
    for bad in ("wipe", "slide"):
        with pytest.raises(TimelineContractError) as ctx:
            validate_clip(_vc(0, 5000, transition=bad, trans_ms=500), 0)
        assert ctx.value.code == "TRANSITION_NOT_COMPILER_SUPPORTED"
    for bad in ("Fade2", "", 5, None, ["fade"]):
        with pytest.raises(TimelineContractError) as ctx:
            validate_clip(_vc(0, 5000, transition=bad), 0)
        assert ctx.value.code == "INVALID_TRANSITION"


def test_fix3_real_orm_none_transition_from_service_slug():
    # 服務層合法 slug "none"（orm 取得）→ cut
    d = clip_from_orm(_orm(transition="none"))
    assert validate_clip(d, 0)["transition"] == "cut"


# ---- compiler parity 三碼 ----

def _tl(clips, min_total_sec=0):
    return build_and_validate_timeline(clips, min_total_sec=min_total_sec)


def test_fix3_parity_multi_video_track():
    tl = _tl([_vc(0, 5000, shot="a"), _vc(0, 5000, shot="b", track=2)])
    with pytest.raises(TimelineContractError) as ctx:
        validate_transitions(tl)
    assert ctx.value.code == "MULTI_VIDEO_TRACK"


def test_fix3_parity_video_gap_and_covered_gap_not_false_positive():
    tl = _tl([_vc(0, 5000, shot="a"), _vc(9000, 5000, shot="b")])
    with pytest.raises(TimelineContractError) as ctx:
        validate_transitions(tl)
    assert ctx.value.code == "VIDEO_GAP"
    assert "4000ms" in ctx.value.detail
    # 長鏡內含短鏡：後續鏡起點在長鏡覆蓋內 → 非縫隙（走重疊規則：cut/cut 重疊拒，而非 VIDEO_GAP）
    tl2 = _tl([_vc(0, 20000, shot="a"), _vc(1000, 1000, shot="b"), _vc(5000, 1000, shot="c")])
    with pytest.raises(TimelineContractError) as ctx2:
        validate_transitions(tl2)
    assert ctx2.value.code == "CLIP_OVERLAP"


def test_fix3_parity_cut_with_duration_and_xfade_needs_duration():
    tl = _tl([_vc(0, 5000, shot="a", transition="cut", trans_ms=300)])
    with pytest.raises(TimelineContractError) as ctx:
        validate_transitions(tl)
    assert ctx.value.code == "CUT_WITH_DURATION"
    # 非首段：fade 但 0ms → 編譯器同拒
    tl2 = _tl([_vc(0, 5000, shot="a"), _vc(5000, 5000, shot="b", transition="fade", trans_ms=0)])
    with pytest.raises(TimelineContractError) as ctx2:
        validate_transitions(tl2)
    assert ctx2.value.code == "TRANSITION_NEEDS_DURATION"


def test_fix3_parity_audio_music_transition_rules():
    a1 = dict(_ac(0, 5000, "a"), track_index=1)
    a2 = dict(_ac(5000, 5000, "b"), track_index=1, transition="fade", transition_duration_ms=0)
    tl = _tl([_vc(0, 5000, shot="a"), _vc(5000, 5000, shot="b"), a1, a2])
    with pytest.raises(TimelineContractError) as ctx:
        validate_transitions(tl)
    assert ctx.value.code == "TRANSITION_NEEDS_DURATION"
    m1 = {"track_kind": "music", "track_index": 1, "media_ref": "/m.wav", "source_in_ms": 0,
          "source_out_ms": 3000, "timeline_start_ms": 0}
    m2 = dict(m1, timeline_start_ms=3000, transition="cut", transition_duration_ms=200)
    tl2 = _tl([_vc(0, 6000, shot="a"), m1, m2])
    with pytest.raises(TimelineContractError) as ctx2:
        validate_transitions(tl2)
    assert ctx2.value.code == "CUT_WITH_DURATION"


def test_fix3_deliberate_difference_video_overlap_with_transition_is_allowed():
    # 刻意不拒（編譯器要求連續；合約以重疊表示轉場區，由 adapter 轉換）；此測試鎖定該行為
    tl = _tl([_vc(0, 5000, shot="a", transition="fade", trans_ms=500),
              _vc(4500, 5000, shot="b", transition="fade", trans_ms=500)])
    assert validate_transitions(tl)["edges"][0]["overlap_ms"] == 500


def test_fix3_deliberate_difference_audio_gap_not_rejected():
    # 刻意不拒音訊縫隙（編譯器 _require_contiguous 會拒；NOT VERIFIED 是否由 studio_assembly 補靜音）
    a1 = dict(_ac(0, 2000, "a"), track_index=1)
    a2 = dict(_ac(9000, 2000, "b"), track_index=1)
    tl = _tl([_vc(0, 5000, shot="a"), _vc(5000, 6000, shot="b"), a1, dict(a2, source_out_ms=6000, timeline_start_ms=5000)])
    assert validate_transitions(tl)["visible_ok"] == 2


# ---- D1 區間掃描：非相鄰 cut/cut ----

def test_fix3_nonadjacent_cut_cut_overlap_long_shot_containing_two():
    long_shot = _vc(0, 10000, shot="long")
    mid = _vc(10, 200, shot="mid", transition="fade", trans_ms=200)
    inner = _vc(300, 100, shot="inner")
    tl = _tl([long_shot, mid, inner])
    with pytest.raises(TimelineContractError) as ctx:
        validate_transitions(tl)
    assert ctx.value.code == "CLIP_OVERLAP"  # long×inner 為非相鄰對


def test_fix3_overlap_boundary_exact_and_plus_one():
    ok = _tl([_vc(0, 2000, shot="a", transition="fade", trans_ms=500),
              _vc(1500, 2000, shot="b", transition="fade", trans_ms=500)])
    assert validate_transitions(ok)["edges"][0]["overlap_ms"] == 500
    bad = _tl([_vc(0, 2000, shot="a", transition="fade", trans_ms=500),
               _vc(1499, 2000, shot="b", transition="fade", trans_ms=500)])
    with pytest.raises(TimelineContractError) as ctx:
        validate_transitions(bad)
    assert ctx.value.code == "TRANSITION_OVERLAP_EXCEEDS"


# ---- NaN／inf properties 與序列化 ----

@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_fix3_nan_inf_properties_rejected_nested(value):
    for props in ({"volume": value}, {"a": {"b": [1, value]}}):
        with pytest.raises(TimelineContractError) as ctx:
            validate_clip(dict(_vc(0, 5000), properties=props), 0)
        assert ctx.value.code == "INVALID_PROPERTIES"


def test_fix3_serialize_rejects_nan_total_and_unserializable():
    with pytest.raises(TimelineContractError) as ctx:
        serialize_timeline({"clips": [], "total_ms": float("nan")})
    assert ctx.value.code == "INVALID_TIMELINE"
    with pytest.raises(TimelineContractError):
        serialize_timeline({"clips": [{"x": object()}], "total_ms": 1})


def _blob(text):
    return {"json": text, "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()}


def test_fix3_deserialize_rejects_nan_constant_and_junk_clips():
    for text, code in (
        ('{"clips":[],"total_ms":NaN}', "INVALID_JSON"),
        ('{"clips":"junk"}', "INVALID_TIMELINE"),
        ('{"clips":[1],"total_ms":0}', "CLIP_NOT_OBJECT"),
        ('{"clips":[{"track_kind":"video"}],"total_ms":0}', "INVALID_INT"),
    ):
        with pytest.raises(TimelineContractError) as ctx:
            deserialize_timeline(_blob(text))
        assert ctx.value.code == code, (text, ctx.value.code)


def test_fix3_deserialize_detects_tampered_derived_fields_even_with_valid_sha():
    tl = build_and_validate_timeline([_vc(0, 200000, shot="a")])
    blob = serialize_timeline(tl)
    assert deserialize_timeline(blob)["total_ms"] == 200000
    data = json.loads(blob["json"])
    data["clips"][0]["duration_ms"] = 1  # 竄改衍生欄，重算 sha
    with pytest.raises(TimelineContractError) as ctx:
        deserialize_timeline(_blob(json.dumps(data, sort_keys=True, separators=(",", ":"))))
    assert ctx.value.code == "CLIP_TAMPERED"
    data = json.loads(blob["json"])
    data["total_ms"] = 5
    with pytest.raises(TimelineContractError) as ctx2:
        deserialize_timeline(_blob(json.dumps(data)))
    assert ctx2.value.code == "TOTAL_MISMATCH"
    data = json.loads(blob["json"])
    data["clips"][0]["media_ref"] = ""
    with pytest.raises(TimelineContractError) as ctx3:
        deserialize_timeline(_blob(json.dumps(data)))
    assert ctx3.value.code == "MISSING_MEDIA"


# ---- min_total_sec／tolerance／beats ----

@pytest.mark.parametrize("bad", [float("nan"), float("inf"), True, "180", None, -1, 10**400])
def test_fix3_min_total_sec_invalid_contract_error(bad):
    with pytest.raises(TimelineContractError) as ctx:
        build_and_validate_timeline([_vc(0, 200000)], min_total_sec=bad)
    assert ctx.value.code == "INVALID_MIN_TOTAL"


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), True, False, "10", None, -1, 10**400])
def test_fix3_tolerance_invalid_contract_error_all_entrypoints(bad):
    with pytest.raises(TimelineContractError) as c1:
        align_cuts_to_beats([100], [100], tolerance_ms=bad)
    assert c1.value.code == "INVALID_TOLERANCE"
    with pytest.raises(TimelineContractError) as c2:
        align_cuts_to_phrases([100], [100], tolerance_ms=bad)
    assert c2.value.code == "INVALID_TOLERANCE"
    tl = _tl([_vc(0, 5000, shot="a"), _ac(0, 5000, "a")])
    with pytest.raises(TimelineContractError) as c3:
        validate_av_alignment(tl, tolerance_ms=bad)
    assert c3.value.code == "INVALID_TOLERANCE"


def test_fix3_beats_semantics_preserved_tie_duplicates_and_bounds():
    r = align_cuts_to_beats([250], [0, 500], tolerance_ms=300)["mapping"][0]
    assert r["beat_index"] == 0  # 平手取較前
    r = align_cuts_to_beats([250], [0, 0, 500], tolerance_ms=300)["mapping"][0]
    assert r["beat_index"] == 0  # 重複值取最前索引
    r = align_cuts_to_beats([900], [0, 500], tolerance_ms=500)["mapping"][0]
    assert (r["beat_index"], r["delta_ms"]) == (1, 400)
    r = align_cuts_to_beats([10], [100, 200], tolerance_ms=100)["mapping"][0]
    assert (r["beat_index"], r["delta_ms"]) == (0, 90)
    assert align_cuts_to_phrases([1000], [0, 1000, 2000], tolerance_ms=0)["mapping"][0]["phrase_index"] == 1


def test_fix3_beats_matches_bruteforce_on_random_grid():
    import random
    rnd = random.Random(7)
    grid = sorted(rnd.randrange(0, 100000) for _ in range(300))
    bounds = [rnd.randrange(0, 100000) for _ in range(300)]
    got = align_cuts_to_beats(bounds, grid, tolerance_ms=10**6)["mapping"]
    for b, g in zip(bounds, got):
        brute = min(range(len(grid)), key=lambda i: abs(grid[i] - b))
        assert g["beat_index"] == brute


def test_fix3_beats_limits_and_perf_5000x20000():
    bounds = [i * 120 for i in range(MAX_BOUNDARIES)]
    beats = [i * 30 for i in range(MAX_BEATS)]
    t0 = time.perf_counter()
    res = align_cuts_to_beats(bounds, beats, tolerance_ms=30)
    assert len(res["mapping"]) == MAX_BOUNDARIES
    assert time.perf_counter() - t0 < 1.0  # O(B log N)；舊 O(B×N) 約 5 秒
    with pytest.raises(TimelineContractError) as c1:
        align_cuts_to_beats(bounds + [1], beats, tolerance_ms=30)
    assert c1.value.code == "BOUNDARIES_TOO_MANY"
    with pytest.raises(TimelineContractError) as c2:
        align_cuts_to_beats([0], beats + [10**6], tolerance_ms=30)
    assert c2.value.code == "BEATS_TOO_MANY"
    with pytest.raises(TimelineContractError) as c3:
        align_cuts_to_phrases([0], beats + [10**6], tolerance_ms=30)
    assert c3.value.code == "PHRASES_TOO_MANY"


def test_fix3_beats_bad_inputs_consistent_exceptions():
    for bounds, grid in (([1.5], [1]), ([True], [1]), (["1"], [1]), ([10**400], [1]),
                         ([1], [10**400]), ([-1], [1]), ([1], [-1]), ([1], [5, 3])):
        with pytest.raises(TimelineContractError):
            align_cuts_to_beats(bounds, grid, tolerance_ms=5)
        with pytest.raises(TimelineContractError):
            align_cuts_to_phrases(bounds, grid, tolerance_ms=5)


# ---- 長度上限與字元 ----

def test_fix3_subtitle_text_and_media_ref_length_limits():
    ok = dict(_sc(0, 1000), properties={"text": "x" * tcm.MAX_SUBTITLE_TEXT_LEN})
    assert len(validate_clip(ok, 0)["text"]) == tcm.MAX_SUBTITLE_TEXT_LEN
    over = dict(_sc(0, 1000), properties={"text": "x" * (tcm.MAX_SUBTITLE_TEXT_LEN + 1)})
    with pytest.raises(TimelineContractError) as ctx:
        validate_clip(over, 0)
    assert ctx.value.code == "SUBTITLE_TEXT_TOO_LONG"
    assert validate_clip(_vc(0, 1000, media="/" + "a" * (tcm.MAX_MEDIA_REF_LEN - 1)), 0)
    with pytest.raises(TimelineContractError) as c2:
        validate_clip(_vc(0, 1000, media="/" + "a" * tcm.MAX_MEDIA_REF_LEN), 0)
    assert c2.value.code == "MEDIA_REF_TOO_LONG"
    for field, code in (("shot_ref", "SHOT_REF_TOO_LONG"), ("clip_ref", "CLIP_REF_TOO_LONG"),
                        ("source_version", "SOURCE_VERSION_TOO_LONG")):
        with pytest.raises(TimelineContractError) as c3:
            validate_clip(dict(_vc(0, 1000), **{field: "z" * (tcm.MAX_REF_LEN + 1)}), 0)
        assert c3.value.code == code


@pytest.mark.parametrize("ch", ["\u200b", "\u202e", "\ufeff", "\x00", "\x1b", "\x7f", "\u0085", "\u2060"])
def test_fix3_bad_chars_rejected_in_properties_subtitle_media_label(ch):
    with pytest.raises(TimelineContractError):
        validate_clip(dict(_vc(0, 1000), properties={"k": "a" + ch}), 0)
    with pytest.raises(TimelineContractError):
        validate_clip(dict(_vc(0, 1000), properties={"a" + ch: 1}), 0)
    with pytest.raises(TimelineContractError):
        validate_clip(dict(_vc(0, 1000), properties={"n": [{"k": ch}]}), 0)
    with pytest.raises(TimelineContractError):
        validate_clip(dict(_sc(0, 1000), properties={"text": "hi" + ch}), 0)
    with pytest.raises(TimelineContractError):
        validate_clip(_vc(0, 1000, media="/m" + ch + ".mp4"), 0)
    with pytest.raises(TimelineContractError):
        validate_clip(dict(_vc(0, 1000), label="L" + ch), 0)


def test_fix3_zero_width_only_subtitle_not_treated_as_text_and_newline_allowed():
    with pytest.raises(TimelineContractError):
        validate_clip(dict(_sc(0, 1000, label=""), properties={"text": "\u200b"}), 0)
    c = validate_clip(dict(_sc(0, 1000), properties={"text": "line1\nline2", "note": "a\tb"}), 0)
    assert c["text"] == "line1\nline2"
    with pytest.raises(TimelineContractError):  # 字幕內 \t 編譯器拒
        validate_clip(dict(_sc(0, 1000), properties={"text": "a\tb"}), 0)


# ---- 巨數與裸例外 ----

def test_fix3_huge_numbers_contract_errors_not_bare_exceptions():
    huge = 10**400
    for patch in ({"timeline_start_ms": huge}, {"source_out_ms": huge}, {"source_in_ms": huge},
                  {"track_index": huge}, {"transition_duration_ms": huge},
                  {"timeline_start_ms": -huge}, {"source_out_ms": float("inf")}):
        with pytest.raises(TimelineContractError):
            validate_clip(dict(_vc(0, 5000), **patch), 0)
    with pytest.raises(TimelineContractError):
        build_and_validate_timeline([_vc(0, 5000)], min_total_sec=huge)


def test_fix3_fuzz_validate_clip_only_contract_errors():
    junk = [None, True, 1, 1.5, "x", [], {}, (1,), b"b", float("nan"), 10**400]
    for field in sorted(tcm.CLIP_KEYS):
        for v in junk:
            try:
                validate_clip(dict(_vc(0, 5000), **{field: v}), 0)
            except TimelineContractError:
                pass  # 預期；任何其他例外型別會使測試失敗


def test_fix3_perf_10000_clips_validate_and_transition_scan():
    clips = [_vc(i * 60, 60, shot=f"s{i}") for i in range(MAX_CLIPS_FOR_PERF)]
    t0 = time.perf_counter()
    tl = build_and_validate_timeline(clips, min_total_sec=0)
    validate_transitions(tl)
    assert time.perf_counter() - t0 < 5.0
    with pytest.raises(TimelineContractError) as ctx:
        build_and_validate_timeline(clips + [_vc(0, 60, shot="x")], min_total_sec=0)
    assert ctx.value.code == "CLIPS_TOO_MANY"


MAX_CLIPS_FOR_PERF = 10000


if __name__ == "__main__":
    pytest.main([__file__, "-v"])