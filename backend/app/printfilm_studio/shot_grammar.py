"""H3-1：節拍表＋鏡位三維（鏡頭大小／機位角度／運鏡）——純函式、fail-closed、零 I/O。

* 鏡位三維各自獨立欄位（不混成一句）：shot_size／camera_angle／camera_movement；非法值一律拒收（穩定錯誤碼）。
* 節拍表 ``production.beats``：缺表＝「未建表」（status=not_built），絕不以空陣列假裝已完成；
  鏡頭以 ``beat_id`` 回溯所屬節拍，引用不存在的節拍一律拒絕。
"""
from __future__ import annotations

import math
import re
from typing import Any

# 值（穩定 id）→ 中文標籤。標籤只供顯示；契約以 id 為準。
SHOT_SIZES = {"close_up": "特寫", "medium_close": "近景", "medium": "中景", "wide": "全景"}
CAMERA_ANGLES = {"high": "俯", "low": "仰", "eye_level": "平", "dutch": "荷蘭角"}
CAMERA_MOVEMENTS = {"static": "固定", "push_in": "推", "pull_out": "拉", "pan": "搖", "track": "移"}
BEAT_FUNCTIONS = {
    "setup": "鋪陳", "inciting": "事件", "rising": "升高", "turn": "轉折", "climax": "高潮", "resolution": "收束",
}

MAX_BEATS = 200
_BEAT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_BEAT_DURATION_MIN, _BEAT_DURATION_MAX = 0.5, 600.0


class ShotGrammarError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def _choice(value: Any, allowed: dict[str, str], code: str, label: str) -> str:
    # 精確比對：不 strip、不轉大小寫、不接受非字串（避免 1／True／" close_up" 被默默放行）。
    if type(value) is not str or value not in allowed:
        raise ShotGrammarError(code, f"{label} must be one of {sorted(allowed)}")
    return value


def coerce_shot_size(value: Any) -> str:
    return _choice(value, SHOT_SIZES, "INVALID_SHOT_SIZE", "shot_size")


def coerce_camera_angle(value: Any) -> str:
    return _choice(value, CAMERA_ANGLES, "INVALID_CAMERA_ANGLE", "camera_angle")


def coerce_camera_movement(value: Any) -> str:
    return _choice(value, CAMERA_MOVEMENTS, "INVALID_CAMERA_MOVEMENT", "camera_movement")


def coerce_beat_id(value: Any) -> str:
    if type(value) is not str or not _BEAT_ID_RE.fullmatch(value):
        raise ShotGrammarError("INVALID_BEAT_ID", "beat_id must match ^[a-z0-9][a-z0-9_-]{0,31}$")
    return value


def _text(item: dict[str, Any], key: str, max_len: int) -> str:
    value = item.get(key)
    if type(value) is not str or not value.strip() or len(value) > max_len or any(not c.isprintable() for c in value):
        raise ShotGrammarError("BEAT_FIELD_INVALID", f"beat.{key} must be 1–{max_len} printable characters")
    return value.strip()


_BEAT_KEYS = {"beat_id", "sequence", "scene", "summary", "duration_sec", "function", "emotion"}


def normalize_beat_table(beats: Any) -> list[dict[str, Any]]:
    """驗證並正規化節拍表；空表、重複 id／sequence、未知鍵、非法值一律拒絕。"""
    if type(beats) is not list or not beats:
        raise ShotGrammarError("BEAT_TABLE_EMPTY", "beats must be a non-empty list (an empty table is not a built table)")
    if len(beats) > MAX_BEATS:
        raise ShotGrammarError("BEAT_TABLE_TOO_LARGE", f"at most {MAX_BEATS} beats")
    out: list[dict[str, Any]] = []
    ids: set[str] = set()
    seqs: set[int] = set()
    for item in beats:
        if type(item) is not dict or set(item) != _BEAT_KEYS:
            raise ShotGrammarError("BEAT_FIELD_INVALID", f"each beat requires exactly {sorted(_BEAT_KEYS)}")
        beat_id = coerce_beat_id(item["beat_id"])
        seq = item["sequence"]
        if type(seq) is not int or seq < 1:
            raise ShotGrammarError("BEAT_FIELD_INVALID", "beat.sequence must be an integer >= 1")
        dur = item["duration_sec"]
        if type(dur) not in (int, float) or not math.isfinite(dur) or not (_BEAT_DURATION_MIN <= dur <= _BEAT_DURATION_MAX):
            raise ShotGrammarError(
                "BEAT_FIELD_INVALID", f"beat.duration_sec must be within [{_BEAT_DURATION_MIN}, {_BEAT_DURATION_MAX}]")
        function = _choice(item["function"], BEAT_FUNCTIONS, "BEAT_FIELD_INVALID", "beat.function")
        if beat_id in ids or seq in seqs:
            raise ShotGrammarError("BEAT_DUPLICATE", "beat_id and sequence must be unique")
        ids.add(beat_id)
        seqs.add(seq)
        out.append({
            "beat_id": beat_id, "sequence": seq, "scene": _text(item, "scene", 80), "summary": _text(item, "summary", 200),
            "duration_sec": float(dur), "function": function, "emotion": _text(item, "emotion", 40),
        })
    out.sort(key=lambda b: b["sequence"])
    return out


def beat_table_view(production: dict[str, Any]) -> dict[str, Any]:
    """誠實的節拍表狀態：未建表＝not_built；已存但損壞＝invalid（不靜默當作空表）。"""
    raw = production.get("beats") if isinstance(production, dict) else None
    if raw is None:
        return {"status": "not_built", "revision": 0, "beats": []}
    try:
        beats = normalize_beat_table(raw)
    except ShotGrammarError:
        return {"status": "invalid", "revision": int(production.get("beats_revision") or 0), "beats": []}
    return {"status": "ready", "revision": int(production.get("beats_revision") or 0), "beats": beats}


def shot_grammar_complete(shot: dict[str, Any]) -> bool:
    try:
        coerce_shot_size(shot.get("shot_size"))
        coerce_camera_angle(shot.get("camera_angle"))
        coerce_camera_movement(shot.get("camera_movement"))
    except ShotGrammarError:
        return False
    return True


def shot_traceable(shot: dict[str, Any], beat_ids: set[str]) -> bool:
    """可回溯＝三維齊全且 beat_id 指向現行節拍表中的節拍。"""
    return shot_grammar_complete(shot) and type(shot.get("beat_id")) is str and shot["beat_id"] in beat_ids
