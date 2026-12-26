"""K06-D 整合測試（Flint 1.1 派工 E 項）：K06-A 引擎 × K06-C 交換層 × K06-B 音訊/字幕。

純 CPU、零第三方依賴。覆蓋：
1. 真實 Timeline（Timebase(24,1)）多軌（video/dialogue/music/locked）→ frame-accurate clip
   → split_clip / ripple_delete / undo/redo → timeline_dict（OTIO_EDL_COMPAT_SPEC §1 schema）
   → export_cmx3600_edl → parse_cmx3600_edl（24/1）frame 精確往返＋事件區恒等 re-export；
   → export_otio_json → parse_otio_json 往返；locked 軌拒止。
2. build_exchange_compatibility_report 措辭（K06-C QA O1：不得再有「位元一致」；
   必列不可保留項仍在；lossless_interop_claimed=False）。
3. audio_post_engine：music＋dialogue 區間（含短區間 (1.0,1.03)，K06-B QA O1）ducking；
   locked Track 原樣保留（同一實例）。
4. SubtitleCue 列表 export_srt/parse_srt 與 export_vtt/parse_vtt 雙向往返。
"""
from __future__ import annotations

import json

import pytest

from app.services.audio_post_engine import (
    AUDIO_TRACK_LOCKED,
    SubtitleCue,
    Track as AudioTrack,
    apply_auto_ducking,
    evaluate_gain_db,
    export_srt,
    export_vtt,
    parse_srt,
    parse_vtt,
)
from app.services.timeline_engine import Timebase, Timeline, TimelineError
from app.services.timeline_exchange import (
    TimelineExchangeError,
    build_exchange_compatibility_report,
    export_cmx3600_edl,
    export_edl_from_events,
    export_otio_json,
    parse_cmx3600_edl,
    parse_otio_json,
    timeline_to_exchange_dict,
)


def _norm_tracks(tdict: dict) -> dict:
    out = {}
    for t in sorted(tdict["tracks"], key=lambda x: x["track_id"]):
        out[t["track_id"]] = {
            "kind": t["kind"],
            "locked": t["locked"],
            "clips": sorted((c["clip_id"], c["start_frame"], c["duration_frames"],
                             c["source_in_frame"], c["source_out_frame"]) for c in t["clips"]),
        }
    return out


def test_integration_engine_to_exchange_frame_accurate():
    tl = Timeline(Timebase(24, 1), name="integ")
    tl.add_track("v1", "video")
    tl.add_track("a1", "dialogue")
    tl.add_track("m1", "music")
    tl.add_track("s1", "sfx")
    tl.add_track("t1", "subtitle")
    tl.add_track("v2", "video", locked=True)
    tl.add_clip("v1", "c1", 0, 48, source_in_frame=96, source_out_frame=144, name="shot1")
    tl.add_clip("a1", "d1", 0, 24, name="dlg")
    tl.add_clip("m1", "m1c", 24, 48, name="musicbed")
    tl.add_clip("s1", "s1c", 72, 24, source_in_frame=24, source_out_frame=48, name="sfxhit")
    tl.add_clip("t1", "t1c", 96, 24, source_in_frame=48, source_out_frame=72, name="titlecard")
    left, right = tl.split_clip("c1", 20)
    assert left.duration_frames == 20 and right.duration_frames == 28
    tl.add_clip("a1", "d2", 24, 24, name="dlg2")
    tl.ripple_delete("d1")  # a1：d2 左移 24→0
    assert tl.get_clip("d2").start_frame == 0
    # locked 軌拒止（狀態不变）
    with pytest.raises(TimelineError) as exc:
        tl.add_clip("v2", "x", 0, 10)
    assert exc.value.code == "TRACK_LOCKED"
    # undo/redo 確定性（ripple 還原→redo 回復，digest 恒等）
    d_after = tl.compute_timeline_digest()
    tl.undo()
    assert tl.get_clip("d1").start_frame == 0
    tl.redo()
    assert tl.compute_timeline_digest() == d_after

    # K06-FIX-BRIDGE 條件 1：產品級橋（sources 覆蓋所有 clip_id；split 兩段各自有 reel）
    sources = {"c1": "REEL_A", "c1_split": "REEL_A", "d2": "REEL_B", "m1c": "REEL_C",
               "s1c": "REEL_D", "t1c": "REEL_E"}
    td = timeline_to_exchange_dict(tl, sources)
    # --- EDL 往返（frame 精確）---
    edl = export_cmx3600_edl(td)
    parsed = parse_cmx3600_edl(edl, fps_num=24, fps_den=1)
    assert parsed["drop_frame"] is False
    assert len(parsed["events"]) == 6  # d2 / m1c / s1c / t1c / c1左段 / c1右段（v2 locked 空軌無事件）
    rec_events = {(e["record_in_frames"], e["record_out_frames"]) for e in parsed["events"]}
    rec_engine = {(c.start_frame, c.end_frame) for c in tl.clips()}
    assert rec_events == rec_engine, "record 入出點 frame 精確往返"
    src_events = {(e["source_in_frames"], e["source_out_frames"]) for e in parsed["events"]}
    src_engine = {(c.source_in_frame, c.source_out_frame) for c in tl.clips()}
    assert src_events == src_engine, "source 入出點 frame 精確往返（含 split 同步）"
    # 事件區恒等 re-export（K06-C QA O1 口径：不含 TITLE；事件列表相等）
    re_export = export_edl_from_events(parsed["events"])
    assert parse_cmx3600_edl(re_export, fps_num=24, fps_den=1)["events"] == parsed["events"]
    # --- OTIO 往返（結構＋frame 精確＋locked）---
    restored = parse_otio_json(export_otio_json(td))
    assert restored["name"] == td["name"]
    assert restored["timebase"] == td["timebase"]
    assert _norm_tracks(restored) == _norm_tracks(td)
    assert any(t["locked"] for t in restored["tracks"]), "locked 軌经 OTIO 路徑保留"
    # K06-FIX-BRIDGE 條件 1：track_type 完整往返（dialogue/music/sfx/subtitle 不被折成 audio）
    orig_types = {t["track_id"]: t["track_type"] for t in td["tracks"]}
    restored_types = {t["track_id"]: t["track_type"] for t in restored["tracks"]}
    assert restored_types == orig_types, "track_type OTIO 往返完整保留"
    assert restored_types["v1"] == "video" and restored_types["a1"] == "dialogue"
    assert restored_types["m1"] == "music" and restored_types["s1"] == "sfx"
    assert restored_types["t1"] == "subtitle" and restored_types["v2"] == "video"


def test_integration_missing_source_fail_closed():
    """K06-FIX-BRIDGE 條件 1：缺 source fail-closed（不得預設假 REEL_A）。"""
    tl = Timeline(Timebase(24, 1), name="miss")
    tl.add_track("v1", "video")
    tl.add_clip("v1", "c1", 0, 10, name="x")
    with pytest.raises(TimelineExchangeError) as exc:
        timeline_to_exchange_dict(tl, {})
    assert exc.value.code == "EXCHANGE_MISSING_SOURCE"
    with pytest.raises(TimelineExchangeError) as exc2:
        timeline_to_exchange_dict(tl, {"other_clip": "REEL_X"})
    assert exc2.value.code == "EXCHANGE_MISSING_SOURCE"
    with pytest.raises(TimelineExchangeError) as exc3:
        timeline_to_exchange_dict(tl, {"c1": "   "})
    assert exc3.value.code == "EXCHANGE_MISSING_SOURCE", "空白 source 亦拒"


def test_integration_compatibility_report_wording():
    report = build_exchange_compatibility_report()
    blob = json.dumps(report, ensure_ascii=False)
    assert "位元一致" not in blob, "K06-C QA O1（K06-D 修）：不得再宣稱位元一致"
    assert "事件區恒等" in blob
    assert report["lossless_interop_claimed"] is False
    for needle in ("volume automation", "auto-ducking", "非標準轉場", "color grading", "locked"):
        assert any(needle in item for item in report["cannot_preserve_native_effects"]), \
            f"必列不可保留項缺：{needle}"


def test_integration_audio_ducking_and_subtitles():
    music = AudioTrack(id="m1", kind="music", volume_db=-2.0)
    locked_flag = AudioTrack(id="music_locked", kind="music", volume_db=-2.0, locked=True)
    locked_id = AudioTrack(id=f"m_{AUDIO_TRACK_LOCKED}", kind="music", volume_db=-2.0)
    dlg = AudioTrack(id="d1", kind="dialogue")
    intervals = [(1.0, 1.03), (2.0, 3.0)]  # 含短區間（K06-B QA O1）
    result = apply_auto_ducking([music, locked_flag, locked_id, dlg], intervals)
    ducked = result[0]
    assert result[1] is locked_flag and result[2] is locked_id, "locked 原樣保留（同一實例）"
    assert result[3] is dlg
    assert evaluate_gain_db(ducked, 1.02) < -2.0, "短區間內壓低"
    assert evaluate_gain_db(ducked, 1.05) == pytest.approx(-2.0), "短區間後恢復基準"
    assert evaluate_gain_db(ducked, 2.5) < -2.0, "正常區間內壓低"
    assert evaluate_gain_db(ducked, 4.0) == pytest.approx(-2.0), "區間外基準"
    # --- 字幕雙向往返（SRT 降保真：時間/文字；VTT 全保真：id/speaker/時間/文字）---
    cues = [SubtitleCue(cue_id="c1", start_ms=0, end_ms=1000, text="hello", speaker="A", lang="en"),
            SubtitleCue(cue_id="c2", start_ms=1500, end_ms=2500, text="world", speaker="B", lang="en")]
    srt = parse_srt(export_srt(cues))
    assert [(c.start_ms, c.end_ms, c.text) for c in srt] == [(0, 1000, "hello"), (1500, 2500, "world")]
    vtt = parse_vtt(export_vtt(cues))
    assert [(c.cue_id, c.start_ms, c.end_ms, c.text, c.speaker) for c in vtt] == \
        [("c1", 0, 1000, "hello", "A"), ("c2", 1500, 2500, "world", "B")]