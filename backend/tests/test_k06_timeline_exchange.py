"""K06-C 時間軸交換層測試（純 CPU、零第三方；工單 FILMPRINT-K06-C-EDL-EXCHANGE-R3）。

覆蓋：CMX 3600 EDL 匯出格式/解析/往返（事件編號、reel、軌道欄、transition、SMPTE TC↔frame
精確、clip name 注释、FCM 必要、drop-frame 拒止、EDL 無 fps→parse 須提供 timebase）；
OTIO-flavored JSON 匯出結構（Timeline.1/Stack.1/Track.1/Clip.2/RationalTime.1）/解析/往返
（name/timebase/tracks/clips/locked）；誠實相容報告必列不可保留原生效果
（volume automation/auto-ducking/非標準轉場/color grading/locked）且 lossless_interop_claimed=False。
"""
from __future__ import annotations

import json

import pytest

from app.services.timeline_exchange import (
    ExchangeError,
    TimelineExchangeError,
    _rate_to_fraction,
    build_exchange_compatibility_report,
    export_cmx3600_edl,
    export_edl_from_events,
    export_otio_json,
    frames_to_smpte,
    parse_cmx3600_edl,
    parse_otio_json,
    smpte_to_frames,
)


def _timeline():
    return {
        "name": "草地見面_EP01",
        "timebase": {"fps_num": 24, "fps_den": 1},
        "tracks": [
            {"track_id": "v1", "kind": "video", "name": "主畫面", "locked": False,
             "clips": [
                 {"clip_id": "c1", "source": "REEL_A", "name": "shot_01",
                  "start_frame": 0, "duration_frames": 48,
                  "source_in_frame": 96, "source_out_frame": 144},
                 {"clip_id": "c2", "source": "REEL_A", "name": "shot_02",
                  "start_frame": 48, "duration_frames": 24,
                  "source_in_frame": 0, "source_out_frame": None},
             ]},
            {"track_id": "a1", "kind": "audio", "name": "對白", "locked": True,
             "clips": [
                 {"clip_id": "a1", "source": "REEL_D", "name": "dialog_01",
                  "start_frame": 0, "duration_frames": 72,
                  "source_in_frame": 0, "source_out_frame": None},
             ]},
        ],
    }


# ============================================================ SMPTE TC

def test_smpte_timecode_conversion_and_roundtrip():
    assert frames_to_smpte(25, 24) == "00:00:01:01"
    assert frames_to_smpte(24, 24) == "00:00:01:00"
    assert frames_to_smpte(3600, 24) == "00:02:30:00"
    assert frames_to_smpte(24, 25) == "00:00:00:24"
    for f in (0, 1, 23, 24, 1439, 1440, 99999):
        assert smpte_to_frames(frames_to_smpte(f, 24), 24) == f
    # 23.976：nominal 24（FF 欄 0..23）
    assert frames_to_smpte(24, 24000, 1001) == "00:00:01:00"
    assert smpte_to_frames("00:00:01:00", 24000, 1001) == 24
    with pytest.raises(ExchangeError):
        frames_to_smpte(-1, 24)
    with pytest.raises(ExchangeError):
        smpte_to_frames("00:00:60:00", 24)
    with pytest.raises(ExchangeError):
        smpte_to_frames("bad", 24)


# ============================================================ CMX 3600 EDL

def test_edl_export_format():
    text = export_cmx3600_edl(_timeline())
    lines = text.split("\n")
    assert lines[0] == "TITLE: 草地見面_EP01"
    assert lines[1] == "FCM: NON-DROP FRAME"
    event_lines = [ln for ln in lines if ln[:3].isdigit()]
    assert len(event_lines) == 3
    assert event_lines[0].startswith("001  REEL_A  V  C  ")
    assert "00:00:04:00 00:00:06:00" in event_lines[0]  # src 96..144 @24fps = 4s..6s
    assert "* FROM CLIP NAME: shot_01" in lines
    assert "002  REEL_A  V  C  " in text
    assert "003  REEL_D  A1  C  " in text


def test_edl_roundtrip_frame_accurate():
    tl = _timeline()
    text = export_cmx3600_edl(tl)
    parsed = parse_cmx3600_edl(text, fps_num=24, fps_den=1)
    assert parsed["title"] == "草地見面_EP01"
    assert parsed["drop_frame"] is False
    events = parsed["events"]
    assert [e["event"] for e in events] == [1, 2, 3]
    assert [e["reel"] for e in events] == ["REEL_A", "REEL_A", "REEL_D"]
    assert [e["track"] for e in events] == ["V", "V", "A1"]
    assert all(e["transition"] == "C" for e in events)
    assert [e["clip_name"] for e in events] == ["shot_01", "shot_02", "dialog_01"]
    # frame 精確往返
    assert events[0]["source_in_frames"] == 96 and events[0]["source_out_frames"] == 144
    assert events[0]["record_in_frames"] == 0 and events[0]["record_out_frames"] == 48
    assert events[1]["source_in_frames"] == 0 and events[1]["source_out_frames"] == 24
    assert events[1]["record_in_frames"] == 48 and events[1]["record_out_frames"] == 72
    assert events[2]["record_out_frames"] == 72
    # 事件区往返稳定（re-export→parse 恒等）
    re_export = export_edl_from_events(events)
    reparsed = parse_cmx3600_edl(re_export, fps_num=24, fps_den=1)
    assert reparsed["events"] == events


def test_edl_rejects_invalid():
    with pytest.raises(ExchangeError) as exc:
        parse_cmx3600_edl("TITLE: x\n\n", fps_num=24, fps_den=1)
    assert exc.value.code == "EDL_INVALID"  # 缺 FCM 行
    with pytest.raises(ExchangeError) as exc:
        parse_cmx3600_edl("not an edl\n", fps_num=24, fps_den=1)
    assert exc.value.code == "EDL_INVALID_EVENT"  # 非法事件行（先於 FCM 檢查擊發，如實）
    with pytest.raises(ExchangeError):
        parse_cmx3600_edl("FCM: NON-DROP FRAME\n\nxxx bad event line\n", fps_num=24, fps_den=1)
    with pytest.raises(ExchangeError):
        parse_cmx3600_edl("FCM: DROP FRAME\n\n001  A  V  C  00:00:00:00 00:00:01:00 00:00:00:00 00:00:01:00\n",
                          fps_num=24, fps_den=1)
    with pytest.raises(ExchangeError):
        parse_cmx3600_edl("FCM: NON-DROP FRAME\n\n001  A  V  C  00:00:01:00 00:00:00:00 00:00:00:00 00:00:01:00\n",
                          fps_num=24, fps_den=1)


def test_edl_drop_frame_rejected_even_with_zero_events():
    """K06-D（K06-C QA O2）：FCM: DROP FRAME 即使 0 事件也必須立即拒絕
    （原實作只在事件行擊發→0 事件靜默通過）。"""
    with pytest.raises(ExchangeError) as exc:
        parse_cmx3600_edl("FCM: DROP FRAME\n\n", fps_num=24, fps_den=1)
    assert exc.value.code == "EDL_DROP_FRAME_UNSUPPORTED"


def test_parse_cmx3600_edl_fps_mandatory():
    """K06-FIX-BRIDGE 條件 2：fps 必填、無預設（原預設 24 會讓 29.97 時間軸靜默錯算）。"""
    with pytest.raises(TypeError):
        parse_cmx3600_edl("FCM: NON-DROP FRAME\n\n")
    with pytest.raises(TypeError):
        parse_cmx3600_edl("FCM: NON-DROP FRAME\n\n", fps_num=24)  # 缺 fps_den 亦拒


def test_parse_cmx3600_edl_2997_timecode_frames():
    """K06-FIX-BRIDGE 條件 2：30000/1001 時 nominal_tc_fps=30；00:00:03:10 → 100 幀。"""
    edl = ("TITLE: t\nFCM: NON-DROP FRAME\n\n"
           "001  REEL_A  V  C  00:00:03:10 00:00:04:00 00:00:03:10 00:00:04:00\n")
    parsed = parse_cmx3600_edl(edl, fps_num=30000, fps_den=1001)
    e = parsed["events"][0]
    assert e["record_in_frames"] == 100 and e["record_out_frames"] == 120
    assert e["source_in_frames"] == 100 and e["source_out_frames"] == 120


def test_edl_export_rejects_unsafe_clip_name_injection():
    """K06-FIX-EDL-SANITIZE：clip name 含換行注入假事件行→export_cmx3600_edl 明確拒止。"""
    bad = _timeline()
    bad["tracks"][0]["clips"][0]["name"] = \
        "shot\n002  REEL_X  V  C  00:00:00:00 00:00:01:00 00:00:00:00 00:00:01:00"
    with pytest.raises(TimelineExchangeError) as exc:
        export_cmx3600_edl(bad)
    assert exc.value.code == "EDL_UNSAFE_TEXT"


def test_edl_export_rejects_unsafe_timeline_name():
    """K06-FIX-EDL-SANITIZE：timeline name 含 \\n／\\x00／\\r 明確拒止。"""
    for bad_name in ("x\nTITLE: evil", "x\x00y", "x\ry"):
        bad = _timeline()
        bad["name"] = bad_name
        with pytest.raises(TimelineExchangeError) as exc:
            export_cmx3600_edl(bad)
        assert exc.value.code == "EDL_UNSAFE_TEXT", f"name={bad_name!r}"


def test_edl_export_rejects_unsafe_source():
    """K06-FIX-EDL-SANITIZE：source 含空格/tab（EDL_INVALID_SOURCE）或換行（EDL_UNSAFE_TEXT）拒止。"""
    bad = _timeline()
    bad["tracks"][0]["clips"][0]["source"] = "my reel.mov"
    with pytest.raises(TimelineExchangeError) as exc:
        export_cmx3600_edl(bad)
    assert exc.value.code == "EDL_INVALID_SOURCE"
    bad2 = _timeline()
    bad2["tracks"][0]["clips"][0]["source"] = "reel\tA"
    with pytest.raises(TimelineExchangeError) as exc:
        export_cmx3600_edl(bad2)
    assert exc.value.code == "EDL_INVALID_SOURCE"
    bad3 = _timeline()
    bad3["tracks"][0]["clips"][0]["source"] = "reel\nX"
    with pytest.raises(TimelineExchangeError) as exc:
        export_cmx3600_edl(bad3)
    assert exc.value.code == "EDL_INVALID_SOURCE", "換行属 isspace→空白检查在前（工单 tab/空格示例）"
    bad4 = _timeline()
    bad4["tracks"][0]["clips"][0]["source"] = "reel\x00"
    with pytest.raises(TimelineExchangeError) as exc:
        export_cmx3600_edl(bad4)
    assert exc.value.code == "EDL_UNSAFE_TEXT", "非空白控制字元（\x00）由安全文字检查击发"


def test_edl_from_events_same_safety_checks():
    """K06-FIX-EDL-SANITIZE：export_edl_from_events 套用完全相同檢查（兩入口覆盖）＋合法回归。"""
    base_event = {"event": 1, "reel": "REEL_A", "track": "V", "transition": "C",
                  "source_in_tc": "00:00:00:00", "source_out_tc": "00:00:01:00",
                  "record_in_tc": "00:00:00:00", "record_out_tc": "00:00:01:00",
                  "clip_name": None}
    # clip_name 換行注入假事件→拒止
    inj = dict(base_event, clip_name="x\n002  REEL_X  V  C  00:00:00:00 00:00:01:00 00:00:00:00 00:00:01:00")
    with pytest.raises(TimelineExchangeError) as exc:
        export_edl_from_events([inj])
    assert exc.value.code == "EDL_UNSAFE_TEXT"
    # reel 含空白→拒止
    ws = dict(base_event, reel="my reel")
    with pytest.raises(TimelineExchangeError) as exc:
        export_edl_from_events([ws])
    assert exc.value.code == "EDL_INVALID_SOURCE"
    # TC 欄位含控制字元（手做事件）→拒止
    ctrl = dict(base_event, record_in_tc="00:00:00:00\x00")
    with pytest.raises(TimelineExchangeError) as exc:
        export_edl_from_events([ctrl])
    assert exc.value.code == "EDL_UNSAFE_TEXT"
    # 合法事件仍正常回匯（回归护栏）
    text = export_edl_from_events([base_event])
    assert text.startswith("FCM: NON-DROP FRAME\n")
    assert "001  REEL_A  V  C  " in text


def test_edl_from_events_type_strict_rejections():
    """K06-EDL-TYPE-STRICT C1：必填鍵缺/None/非 str/空字串全 fail-closed（不再 KeyError）。"""
    base = {"event": 1, "reel": "REEL_A", "track": "V", "transition": "C",
            "source_in_tc": "00:00:00:00", "source_out_tc": "00:00:01:00",
            "record_in_tc": "00:00:00:00", "record_out_tc": "00:00:01:00",
            "clip_name": None}
    # reel=None / reel="" / 缺 reel → EDL_INVALID_SOURCE
    for bad_reel in (None, ""):
        with pytest.raises(TimelineExchangeError) as exc:
            export_edl_from_events([dict(base, reel=bad_reel)])
        assert exc.value.code == "EDL_INVALID_SOURCE", f"reel={bad_reel!r}"
    no_reel = {k: v for k, v in base.items() if k != "reel"}
    with pytest.raises(TimelineExchangeError) as exc:
        export_edl_from_events([no_reel])
    assert exc.value.code == "EDL_INVALID_SOURCE", "缺 reel 鍵"
    # track=None / transition="" / 缺 source_in_tc → EDL_INVALID_EVENT
    with pytest.raises(TimelineExchangeError) as exc:
        export_edl_from_events([dict(base, track=None)])
    assert exc.value.code == "EDL_INVALID_EVENT", "track=None"
    with pytest.raises(TimelineExchangeError) as exc:
        export_edl_from_events([dict(base, transition="")])
    assert exc.value.code == "EDL_INVALID_EVENT", "transition 空字串"
    no_tc = {k: v for k, v in base.items() if k != "source_in_tc"}
    with pytest.raises(TimelineExchangeError) as exc:
        export_edl_from_events([no_tc])
    assert exc.value.code == "EDL_INVALID_EVENT", "缺 source_in_tc 鍵"
    # record_out_tc=None → EDL_INVALID_EVENT
    with pytest.raises(TimelineExchangeError) as exc:
        export_edl_from_events([dict(base, record_out_tc=None)])
    assert exc.value.code == "EDL_INVALID_EVENT"
    # event 非 dict → EDL_INVALID_EVENT（不再 KeyError/TypeError）
    with pytest.raises(TimelineExchangeError) as exc:
        export_edl_from_events(["not an event"])
    assert exc.value.code == "EDL_INVALID_EVENT"
    with pytest.raises(TimelineExchangeError) as exc:
        export_edl_from_events([None])
    assert exc.value.code == "EDL_INVALID_EVENT"
    # 事件編號缺 → EDL_INVALID_EVENT
    no_ev = {k: v for k, v in base.items() if k != "event"}
    with pytest.raises(TimelineExchangeError) as exc:
        export_edl_from_events([no_ev])
    assert exc.value.code == "EDL_INVALID_EVENT"


def test_edl_from_events_non_str_objects_fail_closed():
    """K06-EDL-TYPE-STRICT C2：自訂 __str__ 含注入內容的非字串物件→fail-closed（永不進 EDL 行）。"""
    class EvilStr:
        def __str__(self):
            return "\n002  REEL_X  V  C  00:00:00:00 00:00:01:00 00:00:00:00 00:00:01:00"

        def __repr__(self):
            return "<EvilStr>"

    base = {"event": 1, "reel": "REEL_A", "track": "V", "transition": "C",
            "source_in_tc": "00:00:00:00", "source_out_tc": "00:00:01:00",
            "record_in_tc": "00:00:00:00", "record_out_tc": "00:00:01:00",
            "clip_name": None}
    with pytest.raises(TimelineExchangeError) as exc:
        export_edl_from_events([dict(base, clip_name=EvilStr())])
    assert exc.value.code == "EDL_UNSAFE_TEXT", "clip_name 非字串"
    with pytest.raises(TimelineExchangeError) as exc:
        export_edl_from_events([dict(base, track=EvilStr())])
    assert exc.value.code == "EDL_INVALID_EVENT", "track 非字串"
    with pytest.raises(TimelineExchangeError) as exc:
        export_edl_from_events([dict(base, reel=EvilStr())])
    assert exc.value.code == "EDL_INVALID_SOURCE", "reel 非字串"


def test_edl_from_events_title_parameter():
    """K06-EDL-TYPE-STRICT：title 選填——預設不含 TITLE（原行為）；非 str/含換行→EDL_UNSAFE_TEXT；合法→含 TITLE 行。"""
    base = {"event": 1, "reel": "REEL_A", "track": "V", "transition": "C",
            "source_in_tc": "00:00:00:00", "source_out_tc": "00:00:01:00",
            "record_in_tc": "00:00:00:00", "record_out_tc": "00:00:01:00",
            "clip_name": None}
    assert export_edl_from_events([base]).startswith("FCM: NON-DROP FRAME\n"), "預設不含 TITLE（原設計）"
    for bad in (123, "a\nb", ["x"]):
        with pytest.raises(TimelineExchangeError) as exc:
            export_edl_from_events([base], title=bad)
        assert exc.value.code == "EDL_UNSAFE_TEXT", f"title={bad!r}"
    assert export_edl_from_events([base], title="My Reel").startswith("TITLE: My Reel\nFCM: NON-DROP FRAME\n")


def test_edl_export_validation_fail_closed():
    bad = _timeline()
    bad["tracks"][0]["clips"][0]["duration_frames"] = 0
    with pytest.raises(ExchangeError):
        export_cmx3600_edl(bad)
    with pytest.raises(ExchangeError):
        export_cmx3600_edl({"name": "x", "timebase": {"fps_num": 0}, "tracks": []})


# ============================================================ OTIO JSON

def test_otio_export_structure():
    text = export_otio_json(_timeline())
    payload = json.loads(text)
    assert payload["timeline"]["schema"] == "Timeline.1"
    stack = payload["timeline"]["stacks"][0]
    assert stack["schema"] == "Stack.1"
    track = stack["tracks"][0]
    assert track["schema"] == "Track.1" and track["kind"] == "Video" and track["locked"] is False
    clip = track["clips"][0]
    assert clip["schema"] == "Clip.2"
    assert clip["source_range"]["start_time"]["schema"] == "RationalTime.1"
    assert clip["source_range"]["start_time"]["value"] == 96.0
    assert clip["source_range"]["start_time"]["rate"] == 24.0
    assert stack["tracks"][1]["locked"] is True, "locked 状态在 OTIO-flavored JSON 保留"


def test_otio_roundtrip():
    tl = _timeline()
    text = export_otio_json(tl)
    back = parse_otio_json(text)
    assert back["name"] == tl["name"]
    assert back["timebase"] == tl["timebase"]
    assert len(back["tracks"]) == 2
    assert back["tracks"][0]["track_id"] == "v1" and back["tracks"][0]["name"] == "主畫面"
    assert back["tracks"][1]["locked"] is True
    clips = back["tracks"][0]["clips"]
    assert [c["clip_id"] for c in clips] == ["c1", "c2"]
    assert clips[0]["source_in_frame"] == 96 and clips[0]["duration_frames"] == 48
    assert clips[0]["start_frame"] == 0 and clips[0]["source"] == "REEL_A" and clips[0]["name"] == "shot_01"
    # 二次往返稳定
    assert parse_otio_json(export_otio_json(back)) == back


def test_otio_parse_rejects_invalid():
    with pytest.raises(ExchangeError):
        parse_otio_json("{not json")
    with pytest.raises(ExchangeError):
        parse_otio_json(json.dumps({"timeline": {"schema": "WRONG"}}))
    with pytest.raises(ExchangeError):
        parse_otio_json(json.dumps({"timeline": {"schema": "Timeline.1", "name": "x",
                                                 "global_start_time": {"schema": "RationalTime.1", "value": 0, "rate": 24},
                                                 "stacks": []}}))


def test_otio_pull_down_rate_roundtrip():
    tl = _timeline()
    tl["timebase"] = {"fps_num": 24000, "fps_den": 1001}
    back = parse_otio_json(export_otio_json(tl))
    assert back["timebase"] == {"fps_num": 24000, "fps_den": 1001}, "23.976 pull-down rate 还原"


def test_rate_to_fraction_5994_and_otio_roundtrip():
    """K06-FIX-BRIDGE 條件 2：59.94 → (60000,1001)；OTIO 往返 timebase 不漂移。
    （容差 1e-4：|59.94−60000/1001|≈6e-5，原 1e-6 不可達字面 59.94——如實揭露。）"""
    assert _rate_to_fraction(59.94) == (60000, 1001)
    tl = _timeline()
    tl["timebase"] = {"fps_num": 60000, "fps_den": 1001}
    back = parse_otio_json(export_otio_json(tl))
    assert back["timebase"] == {"fps_num": 60000, "fps_den": 1001}, "59.94 不漂移成 59940/1000"


# ============================================================ 誠實相容報告

def test_compatibility_report_honest():
    report = build_exchange_compatibility_report(_timeline())
    assert report["lossless_interop_claimed"] is False, "嚴禁宣稱無損互通"
    cannot = " ".join(report["cannot_preserve_native_effects"])
    for required in ("volume automation", "auto-ducking", "非標準轉場", "color grading", "locked"):
        assert required in cannot, f"必列不可保留项缺：{required}"
    can = " ".join(report["can_preserve"])
    for required in ("clips", "in/out frames", "timebase", "track name"):
        assert required in can, f"可保留项缺：{required}"
    unverified = " ".join(report["unverified"])
    assert "opentimelineio" in unverified and "NLE" in unverified
    assert report["per_format"]["cmx3600_edl"]["lost"], "EDL lost 清单非空"
    assert report["generated_for"] == "草地見面_EP01"


def test_compatibility_report_invalid_timeline_still_honest():
    report = build_exchange_compatibility_report({"name": ""})  # 非法 timeline
    assert report["lossless_interop_claimed"] is False
    assert report["generated_for"] is None
