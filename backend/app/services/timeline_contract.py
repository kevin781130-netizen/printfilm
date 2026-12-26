"""FP180-A6｜timeline 合約（純 stdlib；只補缺口，沿用既有 Timeline v3 模型欄位語意）。

缺口對照（FP180_A6_TIMELINE.md §2）：
- G1 总长 ≥180s 合约（建构/序列化验证）；G2 A/V 对齐＋明确容差；
  G3 字幕安全区/孤儿字幕；G4 转场不吞镜；G5 MV 节拍/乐句切镜对齐；
  G6 缺镜/缺音轨 fail-closed＋时间码回报。

沿用 ``models_timeline_v3.TimelineClip`` 栏位语意（track_kind/track_index、
source_in_ms/source_out_ms、timeline_start_ms、transition/transition_duration_ms、
media_ref/shot_ref、enabled）；本模块以 dict 合约验证，不建重复模型、
不碰 adapters.py/video_resume.py/preprod_budget.py/idea_to_preprod.py。
"""
from __future__ import annotations

import bisect
import hashlib
import json
import math
import re
import unicodedata
from typing import Any, Optional

# F1：track_kind 合法值**以既有模型实际定义为准**（不自创）——
# app.models_timeline_v3.TRACK_KINDS = ("video", "audio", "music", "subtitle")。
from app.models_timeline_v3 import TRACK_KINDS as _MODEL_TRACK_KINDS

MIN_TOTAL_SEC = 180.0
DEFAULT_AV_TOLERANCE_MS = 40  # ≈ 25fps 一格（明确容差；起點偏移同容差，F4）
DEFAULT_MIN_VISIBLE_MS = 40   # 转场后每镜最小可见时长（≈1 帧 @25fps）
# F5：transition 單一來源＝編譯器 XFADE_TRANSITIONS（import，不自創）＋cut；
# "none" 別名映射 cut；wipe/slide 為服務口徑、編譯器要求具方向名（wipeleft…/slideleft…），
# 故不接受，以 TRANSITION_NOT_COMPILER_SUPPORTED 拒絕並說明。
TRANSITION_ALIASES: dict[str, str] = {"none": "cut"}
_XFADE_TRANSITIONS_CACHE: tuple[str, ...] | None = None


def _compiler_transitions() -> tuple[str, ...]:
    """延遲載入編譯器詞彙（避免模組載入時重依賴），結果快取。"""
    global _XFADE_TRANSITIONS_CACHE
    if _XFADE_TRANSITIONS_CACHE is None:
        from app.services.ffmpeg_plan_compiler import XFADE_TRANSITIONS

        _XFADE_TRANSITIONS_CACHE = tuple(sorted(XFADE_TRANSITIONS))
    return _XFADE_TRANSITIONS_CACHE


TRANSITIONS: tuple[str, ...] = ("cut",) + _compiler_transitions()
TRACK_KINDS: tuple[str, ...] = tuple(_MODEL_TRACK_KINDS)
# F3：上限常数（不误杀 600 秒、数千 clip 的正常案例）。
MAX_CLIPS = 10000                      # 数千 clip 正常案例必可容纳
MAX_CLIP_DURATION_MS = 86_400_000      # 24h（600s=600_000ms 远低，不误杀）
MAX_PROPERTIES_DEPTH = 32
# D4/D5：邊界/節拍上限（避免 O(B×N)；5000 邊界×20000 節拍為上限設計）。
MAX_BOUNDARIES = 5000
MAX_BEATS = 20000
# D5：字串長度上限（media_ref 512 為模型欄位；label 200；字幕 text 4000）。
MAX_MEDIA_REF_LEN = 512
MAX_LABEL_LEN = 200
MAX_REF_LEN = 128  # shot_ref／clip_ref／source_version（模型欄位 128）
MAX_SUBTITLE_TEXT_LEN = 4000
# 與 DB Integer 欄位對齊的數值上限（防 10**400 等巨數）。
MAX_INT_FIELD = 2_147_483_647
# clip 键白名单（= TimelineClip 实际栏位子集；未知键如 sourceOutMs 拼字错必拒，F3）。
CLIP_KEYS: frozenset = frozenset({
    "track_kind", "track_index", "shot_ref", "clip_ref", "source_version",
    "media_ref", "source_in_ms", "source_out_ms", "timeline_start_ms",
    "transition", "transition_duration_ms", "label", "enabled", "properties",
})


class TimelineContractError(ValueError):
    """FP180-A6 fail-closed 违规；``code`` 为稳定拒绝码，``detail`` 含时间码。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.detail = message
        super().__init__(f"{code}: {message}")


def timecode_ms(ms: int) -> str:
    """毫秒 → HH:MM:SS.mmm 时间码（G6 回报用）。"""
    if ms < 0:
        ms = 0
    h, rem = divmod(int(ms), 3600000)
    m, rem = divmod(rem, 60000)
    s, milli = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}.{milli:03d}"


def _strict_int(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TimelineContractError("INVALID_INT", f"{name} 必为严格 int（拒 bool）")
    if abs(value) > MAX_INT_FIELD:
        raise TimelineContractError("INT_OUT_OF_RANGE", f"{name} 超出範圍 ±{MAX_INT_FIELD}")
    return value


def _require_str(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise TimelineContractError("INVALID_STR", f"{name} 必为非空字串")
    return value.strip()


_BAD_CHARS_RE = re.compile(
    "[\u00ad\u200b-\u200f\u2028-\u2029\u202a-\u202e\u2060-\u206f\ufeff\ufff9-\ufffb]"
)


def _has_bad_chars(value: str, *, allow: str = "") -> bool:
    """D5：零寬／双向／BOM／控制字元（Unicode Cc，含 \\x00 與 C1）拒絕；allow 內字元放行。"""
    if _BAD_CHARS_RE.search(value):
        return True
    return any(ch not in allow and unicodedata.category(ch) == "Cc" for ch in value)


def _check_properties_chars(value: Any, depth: int = 0) -> None:
    """D5：properties 內所有字串（鍵與值）不得含零寬／双向／控制字元（\\n \\t \\r 放行）。"""
    if isinstance(value, str):
        if _has_bad_chars(value, allow="\n\t\r"):
            raise TimelineContractError("INVALID_PROPERTIES", "properties 字串含零寬／双向／控制字元")
    elif isinstance(value, dict):
        for k, v in value.items():
            _check_properties_chars(k, depth + 1)
            _check_properties_chars(v, depth + 1)
    elif isinstance(value, (list, tuple)):
        for v in value:
            _check_properties_chars(v, depth + 1)


def _finite_real(value: Any, name: str, code: str) -> float:
    """有限實數（拒 bool／字串／NaN／inf／巨數 OverflowError）。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TimelineContractError(code, f"{name} 必为数字（拒 bool／字串）")
    try:
        number = float(value)
    except OverflowError:
        raise TimelineContractError(code, f"{name} 数值过大") from None
    if not math.isfinite(number):
        raise TimelineContractError(code, f"{name} 不能为 NaN／inf")
    return number


def _require_tolerance(value: Any, name: str) -> int:
    """D4：tolerance 必為非負有限數（拒 bool／字串／NaN／inf／巨數），否則一致契約例外。"""
    number = _finite_real(value, name, "INVALID_TOLERANCE")
    if number < 0:
        raise TimelineContractError("INVALID_TOLERANCE", f"{name} 不能为负")
    return int(number)


def _check_properties_depth(value: Any, depth: int = 0) -> None:
    """F3：properties 巢状深度上限（防深巢滥用）。"""
    if depth > MAX_PROPERTIES_DEPTH:
        raise TimelineContractError("NESTING_TOO_DEEP",
                                    f"properties 巢状深度 > {MAX_PROPERTIES_DEPTH}")
    if isinstance(value, dict):
        for v in value.values():
            _check_properties_depth(v, depth + 1)
    elif isinstance(value, (list, tuple)):
        for v in value:
            _check_properties_depth(v, depth + 1)


def validate_clip(raw: Any, index: int) -> dict[str, Any]:
    """逐 clip 严格验证（G6 缺 media/label 于此 fail-closed）。

    F2：字幕文字以 ``properties["text"]`` 为准（真实管线语意）；``label``
    仅为识别子，作回退并在 normalized clip 同时保留两者。
    F3：未知键必拒（CLIP_KEYS 白名单＝TimelineClip 实际栏位）。
    """
    if not isinstance(raw, dict):
        raise TimelineContractError("CLIP_NOT_OBJECT", f"clips[{index}] 必为 object")
    extra_keys = set(raw) - CLIP_KEYS
    if extra_keys:
        raise TimelineContractError(
            "SCHEMA_EXTRA_KEYS",
            f"clips[{index}] 未知键（拼字错？）：{sorted(extra_keys)}；"
            f"白名单={sorted(CLIP_KEYS)}")
    kind = raw.get("track_kind")
    if kind not in TRACK_KINDS:
        raise TimelineContractError("INVALID_TRACK_KIND",
                                    f"clips[{index}].track_kind {kind!r} 必 ∈ {TRACK_KINDS}")
    start = _strict_int(raw.get("timeline_start_ms", 0), f"clips[{index}].timeline_start_ms")
    if start < 0:
        raise TimelineContractError("INVALID_START", f"clips[{index}] start < 0")
    src_in = _strict_int(raw.get("source_in_ms", 0), f"clips[{index}].source_in_ms")
    src_out = _strict_int(raw.get("source_out_ms"), f"clips[{index}].source_out_ms")
    if src_in < 0 or src_out <= src_in:
        raise TimelineContractError("INVALID_SOURCE_RANGE",
                                    f"clips[{index}] source 范围非法（in={src_in}, out={src_out}）")
    enabled = raw.get("enabled", True)
    if not isinstance(enabled, bool):
        raise TimelineContractError("INVALID_BOOL", f"clips[{index}].enabled 必为 bool")
    transition = raw.get("transition", "cut")
    if not isinstance(transition, str):
        raise TimelineContractError("INVALID_TRANSITION",
                                    f"clips[{index}].transition 必为字串")
    transition = TRANSITION_ALIASES.get(transition.strip(), transition.strip())
    if transition in ("wipe", "slide"):
        raise TimelineContractError(
            "TRANSITION_NOT_COMPILER_SUPPORTED",
            f"clips[{index}].transition {transition!r} 為服務口徑，編譯器需方向名"
            "（如 wipeleft／slideright）；請改用具方向名")
    if transition not in TRANSITIONS:
        raise TimelineContractError("INVALID_TRANSITION",
                                    f"clips[{index}].transition {transition!r} 必 ∈ {TRANSITIONS}")
    trans_ms = _strict_int(raw.get("transition_duration_ms", 0),
                           f"clips[{index}].transition_duration_ms")
    if trans_ms < 0:
        raise TimelineContractError("INVALID_TRANSITION_MS",
                                    f"clips[{index}].transition_duration_ms < 0")
    media_ref = raw.get("media_ref", "")
    if not isinstance(media_ref, str):
        raise TimelineContractError("INVALID_MEDIA_REF", f"clips[{index}].media_ref 必为字串")
    media_ref = media_ref.strip()
    # D5：長度上限（模型 512）＋零寬/控制/双向字元拒絕。
    if len(media_ref) > MAX_MEDIA_REF_LEN:
        raise TimelineContractError("MEDIA_REF_TOO_LONG",
                                    f"clips[{index}].media_ref 長度 {len(media_ref)} > {MAX_MEDIA_REF_LEN}")
    if _has_bad_chars(media_ref):
        raise TimelineContractError("INVALID_MEDIA_REF",
                                    f"clips[{index}].media_ref 含零寬/控制/双向字元")
    tc = timecode_ms(start)
    # G6：缺镜/缺音轨 fail-closed＋时间码（F1：music 为 audio 家族，缺 media 同拒）
    if kind == "video" and not media_ref:
        raise TimelineContractError("MISSING_MEDIA",
                                    f"video clip 缺 media_ref @ {tc}（shot_ref={raw.get('shot_ref', '')!r}）")
    if kind in ("audio", "music") and not media_ref:
        raise TimelineContractError("MISSING_AUDIO",
                                    f"{kind} clip 缺 media_ref @ {tc}（shot_ref={raw.get('shot_ref', '')!r}）")
    label = raw.get("label", "")
    if not isinstance(label, str):
        raise TimelineContractError("INVALID_LABEL", f"clips[{index}].label 必为字串")
    # D5：label 長度上限（模型 200）＋零寬/控制/双向字元拒絕。
    if len(label) > MAX_LABEL_LEN:
        raise TimelineContractError("LABEL_TOO_LONG",
                                    f"clips[{index}].label 長度 {len(label)} > {MAX_LABEL_LEN}")
    if _has_bad_chars(label):
        raise TimelineContractError("INVALID_LABEL",
                                    f"clips[{index}].label 含零寬/控制/双向字元")
    # F2/F3：properties 必为可序列化 object＋深度上限；字幕文字以 properties.text 为准。
    properties = raw.get("properties")
    if properties is None:
        properties = {}
    if not isinstance(properties, dict):
        raise TimelineContractError("INVALID_PROPERTIES",
                                    f"clips[{index}].properties 必为 object 或 null")
    _check_properties_depth(properties)
    _check_properties_chars(properties)
    try:
        json.dumps(properties, ensure_ascii=True, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise TimelineContractError("INVALID_PROPERTIES",
                                    f"clips[{index}].properties 不可 JSON 序列化（含 NaN/inf）：{exc}") from exc
    text = ""
    if kind == "subtitle":
        raw_text = properties.get("text")
        if isinstance(raw_text, str) and raw_text.strip():
            text = raw_text.strip()  # F2：真实字幕文字在 properties["text"]
        elif label.strip():
            text = label.strip()  # F2：label 仅为识别子——作回退（两者皆空才拒）
        if not text:
            raise TimelineContractError(
                "MISSING_SUBTITLE_TEXT",
                f"subtitle clip 缺文字（properties.text 与 label 皆空）@ {tc}")
        if len(text) > MAX_SUBTITLE_TEXT_LEN:
            raise TimelineContractError(
                "SUBTITLE_TEXT_TOO_LONG",
                f"subtitle 文字長度 {len(text)} > {MAX_SUBTITLE_TEXT_LEN} @ {tc}")
        if _has_bad_chars(text.replace("\r", ""), allow="\n"):
            raise TimelineContractError(
                "INVALID_SUBTITLE_TEXT", f"subtitle 文字含零寬／控制字元 @ {tc}（編譯器同拒）")
    shot_ref = raw.get("shot_ref", "")
    if not isinstance(shot_ref, str):
        raise TimelineContractError("INVALID_SHOT_REF", f"clips[{index}].shot_ref 必为字串")
    for ref_name in ("shot_ref", "clip_ref", "source_version"):
        ref_val = raw.get(ref_name, "")
        if not isinstance(ref_val, str):
            raise TimelineContractError("INVALID_" + ref_name.upper(), f"clips[{index}].{ref_name} 必为字串")
        if len(ref_val) > MAX_REF_LEN:
            raise TimelineContractError(ref_name.upper() + "_TOO_LONG",
                                        f"clips[{index}].{ref_name} 長度 > {MAX_REF_LEN}")
        if _has_bad_chars(ref_val):
            raise TimelineContractError("INVALID_" + ref_name.upper(),
                                        f"clips[{index}].{ref_name} 含零寬/控制/双向字元")
    track_index = _strict_int(raw.get("track_index", 1), f"clips[{index}].track_index")
    if track_index < 1:
        raise TimelineContractError("INVALID_TRACK_INDEX", f"clips[{index}].track_index < 1")
    duration = src_out - src_in
    # F3：单镜时长上限（600s 正常案例不误杀）。
    if duration > MAX_CLIP_DURATION_MS:
        raise TimelineContractError(
            "CLIP_DURATION_EXCEEDS",
            f"clips[{index}] 时长 {duration}ms > 上限 {MAX_CLIP_DURATION_MS}ms @ {tc}")
    if kind == "video" and transition != "cut" and trans_ms > duration:
        raise TimelineContractError("TRANSITION_EXCEEDS_DURATION",
                                    f"clips[{index}] transition {trans_ms}ms > 时长 {duration}ms @ {tc}")
    return {
        "track_kind": kind,
        "track_index": track_index,
        "shot_ref": shot_ref.strip(),
        "clip_ref": raw.get("clip_ref", "").strip(),
        "source_version": raw.get("source_version", "").strip(),
        "media_ref": media_ref,
        "source_in_ms": src_in,
        "source_out_ms": src_out,
        "duration_ms": duration,
        "timeline_start_ms": start,
        "timeline_end_ms": start + duration,
        "transition": transition,
        "transition_duration_ms": trans_ms,
        "enabled": enabled,
        "label": label.strip(),
        "text": text,          # F2：字幕文字（properties.text 优先，label 回退）
        "properties": properties,
    }


def build_and_validate_timeline(clips: Any, *,
                                min_total_sec: float = MIN_TOTAL_SEC,
                                ) -> dict[str, Any]:
    """G1：>180s 时间轴建构＋验证（fail-closed；总长不足回缺口，不静默截断）。"""
    if not isinstance(clips, (list, tuple)):
        raise TimelineContractError("CLIPS_NOT_LIST", "clips 必为 list")
    if not clips:
        raise TimelineContractError("CLIPS_EMPTY", "clips 不可为空")
    # F3：clip 数上限（数千正常案例不误杀）。
    if len(clips) > MAX_CLIPS:
        raise TimelineContractError("CLIPS_TOO_MANY",
                                    f"clip 数 {len(clips)} > 上限 {MAX_CLIPS}")
    min_total = _finite_real(min_total_sec, "min_total_sec", "INVALID_MIN_TOTAL")
    if min_total < 0 or min_total * 1000 > MAX_INT_FIELD:
        raise TimelineContractError("INVALID_MIN_TOTAL", "min_total_sec 必 ≥ 0 且在合理範圍內")
    validated = [validate_clip(c, i) for i, c in enumerate(clips)]
    enabled = [c for c in validated if c["enabled"]]
    if not enabled:
        raise TimelineContractError("NO_ENABLED_CLIPS", "无 enabled clip")
    total_ms = max(c["timeline_end_ms"] for c in enabled)
    min_total_ms = int(min_total * 1000)
    if total_ms < min_total_ms:
        last = max(enabled, key=lambda c: c["timeline_end_ms"])
        raise TimelineContractError(
            "TOTAL_BELOW_MIN",
            f"总长 {total_ms}ms < 下限 {min_total_ms}ms（缺口 {min_total_ms - total_ms}ms；"
            f"末镜 @ {timecode_ms(last['timeline_start_ms'])}）；fail-closed，不静默截断")
    return {
        "clips": validated,
        "total_ms": total_ms,
        "total_sec": total_ms / 1000.0,
        "min_total_ms": min_total_ms,
    }


def validate_av_alignment(timeline: dict[str, Any], *,
                          tolerance_ms: int = DEFAULT_AV_TOLERANCE_MS,
                          ) -> dict[str, Any]:
    """G2：逐镜 A/V 对齐（video vs audio by shot_ref；明确容差）。

    F4：除 duration 差外，**起點偏移**（|video_start − audio_start|）同容差比對。
    F1：``music``（BGM）为 audio 家族但**不属单镜对白轨**——不参与逐镜对齐
    （BGM 横跨全片，逐镜对齐会误杀），仅参与 G6 media 存在性验证。
    D4：tolerance_ms 必為非負有限數（NaN/inf/bool/字串一律拒絕）。
    """
    clips = timeline.get("clips") if isinstance(timeline, dict) else None
    if not isinstance(clips, list):
        raise TimelineContractError("INVALID_TIMELINE", "timeline 缺 clips")
    tolerance_ms = _require_tolerance(tolerance_ms, "tolerance_ms")
    videos = [c for c in clips if c["track_kind"] == "video" and c["enabled"]]
    audios = [c for c in clips if c["track_kind"] == "audio" and c["enabled"]]
    audio_by_shot: dict[str, list[dict]] = {}
    for a in audios:
        audio_by_shot.setdefault(a["shot_ref"], []).append(a)
    checks: list[dict[str, Any]] = []
    for v in videos:
        shot = v["shot_ref"]
        matched = audio_by_shot.get(shot, [])
        if not matched:
            raise TimelineContractError(
                "AV_MISSING_AUDIO",
                f"video shot {shot!r} 无对应 audio clip @ {timecode_ms(v['timeline_start_ms'])}")
        for a in matched:
            diff = abs(v["duration_ms"] - a["duration_ms"])
            if diff > tolerance_ms:
                raise TimelineContractError(
                    "AV_MISALIGNED",
                    f"shot {shot!r} A/V 时长差 {diff}ms > 容差 {tolerance_ms}ms："
                    f"video {v['duration_ms']}ms @ {timecode_ms(v['timeline_start_ms'])}，"
                    f"audio {a['duration_ms']}ms @ {timecode_ms(a['timeline_start_ms'])}")
            # F4：起點偏移比对（同容差）。
            start_diff = abs(v["timeline_start_ms"] - a["timeline_start_ms"])
            if start_diff > tolerance_ms:
                raise TimelineContractError(
                    "AV_START_MISALIGNED",
                    f"shot {shot!r} A/V 起点偏移 {start_diff}ms > 容差 {tolerance_ms}ms："
                    f"video start @ {timecode_ms(v['timeline_start_ms'])}，"
                    f"audio start @ {timecode_ms(a['timeline_start_ms'])}")
            checks.append({"shot_ref": shot, "diff_ms": diff,
                           "start_diff_ms": start_diff,
                           "timeline_start_ms": v["timeline_start_ms"]})
    # 孤儿 audio（无对应 video；music BGM 不在此列——F1）
    video_shots = {v["shot_ref"] for v in videos}
    for a in audios:
        if a["shot_ref"] not in video_shots:
            raise TimelineContractError(
                "AV_ORPHAN_AUDIO",
                f"audio shot {a['shot_ref']!r} 无对应 video clip @ {timecode_ms(a['timeline_start_ms'])}")
    return {"aligned": checks, "tolerance_ms": tolerance_ms}


def validate_subtitles(timeline: dict[str, Any]) -> dict[str, Any]:
    """G3：字幕安全验证——每字幕 clip 必完整落于某 video clip 时间跨度内。

    **现行定义（F4 载明，避免命名误导）**：安全区＝「含于 video 跨度」
    （含边界），非像素级 title-safe 边缘——程式库无既有 title-safe 定义
    （QA grep safe_area/title_safe 于 timeline 为零命中）。若未来需真
    title-safe（像素边距），应另依分辨率定义并新增验证，勿误用本函数名。
    """
    clips = timeline.get("clips") if isinstance(timeline, dict) else None
    if not isinstance(clips, list):
        raise TimelineContractError("INVALID_TIMELINE", "timeline 缺 clips")
    videos = [c for c in clips if c["track_kind"] == "video" and c["enabled"]]
    subs = [c for c in clips if c["track_kind"] == "subtitle"]
    placed: list[dict[str, Any]] = []
    for s in subs:
        start, end = s["timeline_start_ms"], s["timeline_end_ms"]
        containing = [v for v in videos
                      if v["timeline_start_ms"] <= start and end <= v["timeline_end_ms"]]
        if not containing:
            raise TimelineContractError(
                "SUBTITLE_ORPHAN",
                f"subtitle {s['label']!r} @ {timecode_ms(start)}–{timecode_ms(end)} "
                "未完整落于任何 video clip 跨度内（孤儿字幕/超安全区）")
        placed.append({"label": s["label"],
                       "timeline_start_ms": start,
                       "within_shot_span_ms": [containing[0]["timeline_start_ms"],
                                               containing[0]["timeline_end_ms"]]})
    return {"placed_subtitles": placed, "count": len(placed)}


def _overlapping_pairs(videos: list[dict[str, Any]]):
    """D1：區間掃描（非只比相鄰）：長鏡內含兩鏡的非相鄰 cut/cut 亦可檢測。"""
    ordered = sorted(videos, key=lambda c: (c["track_index"], c["timeline_start_ms"], c["timeline_end_ms"]))
    n = len(ordered)
    for i in range(n):
        a = ordered[i]
        for j in range(i + 1, n):
            b = ordered[j]
            if b["track_index"] != a["track_index"] or b["timeline_start_ms"] >= a["timeline_end_ms"]:
                break  # 依 (軌, 起點) 排序：換軌或起點已過 a 結束，後續皆不重疊
            overlap = min(a["timeline_end_ms"], b["timeline_end_ms"]) - b["timeline_start_ms"]
            if overlap > 0:
                yield a, b, overlap


def _check_video_compiler_parity(videos: list[dict[str, Any]]) -> None:
    """F5／G4-parity：編譯器會拒的情形合約也拒（多 video 軌／視頻縫隙／cut 帶時長）。

    縫隙以「覆蓋範圍」判斷（running max end），長鏡內含短鏡不會誤報。
    刻意不拒（與編譯器差異，測試鎖定）：video 重疊——編譯器要求 timeline 連續，
    合約以「重疊＝轉場區」表示（原 G4 語意），須由 adapter 轉成連續計畫。
    """
    if not videos:
        return
    if any(c["track_index"] != 1 for c in videos):
        raise TimelineContractError(
            "MULTI_VIDEO_TRACK",
            f"video 軌 ≥ 2（track_index≠1）@ {timecode_ms(min(c['timeline_start_ms'] for c in videos))}；"
            "編譯器僅支援單一 video 軌")
    for c in videos:
        if c["transition"] == "cut" and c["transition_duration_ms"] > 0:
            raise TimelineContractError(
                "CUT_WITH_DURATION",
                f"cut 帶 transition_duration_ms={c['transition_duration_ms']}ms @ "
                f"{timecode_ms(c['timeline_start_ms'])}；cut 須為 0")
    ordered = sorted(videos, key=lambda c: (c["timeline_start_ms"], c["timeline_end_ms"]))
    covered_end = ordered[0]["timeline_end_ms"]
    for nxt in ordered[1:]:
        if nxt["timeline_start_ms"] > covered_end:
            raise TimelineContractError(
                "VIDEO_GAP",
                f"video 軌存在縫隙 {nxt['timeline_start_ms'] - covered_end}ms "
                f"@ {timecode_ms(covered_end)}→{timecode_ms(nxt['timeline_start_ms'])}；"
                "編譯器不允許視頻縫隙")
        covered_end = max(covered_end, nxt["timeline_end_ms"])


def _check_transition_parity(clips: list[dict[str, Any]]) -> None:
    """編譯器對 video／audio／music 軌上「非首段」逐段驗證：cut 須 0；非 cut 須 >0。"""
    by_track: dict[tuple[str, int], list[dict[str, Any]]] = {}
    for c in clips:
        if c["enabled"] and c["track_kind"] in ("video", "audio", "music"):
            by_track.setdefault((c["track_kind"], c["track_index"]), []).append(c)
    for (kind, track), segs in by_track.items():
        segs.sort(key=lambda c: (c["timeline_start_ms"], c["timeline_end_ms"]))
        for seg in segs[1:]:
            if seg["transition"] == "cut" and seg["transition_duration_ms"] != 0:
                raise TimelineContractError(
                    "CUT_WITH_DURATION",
                    f"{kind}:{track} cut 帶 transition_duration_ms={seg['transition_duration_ms']}ms "
                    f"@ {timecode_ms(seg['timeline_start_ms'])}；cut 須為 0")
            if seg["transition"] != "cut" and seg["transition_duration_ms"] <= 0:
                raise TimelineContractError(
                    "TRANSITION_NEEDS_DURATION",
                    f"{kind}:{track} {seg['transition']!r} 轉場須 transition_duration_ms>0 "
                    f"@ {timecode_ms(seg['timeline_start_ms'])}（編譯器同拒）")


def validate_transitions(timeline: dict[str, Any], *,
                         min_visible_ms: int = DEFAULT_MIN_VISIBLE_MS,
                         ) -> dict[str, Any]:
    """G4：转场不吞镜——同轨 video 重叠必 ≤ 声明转场时长；每镜可见时长 ≥ 下限。"""
    clips = timeline.get("clips") if isinstance(timeline, dict) else None
    if not isinstance(clips, list):
        raise TimelineContractError("INVALID_TIMELINE", "timeline 缺 clips")
    videos = sorted((c for c in clips if c["track_kind"] == "video" and c["enabled"]),
                    key=lambda c: (c["track_index"], c["timeline_start_ms"]))
    _check_video_compiler_parity(videos)
    _check_transition_parity(clips)
    absorbed: dict[int, int] = {id(c): 0 for c in videos}
    edges: list[dict[str, Any]] = []
    for a, b, overlap in _overlapping_pairs(videos):
        if a["transition"] == "cut" and b["transition"] == "cut":
            raise TimelineContractError(
                "CLIP_OVERLAP",
                f"同轨重叠 {overlap}ms 但双方 transition=cut @ "
                f"{timecode_ms(max(a['timeline_start_ms'], b['timeline_start_ms']))}")
        trans_ms = max(a["transition_duration_ms"], b["transition_duration_ms"])
        if overlap > trans_ms:
            raise TimelineContractError(
                "TRANSITION_OVERLAP_EXCEEDS",
                f"重叠 {overlap}ms > 声明转场 {trans_ms}ms @ "
                f"{timecode_ms(max(a['timeline_start_ms'], b['timeline_start_ms']))}")
        share_a = overlap // 2
        share_b = overlap - share_a
        absorbed[id(a)] += share_a
        absorbed[id(b)] += share_b
        edges.append({"overlap_ms": overlap, "transition_ms": trans_ms,
                      "absorbed_a_ms": share_a, "absorbed_b_ms": share_b,
                      "at_ms": max(a["timeline_start_ms"], b["timeline_start_ms"])})
    for c in videos:
        visible = c["duration_ms"] - absorbed[id(c)]
        if visible < min_visible_ms:
            raise TimelineContractError(
                "TRANSITION_SWALLOWS_SHOT",
                f"镜 {c['shot_ref']!r} 可见时长 {visible}ms < 下限 {min_visible_ms}ms "
                f"@ {timecode_ms(c['timeline_start_ms'])}（转场吞镜）")
    return {"edges": edges, "min_visible_ms": min_visible_ms,
            "visible_ok": len(videos)}


def _nearest_sorted(values: list[int], x: int) -> int:
    """遞增序列中最近值的索引（O(log n)）；平手取較小索引（與原 min() 語意相同）。"""
    pos = bisect.bisect_left(values, x)
    if pos >= len(values):
        return bisect.bisect_left(values, values[-1])
    if pos == 0:
        return 0
    left = bisect.bisect_left(values, values[pos - 1])  # 重複值取最前索引
    return left if x - values[pos - 1] <= values[pos] - x else pos


def _align(boundaries_ms: Any, grid_ms: Any, tolerance_ms: Any, *, empty: str, neg: str,
           unsorted: str, too_many: str, out_of_tol: str, grid_name: str, index_key: str,
           value_key: str, max_grid: int, label: str) -> dict[str, Any]:
    if not isinstance(boundaries_ms, (list, tuple)) or not boundaries_ms:
        raise TimelineContractError(empty, "boundaries 不可为空")
    if not isinstance(grid_ms, (list, tuple)) or not grid_ms:
        raise TimelineContractError(empty, f"{grid_name} 不可为空")
    if len(boundaries_ms) > MAX_BOUNDARIES:
        raise TimelineContractError("BOUNDARIES_TOO_MANY",
                                    f"boundaries {len(boundaries_ms)} > 上限 {MAX_BOUNDARIES}")
    if len(grid_ms) > max_grid:
        raise TimelineContractError(too_many, f"{grid_name} {len(grid_ms)} > 上限 {max_grid}")
    tol = _require_tolerance(tolerance_ms, "tolerance_ms")
    bounds = [_strict_int(b, "boundaries[i]") for b in boundaries_ms]
    grid = [_strict_int(b, f"{grid_name}[i]") for b in grid_ms]
    if any(b < 0 for b in bounds) or any(g < 0 for g in grid):
        raise TimelineContractError(neg, f"边界/{grid_name} 必 ≥ 0")
    if any(y < x for x, y in zip(grid, grid[1:])):
        raise TimelineContractError(unsorted, f"{grid_name} 必递增")
    mapping: list[dict[str, Any]] = []
    for b in bounds:
        nearest = _nearest_sorted(grid, b)
        delta = abs(grid[nearest] - b)
        if delta > tol:
            raise TimelineContractError(
                out_of_tol,
                f"切镜边界 {b}ms @ {timecode_ms(b)} 超容差 {tol}ms："
                f"最近{label} #{nearest} @ {grid[nearest]}ms（差 {delta}ms）")
        mapping.append({"boundary_ms": b, index_key: nearest, value_key: grid[nearest],
                        "delta_ms": delta})
    return {"mapping": mapping, "tolerance_ms": tol}


def align_cuts_to_beats(boundaries_ms: Any, beats_ms: Any, *,
                        tolerance_ms: int) -> dict[str, Any]:
    """G5：MV 切镜边界吸附节拍网格（超容差 fail-closed 回报最近节拍；bisect，有上限）。"""
    return _align(boundaries_ms, beats_ms, tolerance_ms, empty="BEATS_EMPTY",
                  neg="BEATS_NEGATIVE", unsorted="BEATS_UNSORTED", too_many="BEATS_TOO_MANY",
                  out_of_tol="BEAT_OUT_OF_TOLERANCE", grid_name="beats", index_key="beat_index",
                  value_key="beat_ms", max_grid=MAX_BEATS, label="节拍")


def align_cuts_to_phrases(boundaries_ms: Any, phrase_boundaries_ms: Any, *,
                          tolerance_ms: int) -> dict[str, Any]:
    """G5：MV 乐句边界对齐（与节拍同契约；码别 PHRASE_*）。"""
    return _align(boundaries_ms, phrase_boundaries_ms, tolerance_ms, empty="PHRASES_EMPTY",
                  neg="PHRASES_NEGATIVE", unsorted="PHRASES_UNSORTED",
                  too_many="PHRASES_TOO_MANY", out_of_tol="PHRASE_OUT_OF_TOLERANCE",
                  grid_name="phrase_boundaries", index_key="phrase_index",
                  value_key="phrase_ms", max_grid=MAX_BEATS, label="乐句")


def serialize_timeline(timeline: dict[str, Any]) -> dict[str, Any]:
    """G1：canonical JSON 序列化＋sha256 指纹（>180s 时间轴序列化合约）。"""
    if not isinstance(timeline, dict) or "clips" not in timeline:
        raise TimelineContractError("INVALID_TIMELINE", "timeline 缺 clips")
    payload = {"total_ms": timeline.get("total_ms"),
               "clips": timeline["clips"]}
    try:
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                               ensure_ascii=True, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise TimelineContractError("INVALID_TIMELINE", f"timeline 不可序列化（含 NaN／inf 或非 JSON 型別）：{exc}") from exc
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return {"json": canonical, "sha256": digest,
            "total_ms": timeline.get("total_ms")}


def deserialize_timeline(blob: dict[str, Any]) -> dict[str, Any]:
    """序列化往返验证（与 serialize 等验证；sha256 不符必拒）。"""
    if not isinstance(blob, dict) or "json" not in blob or "sha256" not in blob:
        raise TimelineContractError("INVALID_BLOB", "blob 必含 json/sha256")
    canonical = blob["json"]
    if not isinstance(canonical, str):
        raise TimelineContractError("INVALID_BLOB", "json 必为字串")
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    if digest != blob["sha256"]:
        raise TimelineContractError("SHA256_MISMATCH",
                                    f"指纹不符：{digest} != {blob['sha256']}")
    def _reject_constant(name: str) -> None:
        raise ValueError(f"非標準 JSON 常數 {name}")

    try:
        data = json.loads(canonical, parse_constant=_reject_constant)
    except (json.JSONDecodeError, ValueError, RecursionError) as exc:
        raise TimelineContractError("INVALID_JSON", f"非法 JSON：{exc}") from exc
    if not isinstance(data, dict) or "clips" not in data:
        raise TimelineContractError("INVALID_TIMELINE", "反序列化缺 clips")
    _reverify_timeline(data)
    return data


_DERIVED_KEYS = ("duration_ms", "timeline_end_ms", "text")


def _reverify_timeline(data: dict[str, Any]) -> None:
    """重驗反序列化的 clips：每個 clip 還原為輸入形式經 validate_clip，必與存檔內容逐欄相等。"""
    clips = data.get("clips")
    if not isinstance(clips, list) or not clips:
        raise TimelineContractError("INVALID_TIMELINE", "clips 必為非空 list")
    if len(clips) > MAX_CLIPS:
        raise TimelineContractError("CLIPS_TOO_MANY", f"clip 数 {len(clips)} > 上限 {MAX_CLIPS}")
    for i, stored in enumerate(clips):
        if not isinstance(stored, dict):
            raise TimelineContractError("CLIP_NOT_OBJECT", f"clips[{i}] 必为 object")
        raw = {k: v for k, v in stored.items() if k not in _DERIVED_KEYS}
        try:
            fresh = validate_clip(raw, i)
        except (OverflowError, RecursionError) as exc:
            raise TimelineContractError("INVALID_TIMELINE", f"clips[{i}] 驗證失敗：{exc}") from None
        if fresh != stored:
            raise TimelineContractError(
                "CLIP_TAMPERED", f"clips[{i}] 與重驗結果不符（衍生欄位或內容被改）")
    enabled = [c for c in clips if c["enabled"]]
    if not enabled:
        raise TimelineContractError("NO_ENABLED_CLIPS", "无 enabled clip")
    total = max(c["timeline_end_ms"] for c in enabled)
    if data.get("total_ms") != total or isinstance(data.get("total_ms"), bool):
        raise TimelineContractError("TOTAL_MISMATCH", f"total_ms={data.get('total_ms')!r} ≠ 重算 {total}")


_ORM_ATTRS = ("track_kind", "track_index", "shot_ref", "clip_ref", "source_version", "media_ref",
              "source_in_ms", "source_out_ms", "timeline_start_ms", "transition",
              "transition_duration_ms", "label", "enabled", "properties")


def clip_from_orm(clip: Any) -> dict[str, Any]:
    """D1：把真實 models_timeline_v3.TimelineClip 轉合約輸入（保留 clip_ref/source_version）。

    尚未 flush 的物件其欄位預設為 None，依模型 column default 補（track_index=1、
    transition=cut、transition_duration_ms=0、enabled=True、properties={}、字串=""）；
    必填數值（source_in／out、timeline_start）為 None 時拒絕（INVALID_INT）。
    """
    missing = [a for a in _ORM_ATTRS if not hasattr(clip, a)]
    if missing:
        raise TimelineContractError("ORM_CLIP_INVALID", f"物件缺 TimelineClip 欄位：{missing}")

    def val(name: str, default: Any) -> Any:
        v = getattr(clip, name)
        return default if v is None else v

    props = val("properties", {})
    if not isinstance(props, dict):
        raise TimelineContractError("INVALID_PROPERTIES", "ORM properties 必為 dict")
    return {
        "track_kind": clip.track_kind,
        "track_index": val("track_index", 1),
        "shot_ref": val("shot_ref", ""),
        "clip_ref": val("clip_ref", ""),
        "source_version": val("source_version", ""),
        "media_ref": val("media_ref", ""),
        "source_in_ms": clip.source_in_ms,
        "source_out_ms": clip.source_out_ms,
        "timeline_start_ms": clip.timeline_start_ms,
        "transition": val("transition", "cut"),
        "transition_duration_ms": val("transition_duration_ms", 0),
        "label": val("label", ""),
        "enabled": val("enabled", True),
        "properties": dict(props),
    }


def clip_from_manifest(clip: dict[str, Any]) -> dict[str, Any]:
    """D1：把 pin manifest clip dict（timeline_v3._manifest_clip 輸出）轉合約輸入。

    只輸出 CLIP_KEYS 欄位（duration_ms/timeline_end_ms 為衍生欄，不塞入），保留
    clip_ref/source_version；duration 與 timeline_end_ms 衝突、非嚴格 int、缺欄皆契約拒絕。
    """
    if not isinstance(clip, dict):
        raise TimelineContractError("MANIFEST_CLIP_NOT_OBJECT", "manifest clip 必为 object")
    allowed = CLIP_KEYS | {"duration_ms", "timeline_end_ms"}
    extra = set(clip) - allowed
    if extra:
        raise TimelineContractError("SCHEMA_EXTRA_KEYS", f"manifest clip 未知鍵：{sorted(extra)}")
    if "track_kind" not in clip:
        raise TimelineContractError("INVALID_TRACK_KIND", "manifest clip 缺 track_kind")
    start = _strict_int(clip.get("timeline_start_ms", 0), "manifest.timeline_start_ms")
    src_in = _strict_int(clip.get("source_in_ms", 0), "manifest.source_in_ms")
    if "source_out_ms" in clip:
        src_out = _strict_int(clip["source_out_ms"], "manifest.source_out_ms")
        duration = src_out - src_in
    else:
        duration = None
        src_out = None
    if clip.get("duration_ms") is not None:
        declared = _strict_int(clip["duration_ms"], "manifest.duration_ms")
        if duration is not None and declared != duration:
            raise TimelineContractError("MANIFEST_DURATION_MISMATCH",
                                        f"duration_ms={declared} ≠ source_out−source_in={duration}")
        duration = declared
    if clip.get("timeline_end_ms") is not None:
        end = _strict_int(clip["timeline_end_ms"], "manifest.timeline_end_ms")
        if duration is not None and end - start != duration:
            raise TimelineContractError("MANIFEST_DURATION_MISMATCH",
                                        f"timeline_end_ms={end} 與 duration={duration} 不符")
        duration = end - start
    if duration is None:
        raise TimelineContractError("MANIFEST_DURATION_MISSING",
                                    "manifest clip 缺 source_out_ms／duration_ms／timeline_end_ms")
    if duration <= 0:
        raise TimelineContractError("MANIFEST_DURATION_INVALID", f"manifest clip duration={duration}")
    return {
        "track_kind": clip["track_kind"],
        "track_index": clip.get("track_index", 1),
        "shot_ref": clip.get("shot_ref", ""),
        "clip_ref": clip.get("clip_ref", ""),
        "source_version": clip.get("source_version", ""),
        "media_ref": clip.get("media_ref", ""),
        "source_in_ms": src_in,
        "source_out_ms": src_in + duration,
        "timeline_start_ms": start,
        "transition": clip.get("transition", "cut"),
        "transition_duration_ms": clip.get("transition_duration_ms", 0),
        "label": clip.get("label", ""),
        "enabled": clip.get("enabled", True),
        "properties": clip.get("properties") or {},
    }


def timeline_from_orm(clips: Any) -> dict[str, Any]:
    """以真實 ORM TimelineClip 清單（或 TimelineCut，取其 .clips）建構＋驗證合約（G1）。"""
    if not isinstance(clips, (list, tuple)) and hasattr(clips, "clips"):
        clips = list(clips.clips)
    if not isinstance(clips, (list, tuple)):
        raise TimelineContractError("CLIPS_NOT_LIST", "clips 必为 list")
    return build_and_validate_timeline([clip_from_orm(c) for c in clips])


def timeline_from_manifest(clips: Any) -> dict[str, Any]:
    """以真實 _manifest_clip 輸出（clip dict 清單，或含 "clips" 的完整 pin manifest）建構＋驗證合約（G1）。"""
    if isinstance(clips, dict) and isinstance(clips.get("clips"), list):
        clips = clips["clips"]
    if not isinstance(clips, (list, tuple)):
        raise TimelineContractError("CLIPS_NOT_LIST", "clips 必为 list")
    return build_and_validate_timeline([clip_from_manifest(c) for c in clips])


__all__ = ["TimelineContractError", "build_and_validate_timeline",
           "validate_av_alignment", "validate_subtitles", "validate_transitions",
           "align_cuts_to_beats", "align_cuts_to_phrases", "serialize_timeline",
           "deserialize_timeline", "validate_clip", "timecode_ms",
           "clip_from_orm", "clip_from_manifest", "timeline_from_orm", "timeline_from_manifest",
           "MIN_TOTAL_SEC", "DEFAULT_AV_TOLERANCE_MS", "DEFAULT_MIN_VISIBLE_MS",
           "TRANSITIONS", "TRANSITION_ALIASES", "TRACK_KINDS", "MAX_CLIPS",
           "MAX_CLIP_DURATION_MS", "MAX_PROPERTIES_DEPTH", "MAX_BOUNDARIES", "MAX_BEATS",
           "MAX_MEDIA_REF_LEN", "MAX_LABEL_LEN", "MAX_REF_LEN", "MAX_INT_FIELD", "MAX_SUBTITLE_TEXT_LEN", "CLIP_KEYS"]