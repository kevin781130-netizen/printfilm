"""K06-C｜時間軸交換層：CMX 3600 EDL＋OTIO-compatible JSON 匯出／解析＋誠實相容性報告。

工單 FILMPRINT-K06-C-EDL-EXCHANGE-R3（R2/L2；止損改派自逾時 #W1009）。
**純 Python 標準庫、零新第三方依賴**（opentimelineio 不允许、未引入）。
**嚴禁宣稱無損互通無證據**：``build_exchange_compatibility_report`` 誠實列舉可保留欄位與
無法保留之原生效果；真 opentimelineio round-trip 與真 NLE（Premiere/Resolve/Avid）匯入
皆 **UNVERIFIED**（列於報告 unverified，不以自測冒充）。

與 K06-A ``timeline_engine``／K06-B ``audio_post_engine`` **零耦合**（不 import、純 dict 進出；
二檔為禁改檔，本層未引用）。``ffmpeg_plan_compiler.py`` 為真 ffmpeg 編譯/渲染層（唯讀確認、
未修改）——本交換層只產/解析交換 metadata，不做渲染。

timeline_dict schema（詳見 docs/knife06_timeline/OTIO_EDL_COMPAT_SPEC.md）::

    {
      "name": str,
      "timebase": {"fps_num": int, "fps_den": int},
      "tracks": [{"track_id": str, "kind": "video"|"audio", "name": str, "locked": bool,
                  "clips": [{"clip_id": str, "source": str, "name": str,
                             "start_frame": int, "duration_frames": int,
                             "source_in_frame": int, "source_out_frame": int|None}]}]
    }

EDL：CMX 3600、**non-drop-frame（NDF）**；drop-frame 未實作（誠實列為限制）。
EDL 無 fps metadata → ``parse_cmx3600_edl`` 須呼叫端提供 timebase（預設 24/1，如實記載）。
OTIO JSON：OTIO-schema-flavored（Timeline.1／Stack.1／Track.1／Clip.2／RationalTime.1），
純 Python 產出；**未對真 opentimelineio 驗證**（相容報告如實標記）。
"""
from __future__ import annotations

import json
import math
import re
from typing import Any, Dict, List, Mapping, Optional

EXCHANGE_SCHEMA_VERSION = 1

_TRACK_KINDS = ("video", "audio")

_EVENT_LINE_RE = re.compile(
    r"^(\d{3})\s+(\S+)\s+(\S+)\s+(\S+)\s+"
    r"(\d{2,}:\d{2}:\d{2}:\d{2})\s+(\d{2,}:\d{2}:\d{2}:\d{2})\s+"
    r"(\d{2,}:\d{2}:\d{2}:\d{2})\s+(\d{2,}:\d{2}:\d{2}:\d{2})\s*$")
_TC_RE = re.compile(r"^(\d{2,}):(\d{2}):(\d{2}):(\d{2})$")
_CLIP_NAME_RE = re.compile(r"^\*\s*FROM CLIP NAME:\s*(.*)$")


class ExchangeError(ValueError):
    """交換層操作失敗；``code`` 為穩定錯誤碼（EDL_*/OTIO_*/TIMELINE_*）。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


class TimelineExchangeError(ExchangeError):
    """Timeline → 交換層橋接失敗（K06-FIX-BRIDGE 條件 1）；``code`` 為穩定錯誤碼
    （如 EXCHANGE_MISSING_SOURCE）。繼承 ExchangeError，向後相容既有 except。"""


def _require_int(value: Any, what: str, code: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ExchangeError(code, f"{what} 必須是整數（得到 {type(value).__name__}）")
    return value


def _validate_timeline_dict(timeline: Any) -> Dict[str, Any]:
    """輸入驗證（fail-closed）；回傳规范化結構。"""
    if not isinstance(timeline, dict):
        raise ExchangeError("TIMELINE_INVALID", f"timeline 必須是 dict（得到 {type(timeline).__name__}）")
    name = timeline.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ExchangeError("TIMELINE_INVALID", "name 必須是非空字串")
    timebase = timeline.get("timebase")
    if not isinstance(timebase, dict):
        raise ExchangeError("TIMELINE_INVALID", "timebase 必須是 {fps_num, fps_den}")
    fps_num = _require_int(timebase.get("fps_num"), "fps_num", "TIMELINE_INVALID_TIMEBASE")
    fps_den = _require_int(timebase.get("fps_den", 1), "fps_den", "TIMELINE_INVALID_TIMEBASE")
    if fps_num <= 0 or fps_den <= 0:
        raise ExchangeError("TIMELINE_INVALID_TIMEBASE", f"fps 必須為正有理數（得到 {fps_num}/{fps_den}）")
    tracks_raw = timeline.get("tracks")
    if not isinstance(tracks_raw, list) or not tracks_raw:
        raise ExchangeError("TIMELINE_INVALID", "tracks 必須是非空列表")
    track_ids: set = set()
    clip_ids: set = set()
    tracks: List[Dict[str, Any]] = []
    for track in tracks_raw:
        if not isinstance(track, dict):
            raise ExchangeError("TIMELINE_INVALID", "track 必須是 dict")
        track_id = track.get("track_id")
        if not isinstance(track_id, str) or not track_id.strip():
            raise ExchangeError("TIMELINE_INVALID", "track_id 必須是非空字串")
        if track_id in track_ids:
            raise ExchangeError("TIMELINE_INVALID", f"track_id {track_id!r} 重复")
        track_ids.add(track_id)
        kind = track.get("kind")
        if kind not in _TRACK_KINDS:
            raise ExchangeError("TIMELINE_INVALID", f"track.kind 必須是 {_TRACK_KINDS}（得到 {kind!r}）")
        tname = track.get("name")
        if not isinstance(tname, str):
            raise ExchangeError("TIMELINE_INVALID", "track.name 必須是字串")
        # K06-FIX-BRIDGE 條件 1：track_type（引擎原軌型 video/dialogue/music/sfx/subtitle）
        # 為選填欄位——存在時必須是字串；驗證後完整保留（OTIO metadata 承載、parse 還原）。
        track_type = track.get("track_type")
        if track_type is not None and not isinstance(track_type, str):
            raise ExchangeError("TIMELINE_INVALID", f"track.track_type 必須是字串或 None（得到 {track_type!r}）")
        locked = bool(track.get("locked", False))
        clips_raw = track.get("clips")
        if not isinstance(clips_raw, list):
            raise ExchangeError("TIMELINE_INVALID", f"track {track_id!r} clips 必須是列表")
        clips: List[Dict[str, Any]] = []
        for clip in clips_raw:
            if not isinstance(clip, dict):
                raise ExchangeError("TIMELINE_INVALID", "clip 必須是 dict")
            clip_id = clip.get("clip_id")
            if not isinstance(clip_id, str) or not clip_id.strip():
                raise ExchangeError("TIMELINE_INVALID", "clip_id 必須是非空字串")
            if clip_id in clip_ids:
                raise ExchangeError("TIMELINE_INVALID", f"clip_id {clip_id!r} 重复")
            clip_ids.add(clip_id)
            source = clip.get("source")
            if not isinstance(source, str) or not source.strip():
                raise ExchangeError("TIMELINE_INVALID", f"clip {clip_id!r} source（reel）必須是非空字串")
            cname = clip.get("name", "")
            if not isinstance(cname, str):
                raise ExchangeError("TIMELINE_INVALID", f"clip {clip_id!r} name 必須是字串")
            start = _require_int(clip.get("start_frame"), f"clip {clip_id!r} start_frame", "TIMELINE_INVALID_CLIP")
            duration = _require_int(clip.get("duration_frames"), f"clip {clip_id!r} duration_frames",
                                    "TIMELINE_INVALID_CLIP")
            if start < 0:
                raise ExchangeError("TIMELINE_INVALID_CLIP", f"clip {clip_id!r} start_frame 不可為負")
            if duration <= 0:
                raise ExchangeError("TIMELINE_INVALID_CLIP", f"clip {clip_id!r} duration_frames 必須 > 0")
            src_in = _require_int(clip.get("source_in_frame", 0), f"clip {clip_id!r} source_in_frame",
                                  "TIMELINE_INVALID_CLIP")
            if src_in < 0:
                raise ExchangeError("TIMELINE_INVALID_CLIP", f"clip {clip_id!r} source_in_frame 不可為負")
            src_out = clip.get("source_out_frame")
            if src_out is not None:
                src_out = _require_int(src_out, f"clip {clip_id!r} source_out_frame", "TIMELINE_INVALID_CLIP")
                if src_out <= src_in:
                    raise ExchangeError("TIMELINE_INVALID_CLIP",
                                        f"clip {clip_id!r} source_out_frame 必須 > source_in_frame")
            clips.append({"clip_id": clip_id, "source": source, "name": cname,
                          "start_frame": start, "duration_frames": duration,
                          "source_in_frame": src_in, "source_out_frame": src_out})
        tracks.append({"track_id": track_id, "kind": kind, "name": tname, "locked": locked,
                       "track_type": track_type, "clips": clips})
    return {"name": name.strip(), "timebase": {"fps_num": fps_num, "fps_den": fps_den}, "tracks": tracks}


def timeline_to_exchange_dict(timeline: Any, sources: Mapping[str, str]) -> Dict[str, Any]:
    """產品級橋（K06-FIX-BRIDGE 條件 1）：timeline_engine.Timeline → 交換層 timeline_dict。

    - **Fail-closed**：每個 clip 必须在 ``sources``（Mapping[clip_id, reel]）中有**非空白**
      source，否則 raise ``TimelineExchangeError(code="EXCHANGE_MISSING_SOURCE")``；
      **不得預設假 reel**（如 REEL_A）。
    - 輸出＝OTIO_EDL_COMPAT_SPEC §1 schema ＋ ``track_type``（引擎原軌型完整帶入；
      EDL 用 ``kind``：video→"video"、其餘→"audio"）。
    - 引擎 ``Track`` 無 name 欄位→track name 以 ``track_id`` 充（如實；引擎擴充 name 後可改）。
    - **零耦合**：不 import timeline_engine（duck typing：name/timebase/tracks()/clips()）。
    """
    if not hasattr(sources, "get"):
        raise TimelineExchangeError("EXCHANGE_MISSING_SOURCE",
                                    f"sources 必須是 Mapping[clip_id, reel]（得到 {type(sources).__name__}）")
    name = getattr(timeline, "name", None)
    if not isinstance(name, str) or not name.strip():
        raise TimelineExchangeError("TIMELINE_INVALID", "timeline.name 必須是非空字串")
    tb = getattr(timeline, "timebase", None)
    if tb is None or not hasattr(tb, "fps_num") or not hasattr(tb, "fps_den"):
        raise TimelineExchangeError("TIMELINE_INVALID", "timeline.timebase 必須有 fps_num/fps_den")
    tracks_out: List[Dict[str, Any]] = []
    for t in timeline.tracks():
        kind = "video" if t.track_type == "video" else "audio"
        clips_out: List[Dict[str, Any]] = []
        for c in timeline.clips(t.track_id):
            src = sources.get(c.clip_id)
            if not isinstance(src, str) or not src.strip():
                raise TimelineExchangeError(
                    "EXCHANGE_MISSING_SOURCE",
                    f"clip {c.clip_id!r} 在 sources 中無非空白 source（fail-closed；不得預設假 reel）")
            clips_out.append({
                "clip_id": c.clip_id, "source": src.strip(), "name": c.name,
                "start_frame": c.start_frame, "duration_frames": c.duration_frames,
                "source_in_frame": c.source_in_frame, "source_out_frame": c.source_out_frame,
            })
        tracks_out.append({"track_id": t.track_id, "kind": kind, "name": t.track_id,
                           "locked": bool(t.locked), "track_type": t.track_type, "clips": clips_out})
    return {"name": name.strip(),
            "timebase": {"fps_num": int(tb.fps_num), "fps_den": int(tb.fps_den)},
            "tracks": tracks_out}


# ---------------------------------------------------------------------------
# SMPTE timecode（NDF；與 K06-A Timebase 同慣例：nominal_tc_fps = floor(fps+1/2)）
# ---------------------------------------------------------------------------


def _nominal_tc_fps(fps_num: int, fps_den: int) -> int:
    """nominal_tc_fps = floor(fps + 1/2)（與 K06-A Timebase 同慣例；24000/1001→24）。"""
    return int(fps_num / fps_den + 0.5)


def frames_to_smpte(frames: int, fps_num: int, fps_den: int = 1) -> str:
    """整數 frame → ``HH:MM:SS:FF``（NDF；小時欄不進位）。"""
    f = _require_int(frames, "frames", "EDL_INVALID_FRAME")
    if f < 0:
        raise ExchangeError("EDL_INVALID_FRAME", f"frames 不可為負（得到 {frames}）")
    tc = _nominal_tc_fps(fps_num, fps_den)
    ff = f % tc
    total_seconds = f // tc
    return f"{total_seconds // 3600:02d}:{(total_seconds // 60) % 60:02d}:{total_seconds % 60:02d}:{ff:02d}"


def smpte_to_frames(timecode: str, fps_num: int, fps_den: int = 1) -> int:
    """``HH:MM:SS:FF`` → 整數 frame（精確反函式；FF 須 < nominal_tc_fps）。"""
    if not isinstance(timecode, str):
        raise ExchangeError("EDL_INVALID_TIMECODE", f"timecode 必須是字串（得到 {timecode!r}）")
    m = _TC_RE.fullmatch(timecode.strip())
    if not m:
        raise ExchangeError("EDL_INVALID_TIMECODE", f"timecode 格式非法：{timecode!r}")
    hh, mm, ss, ff = (int(g) for g in m.groups())
    tc = _nominal_tc_fps(fps_num, fps_den)
    if mm > 59 or ss > 59 or ff >= tc:
        raise ExchangeError("EDL_INVALID_TIMECODE",
                            f"timecode 欄位超range（mm/ss≤59、ff<{tc}；得到 {timecode!r}）")
    return (hh * 3600 + mm * 60 + ss) * tc + ff


# ---------------------------------------------------------------------------
# CMX 3600 EDL
# ---------------------------------------------------------------------------


def _check_edl_safe_text(value: Any, field: str) -> None:
    """EDL 匯出文字欄位安全驗證（K06-FIX-EDL-SANITIZE；fail-closed、不靜默改寫）。

    拒絕換行（\\r、\\n）與任何 ASCII 控制字元（ord<32 或 ord==127）——
    clip/timeline name 含換行可在 EDL 文字中注入假事件行。
    """
    if not isinstance(value, str):
        return
    for ch in value:
        o = ord(ch)
        if o < 32 or o == 127:
            raise TimelineExchangeError(
                "EDL_UNSAFE_TEXT",
                f"{field} 含換行/控制字元（ord={o}）；拒絕 EDL 匯出（不靜默改寫）")


def _check_edl_source(source: Any, field: str) -> None:
    """source（reel／媒體參照）另拒絕任何空白字元——EDL 事件行欄位以空白分隔，
    含空格（如 'my reel.mov'）或 tab 的 source 會造成匯出後自己 parse 不回。"""
    if not isinstance(source, str):
        return
    if any(ch.isspace() for ch in source):
        raise TimelineExchangeError(
            "EDL_INVALID_SOURCE",
            f"{field} source 含空白字元；拒絕 EDL 匯出（事件行欄位以空白分隔）")


def _check_event_line_safety(event: Any, index: int) -> None:
    """export_edl_from_events 用：事件逐欄嚴格型別/空值/安全檢查（K06-EDL-TYPE-STRICT C1+C2；fail-closed）。

    - event 必須是 dict → 否則 EDL_INVALID_EVENT（不再靠下游 KeyError）；
    - 必填鍵＝寫入 EDL 行的 7 欄位：reel／track／transition／source_in_tc／source_out_tc／
      record_in_tc／record_out_tc（工單簡寫 source_in 等即 parse_cmx3600_edl 產出的 _tc 實名欄位）：
      缺鍵／None／非 str／空字串一律拒止——reel 空/None/非 str → EDL_INVALID_SOURCE，
      其餘 → EDL_INVALID_EVENT；
    - 可選 clip_name：非 None 時必須為 str（自訂 __str__ 的非字串物件不過 isinstance、
      永不進 f-string）→ 否則 EDL_UNSAFE_TEXT；安全字元檢查照舊；
    - 事件編號 'event'：缺／非整數 → EDL_INVALID_EVENT。
    """
    label = f"event[{index}]"
    if not isinstance(event, dict):
        raise TimelineExchangeError("EDL_INVALID_EVENT",
                                    f"{label} 必須是 dict（得到 {type(event).__name__}）")
    ev_no = event.get("event", "<缺>")
    if "event" not in event or isinstance(ev_no, bool) or not isinstance(ev_no, int):
        raise TimelineExchangeError("EDL_INVALID_EVENT",
                                    f"{label} event 編號必須是整數（得到 {type(ev_no).__name__}）")
    # reel：缺/None/非 str/空 → EDL_INVALID_SOURCE；空白检查在前（同 export_cmx3600_edl 顺序）
    if "reel" not in event:
        raise TimelineExchangeError("EDL_INVALID_SOURCE", f"{label} 缺必填鍵 reel")
    reel = event["reel"]
    if reel is None or not isinstance(reel, str) or reel == "":
        raise TimelineExchangeError("EDL_INVALID_SOURCE",
                                    f"{label} reel 必須是非空字串（得到 {type(reel).__name__}）")
    _check_edl_source(reel, label)
    _check_edl_safe_text(reel, f"{label} reel")
    # 其餘行內欄位：缺/None/非 str/空 → EDL_INVALID_EVENT
    for fld in ("track", "transition", "source_in_tc", "source_out_tc",
                "record_in_tc", "record_out_tc"):
        if fld not in event:
            raise TimelineExchangeError("EDL_INVALID_EVENT", f"{label} 缺必填鍵 {fld}")
        v = event[fld]
        if v is None or not isinstance(v, str) or v == "":
            raise TimelineExchangeError("EDL_INVALID_EVENT",
                                        f"{label} {fld} 必須是非空字串（得到 {type(v).__name__}）")
        _check_edl_safe_text(v, f"{label} {fld}")
    # 可選 clip_name：非 None 必須為 str（非字串物件含自訂 __str__ 一律拒止）
    if event.get("clip_name") is not None:
        cn = event["clip_name"]
        if not isinstance(cn, str):
            raise TimelineExchangeError("EDL_UNSAFE_TEXT",
                                        f"{label} clip_name 必須是 str 或 None（得到 {type(cn).__name__}；"
                                        f"自訂 __str__ 非字串物件不進 EDL 行）")
        _check_edl_safe_text(cn, f"{label} clip_name")


def _track_column(kind: str, index: int, total_video: int) -> str:
    """CMX 軌道欄：video→V（單軌）/V2…；audio→A1/A2…（依序）。"""
    if kind == "audio":
        return f"A{index}"
    return "V" if total_video == 1 else f"V{index}"


def export_cmx3600_edl(timeline: Dict[str, Any]) -> str:
    """CMX 3600 EDL（NDF）匯出。事件編號跨軌连续（001…）；transition 一律 ``C``（cut）。

    無法承載之原生效果（automation/ducking/locking/轉場特效/調色…）見相容報告——本函式静默丢弃。
    """
    tl = _validate_timeline_dict(timeline)
    # K06-FIX-EDL-SANITIZE：匯出前嚴格驗證（fail-closed、不靜默改寫）
    _check_edl_safe_text(tl["name"], "timeline name")
    for _t in tl["tracks"]:
        for _c in _t["clips"]:
            _check_edl_safe_text(_c["name"], f"clip {_c['clip_id']} name")
            # source：空白检查在前（工单明示 tab/空格→EDL_INVALID_SOURCE；\n 亦属 isspace）；
            # 非空白控制字元（如 \x00/\x7f）再由安全文字检查击发 EDL_UNSAFE_TEXT。
            _check_edl_source(_c["source"], f"clip {_c['clip_id']}")
            _check_edl_safe_text(_c["source"], f"clip {_c['clip_id']} source")
    fps_num, fps_den = tl["timebase"]["fps_num"], tl["timebase"]["fps_den"]
    video_total = sum(1 for t in tl["tracks"] if t["kind"] == "video")
    lines: List[str] = [f"TITLE: {tl['name']}", "FCM: NON-DROP FRAME", ""]
    video_index = audio_index = 0
    event_no = 0
    for track in tl["tracks"]:
        if track["kind"] == "video":
            video_index += 1
            column = _track_column("video", video_index, video_total)
        else:
            audio_index += 1
            column = _track_column("audio", audio_index, video_total)
        for clip in track["clips"]:
            event_no += 1
            src_in = clip["source_in_frame"]
            src_out = clip["source_out_frame"] if clip["source_out_frame"] is not None \
                else src_in + clip["duration_frames"]
            rec_in = clip["start_frame"]
            rec_out = rec_in + clip["duration_frames"]
            lines.append(
                f"{event_no:03d}  {clip['source']}  {column}  C  "
                f"{frames_to_smpte(src_in, fps_num, fps_den)} {frames_to_smpte(src_out, fps_num, fps_den)} "
                f"{frames_to_smpte(rec_in, fps_num, fps_den)} {frames_to_smpte(rec_out, fps_num, fps_den)}")
            if clip["name"]:
                lines.append(f"* FROM CLIP NAME: {clip['name']}")
    if event_no == 0:
        raise ExchangeError("EDL_NO_EVENTS", "timeline 沒有任何 clip，無法產出 EDL 事件")
    return "\n".join(lines) + "\n"


def parse_cmx3600_edl(text: str, *, fps_num: int, fps_den: int) -> Dict[str, Any]:
    """解析 CMX 3600 EDL（NDF）。**EDL 無 fps metadata**→呼叫端**必須**提供 timebase
    （K06-FIX-BRIDGE 條件 2：fps 改必填、無預設值——預設 24 曾造成 29.97 時間軸靜默錯算；
    不傳 fps → TypeError）。

    回傳：``{"title", "drop_frame": False, "timebase", "events": [...]}``；每事件含 TC 字串＋
    換算 frames＋clip_name（``* FROM CLIP NAME`` 注释）。FCM 非 NON-DROP FRAME → 拒止
    （EDL_DROP_FRAME_UNSUPPORTED，drop-frame 未實作）。
    """
    if not isinstance(text, str):
        raise ExchangeError("EDL_INVALID", f"text 必須是字串（得到 {type(text).__name__}）")
    if fps_num <= 0 or fps_den <= 0:
        raise ExchangeError("EDL_INVALID_TIMEBASE", f"fps 必須為正有理數（得到 {fps_num}/{fps_den}）")
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")
    title: Optional[str] = None
    saw_fcm = False
    drop_frame = False
    events: List[Dict[str, Any]] = []
    pending_name: Optional[str] = None
    header_done = False
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        if not header_done:
            if stripped.upper().startswith("TITLE:"):
                title = stripped[len("TITLE:"):].strip() or None
                continue
            if stripped.upper().startswith("FCM:"):
                saw_fcm = True
                if "DROP" in stripped.upper() and "NON-DROP" not in stripped.upper():
                    # K06-D 修（K06-C QA O2）：FCM 宣告 drop-frame 立即拒絕——
                    # 0 事件亦拒（原本只在事件行擊發，0 事件會靜默通過）。
                    raise ExchangeError("EDL_DROP_FRAME_UNSUPPORTED",
                                        "FCM 宣告 drop-frame；本交換層僅實作 non-drop-frame"
                                        "（如實限制；0 事件亦拒）")
                continue
            header_done = True  # 第一行非 header → 開始事件區
        if stripped.startswith("*"):
            m = _CLIP_NAME_RE.fullmatch(stripped)
            if m and events:
                events[-1]["clip_name"] = m.group(1).strip() or None
            continue
        m = _EVENT_LINE_RE.fullmatch(stripped)
        if not m:
            raise ExchangeError("EDL_INVALID_EVENT", f"事件行格式非法：{stripped!r}")
        # （K06-D：drop-frame 已於 FCM 行立即拒絕，此處原 dead-code raise 已移除）
        event = {"event": int(m.group(1)), "reel": m.group(2), "track": m.group(3),
                 "transition": m.group(4),
                 "source_in_tc": m.group(5), "source_out_tc": m.group(6),
                 "record_in_tc": m.group(7), "record_out_tc": m.group(8),
                 "clip_name": None}
        event["source_in_frames"] = smpte_to_frames(event["source_in_tc"], fps_num, fps_den)
        event["source_out_frames"] = smpte_to_frames(event["source_out_tc"], fps_num, fps_den)
        event["record_in_frames"] = smpte_to_frames(event["record_in_tc"], fps_num, fps_den)
        event["record_out_frames"] = smpte_to_frames(event["record_out_tc"], fps_num, fps_den)
        if event["source_out_frames"] <= event["source_in_frames"]:
            raise ExchangeError("EDL_INVALID_EVENT",
                                f"事件 {event['event']:03d} source out <= source in")
        if event["record_out_frames"] <= event["record_in_frames"]:
            raise ExchangeError("EDL_INVALID_EVENT",
                                f"事件 {event['event']:03d} record out <= record in")
        events.append(event)
    if not saw_fcm:
        raise ExchangeError("EDL_INVALID", "缺 FCM 行（CMX 3600 必要）")
    return {"title": title, "drop_frame": drop_frame,
            "timebase": {"fps_num": fps_num, "fps_den": fps_den}, "events": events}


def export_edl_from_events(events: List[Dict[str, Any]], title: Optional[str] = None) -> str:
    """由 ``parse_cmx3600_edl`` 的事件列表回匯 EDL 文字（往返一致性用；NDF、transition 保留）。

    K06-FIX-EDL-SANITIZE＋K06-EDL-TYPE-STRICT：與 ``export_cmx3600_edl`` 同級安全檢查——
    所有寫入 EDL 行的事件欄位必須為**非空字串**（缺鍵/None/非 str/空字串→EDL_INVALID_EVENT；
    reel 空/None/非 str→EDL_INVALID_SOURCE、另拒绝空白），换行/控制字元→EDL_UNSAFE_TEXT；
    非 str 物件（含自訂 __str__）不過 isinstance 檢查、永不進 f-string（C2）。
    （QA C3 措辭修正：字串欄位；空/None/非字串一律拒絕——不再絕對化宣稱。）

    ``title`` 參數（選填，K06-EDL-TYPE-STRICT 新增）：非 None 時必須為 str 且安全字元
    （否則 EDL_UNSAFE_TEXT）；合法時寫入 TITLE 行。**預設 None 不含 TITLE 行**
    （保持「re-export 不含 TITLE」原設計；如實揭露：此為新 opt-in 能力）。
    """
    if title is not None:
        if not isinstance(title, str):
            raise TimelineExchangeError("EDL_UNSAFE_TEXT",
                                        f"title 必須是 str 或 None（得到 {type(title).__name__}）")
        _check_edl_safe_text(title, "title")
    lines: List[str] = []
    if title is not None:
        lines.append(f"TITLE: {title}")
    lines += ["FCM: NON-DROP FRAME", ""]
    for _idx, event in enumerate(events):
        _check_event_line_safety(event, _idx)
        lines.append(
            f"{int(event['event']):03d}  {event['reel']}  {event['track']}  {event['transition']}  "
            f"{event['source_in_tc']} {event['source_out_tc']} {event['record_in_tc']} {event['record_out_tc']}")
        if event.get("clip_name"):
            lines.append(f"* FROM CLIP NAME: {event['clip_name']}")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# OTIO-compatible JSON（純 Python；未對真 opentimelineio 驗證——如實）
# ---------------------------------------------------------------------------


def export_otio_json(timeline: Dict[str, Any]) -> str:
    """OTIO-schema-flavored JSON（Timeline.1／Stack.1／Track.1／Clip.2／RationalTime.1）。

    RationalTime：``{"schema": "RationalTime.1", "value": <frame 數 float>, "rate": <fps float>}``
    ——frame-accurate（value 為整數 frame 的 float 表示）。純 Python 產出；**真 opentimelineio
    round-trip UNVERIFIED**（不允许第三方套件），相容報告如實標記。
    """
    tl = _validate_timeline_dict(timeline)
    fps = tl["timebase"]["fps_num"] / tl["timebase"]["fps_den"]

    def rt(frames: float) -> Dict[str, Any]:
        return {"schema": "RationalTime.1", "value": float(frames), "rate": fps}

    tracks_json: List[Dict[str, Any]] = []
    for track in tl["tracks"]:
        clips_json: List[Dict[str, Any]] = []
        for clip in track["clips"]:
            src_out = clip["source_out_frame"] if clip["source_out_frame"] is not None \
                else clip["source_in_frame"] + clip["duration_frames"]
            clips_json.append({
                "schema": "Clip.2",
                "name": clip["name"],
                "media_reference": {"target_url": clip["source"]},
                "source_range": {"start_time": rt(clip["source_in_frame"]),
                                 "duration": rt(clip["duration_frames"])},
                "trimmed_range": {"start_time": rt(clip["start_frame"]),
                                  "duration": rt(clip["duration_frames"])},
                "metadata": {"clip_id": clip["clip_id"]},
            })
        tracks_json.append({
            "schema": "Track.1",
            "name": track["name"],
            "kind": "Video" if track["kind"] == "video" else "Audio",
            "enabled": True,
            "locked": track["locked"],
            # K06-FIX-BRIDGE 條件 1：引擎原軌型承載於 metadata（parse_otio_json 還原 track_type）
            "metadata": {"track_id": track["track_id"],
                         "filmprint_track_type": track.get("track_type")},
            "clips": clips_json,
        })
    payload = {
        "otio_json": {"file_type": "FILMPRINT-OTIO-compatible v1",
                      "note": "pure-Python OTIO-schema-flavored; NOT validated against opentimelineio"},
        "otio_schema_ver": [1, 0],
        "timeline": {
            "schema": "Timeline.1",
            "name": tl["name"],
            "global_start_time": rt(0),
            "stacks": [{"schema": "Stack.1", "tracks": tracks_json}],
        },
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


def parse_otio_json(text: str) -> Dict[str, Any]:
    """解析 OTIO-flavored JSON → timeline_dict（往返还原：name/timebase/tracks/clips/locked）。

    schema 名稱不符（Timeline.1／Stack.1／Track.1／Clip.2／RationalTime.1）→ OTIO_SCHEMA_INVALID。
    """
    if not isinstance(text, str):
        raise ExchangeError("OTIO_INVALID", f"text 必須是字串（得到 {type(text).__name__}）")
    try:
        payload = json.loads(text)
    except ValueError as exc:
        raise ExchangeError("OTIO_INVALID", f"JSON 無法解析：{exc}") from None
    if not isinstance(payload, dict):
        raise ExchangeError("OTIO_INVALID", "頂層必須是 object")
    timeline_obj = payload.get("timeline")
    if not isinstance(timeline_obj, dict) or timeline_obj.get("schema") != "Timeline.1":
        raise ExchangeError("OTIO_SCHEMA_INVALID", "缺 Timeline.1 根物件")
    name = timeline_obj.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ExchangeError("OTIO_SCHEMA_INVALID", "Timeline.name 必須是非空字串")
    global_start = timeline_obj.get("global_start_time")
    rate = _otio_rate(global_start)
    fps_num, fps_den = _rate_to_fraction(rate)
    stacks = timeline_obj.get("stacks")
    if not isinstance(stacks, list) or len(stacks) != 1 or not isinstance(stacks[0], dict) \
            or stacks[0].get("schema") != "Stack.1":
        raise ExchangeError("OTIO_SCHEMA_INVALID", "需恰好一個 Stack.1")
    tracks_raw = stacks[0].get("tracks")
    if not isinstance(tracks_raw, list) or not tracks_raw:
        raise ExchangeError("OTIO_SCHEMA_INVALID", "Stack.tracks 必須是非空列表")
    tracks: List[Dict[str, Any]] = []
    for track in tracks_raw:
        if not isinstance(track, dict) or track.get("schema") != "Track.1":
            raise ExchangeError("OTIO_SCHEMA_INVALID", "缺 Track.1")
        kind_raw = track.get("kind")
        kind = {"Video": "video", "Audio": "audio"}.get(str(kind_raw)) if isinstance(kind_raw, str) else None
        if kind is None:
            raise ExchangeError("OTIO_SCHEMA_INVALID", f"Track.kind 非法：{kind_raw!r}")
        metadata = track.get("metadata") if isinstance(track.get("metadata"), dict) else {}
        track_id = metadata.get("track_id")
        if not isinstance(track_id, str) or not track_id.strip():
            raise ExchangeError("OTIO_SCHEMA_INVALID", "Track.metadata.track_id 必須是非空字串")
        clips_raw = track.get("clips")
        if not isinstance(clips_raw, list):
            raise ExchangeError("OTIO_SCHEMA_INVALID", f"Track {track_id!r} clips 必須是列表")
        clips: List[Dict[str, Any]] = []
        for clip in clips_raw:
            if not isinstance(clip, dict) or clip.get("schema") != "Clip.2":
                raise ExchangeError("OTIO_SCHEMA_INVALID", "缺 Clip.2")
            clip_meta = clip.get("metadata") if isinstance(clip.get("metadata"), dict) else {}
            clip_id = clip_meta.get("clip_id")
            if not isinstance(clip_id, str) or not clip_id.strip():
                raise ExchangeError("OTIO_SCHEMA_INVALID", "Clip.metadata.clip_id 必須是非空字串")
            media = clip.get("media_reference") if isinstance(clip.get("media_reference"), dict) else {}
            source = media.get("target_url")
            if not isinstance(source, str) or not source.strip():
                raise ExchangeError("OTIO_SCHEMA_INVALID", f"Clip {clip_id!r} media_reference.target_url 非法")
            src_in = _otio_frames(clip.get("source_range", {}).get("start_time")
                                  if isinstance(clip.get("source_range"), dict) else None, clip_id, "source_in")
            duration = _otio_frames(clip.get("source_range", {}).get("duration")
                                    if isinstance(clip.get("source_range"), dict) else None, clip_id, "duration")
            start = _otio_frames(clip.get("trimmed_range", {}).get("start_time")
                                 if isinstance(clip.get("trimmed_range"), dict) else None, clip_id, "start")
            clips.append({"clip_id": clip_id, "source": source, "name": clip.get("name", "")
                          if isinstance(clip.get("name"), str) else "",
                          "start_frame": start, "duration_frames": duration,
                          "source_in_frame": src_in, "source_out_frame": src_in + duration})
        # K06-FIX-BRIDGE 條件 1：還原 track_type（讀自 metadata.filmprint_track_type；缺則 None）
        raw_track_type = metadata.get("filmprint_track_type")
        track_type = raw_track_type if isinstance(raw_track_type, str) else None
        tracks.append({"track_id": track_id, "kind": kind,
                       "name": track.get("name", "") if isinstance(track.get("name"), str) else "",
                       "locked": bool(track.get("locked", False)),
                       "track_type": track_type, "clips": clips})
    return {"name": name.strip(), "timebase": {"fps_num": fps_num, "fps_den": fps_den}, "tracks": tracks}


def _otio_rate(rational: Any) -> float:
    if not isinstance(rational, dict) or rational.get("schema") != "RationalTime.1":
        raise ExchangeError("OTIO_SCHEMA_INVALID", "缺 RationalTime.1")
    rate = rational.get("rate")
    if isinstance(rate, bool) or not isinstance(rate, (int, float)) or not math.isfinite(float(rate)) or rate <= 0:
        raise ExchangeError("OTIO_SCHEMA_INVALID", f"RationalTime.rate 非法：{rate!r}")
    return float(rate)


def _rate_to_fraction(rate: float) -> tuple:
    """rate（float fps）→ 有理數 (fps_num, fps_den)：整數率直接；常見 pull-down 還原。

    K06-FIX-BRIDGE 條件 2：補 (60000, 1001)（59.94——常見速率，原走防御路徑會漂移成
    59940/1000）；pull-down 比對容差 1e-6→**1e-4**（工單要求 ``_rate_to_fraction(59.94)``
    字面輸入亦還原 60000/1001；|59.94−60000/1001|≈6e-5，1e-6 不可達——如實揭露）。
    """
    if abs(rate - round(rate)) < 1e-9:
        return int(round(rate)), 1
    for num, den in ((24000, 1001), (30000, 1001), (60000, 1001)):
        if abs(rate - num / den) < 1e-4:
            return num, den
    return int(round(rate * 1000)), 1000  # 防御性（非標準率如實降精度）


def _otio_frames(rational: Any, clip_id: str, what: str) -> int:
    if not isinstance(rational, dict) or rational.get("schema") != "RationalTime.1":
        raise ExchangeError("OTIO_SCHEMA_INVALID", f"clip {clip_id!r} {what} 缺 RationalTime.1")
    value = rational.get("value")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise ExchangeError("OTIO_SCHEMA_INVALID", f"clip {clip_id!r} {what} value 非法：{value!r}")
    frames = int(round(float(value)))
    if abs(float(value) - frames) > 1e-6:
        raise ExchangeError("OTIO_SCHEMA_INVALID", f"clip {clip_id!r} {what} 非整數 frame：{value!r}")
    if frames < 0:
        raise ExchangeError("OTIO_SCHEMA_INVALID", f"clip {clip_id!r} {what} 不可為負")
    return frames


# ---------------------------------------------------------------------------
# 誠實相容性報告（嚴禁宣稱無損互通無證據）
# ---------------------------------------------------------------------------


def build_exchange_compatibility_report(timeline: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """誠實相容性報告：**lossless_interop_claimed=False**（不以自測冒充無損互通）。

    - ``can_preserve``：clips、in/out frames、timebase、track name（＋EDL 事件編號／reel／
      基本 transition 代碼）。
    - ``cannot_preserve_native_effects``：volume automation 曲線、auto-ducking、非標準轉場、
      color grading 節點、locked 狀態（EDL 無 lock 概念）、drop-frame、字幕/speaker/lang、
      effects/filters/generators——工單必列項全數在列。
    - ``verified``：僅純 Python 自測往返（EDL export→parse→re-export **事件區恒等**——
      re-export 不含 TITLE，以原 name 重匯才等於原文；OTIO-flavored JSON export→parse
      結構往返）。
    - ``unverified``：真 opentimelineio round-trip（套件不允许）、真 NLE（Premiere/Resolve/
      Avid）匯入、drop-frame 語意、L5 實機算圖/音訊合成（GATED NOT RUN）。
    """
    name = None
    if timeline is not None:
        try:
            tl = _validate_timeline_dict(timeline)
            name = tl["name"]
        except ExchangeError:
            name = None
    return {
        "exchange_schema_version": EXCHANGE_SCHEMA_VERSION,
        "generated_for": name,
        "lossless_interop_claimed": False,
        "can_preserve": [
            "clips（clip_id/name/source reel）",
            "in/out frames（source 與 record 入出點，整數 frame 精確）",
            "timebase（fps；OTIO 以 RationalTime.rate、EDL 以 NDF 慣例承載）",
            "track name（＋track_id/kind/locked 於 OTIO-flavored JSON）",
            "EDL 事件編號／reel／基本 transition 代碼（C/D/W 等 CMX 碼）",
        ],
        "cannot_preserve_native_effects": [
            "volume automation 曲線（Track.automation 關鍵幀——EDL/OTIO 交換格式無對應承載）",
            "auto-ducking envelope（ducking 關鍵幀無法經 EDL/OTIO 交換保留）",
            "非標準轉場（自製 crossfade/圖形轉場無法以 CMX 3600 代碼表達；僅基本 C/D/W）",
            "color grading 節點（調色節點/ LUT 鏈不在 EDL/OTIO-flavored 交換範圍）",
            "locked 狀態（EDL 無 lock 概念；OTIO-flavored JSON 可表達但真 NLE 匯入 UNVERIFIED）",
            "drop-frame timecode（本交換層僅 NDF；FCM drop-frame 拒止）",
            "字幕/speaker/lang metadata（非 EDL 一部分；字幕交換屬 K06-B 字幕引擎範疇）",
            "effects/filters/generators（效果鏈不在 EDL/OTIO-flavored 交換範圍）",
        ],
        "per_format": {
            "cmx3600_edl": {
                "preserved": ["事件編號", "reel", "軌道欄（V/A）", "transition 代碼",
                              "source/record 入出點（SMPTE TC）", "clip name（* FROM CLIP NAME）",
                              "title（TITLE 行）"],
                "lost": ["timebase（EDL 無 fps metadata→parse 須呼叫端提供）", "locked",
                         "automation/ducking", "非標準轉場", "調色/效果", "drop-frame"],
                "notes": "NDF only；parse 預設 timebase 24/1（如實）",
            },
            "otio_json": {
                "preserved": ["timeline name", "timebase（RationalTime.rate）", "track name/id/kind/locked",
                              "clip id/name/source（media_reference.target_url）",
                              "source_range/trimmed_range（RationalTime frame-accurate）"],
                "lost": ["automation/ducking（OTIO 可承載 effect 鏈但本交換層未映射——如實）",
                         "非標準轉場", "調色節點", "drop-frame（rate 僅承載 fps）"],
                "notes": "純 Python OTIO-schema-flavored；真 opentimelineio round-trip UNVERIFIED",
            },
        },
        "verified": [
            "純 Python：CMX 3600 EDL export→parse→re-export 事件區恒等"
            "（re-export 不含 TITLE；以原 name 重匯才等於原文）（自測，非第三方驗證）",
            "純 Python：OTIO-flavored JSON export→parse 結構往返（自測）",
            "SMPTE TC↔frame 精確往返（NDF；24/25/30 與 24000/1001、30000/1001 nominal-24/30）",
        ],
        "unverified": [
            "真 opentimelineio round-trip（套件不允许引入；本層為 OTIO-schema-flavored 近似）",
            "真 NLE（Premiere/Resolve/Avid）匯入 EDL/OTIO 的實際行为",
            "drop-frame timecode 語意（未實作）",
            "L5 實機算圖/音訊合成（GATED NOT RUN；需 GPU/實機核准）",
        ],
    }


__all__ = [
    "EXCHANGE_SCHEMA_VERSION",
    "ExchangeError",
    "TimelineExchangeError",
    "build_exchange_compatibility_report",
    "export_cmx3600_edl",
    "export_edl_from_events",
    "export_otio_json",
    "frames_to_smpte",
    "parse_cmx3600_edl",
    "parse_otio_json",
    "smpte_to_frames",
    "timeline_to_exchange_dict",
]
