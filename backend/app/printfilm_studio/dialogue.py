"""H3-3：對白（<d>／(S1) 說話者）與跨切連戲（<scenetrans>）——純函式、fail-closed、零 I/O。

規格來源（grounded）：MINIMAX_H3_FUSION_PLAN.md S-d3、MINIMAX_H3_DIRECTOR_WORKFLOW_RESEARCH.md
（官方 base-en.txt：對白用 `<d>`、說話者用 `(S1)`；官方 ref-en.txt：多鏡切換以 `<scenetrans>` 明寫場景連續性）。
**最小假設**（官方逐字格式未取得，已於報告標記）：說話者 ID 為 S1–S9；單句 ≤300 字、每鏡 ≤20 句；
起訖秒數可選、須成對、依序不重疊且不超出鏡頭時長；渲染為 `(S1)<d>文字</d>` 每句一行、
`<scenetrans>文字</scenetrans>` 一行，附在六段之後；文字禁含 `<`／`>` 以免破壞標記。
"""
from __future__ import annotations

import math
import re
from typing import Any

MAX_LINES = 20
MAX_LINE_CHARS = 300
MAX_SCENETRANS_CHARS = 1000
_SPEAKER_RE = re.compile(r"^S[1-9]$")
_LINE_KEYS = {"speaker", "text"}
_TIMING_KEYS = {"start_sec", "end_sec"}
_CONTINUITY_KEYS = {"follows_shot_id", "scenetrans"}
# W3115：scenetrans 禁換行（與對白單句同理，換行可偽造 `## summary` 等標頭）。
SCENETRANS_LINE_INVALID = "SCENETRANS_LINE_INVALID"      # 寫入／重驗：422
CONTINUITY_INVALID_STORED = "CONTINUITY_INVALID_STORED"  # 渲染層：已存連戲文字損壞／含換行 → 409（對稱 DIALOGUE_INVALID_STORED）


class DialogueError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def _clean_text(value: Any, max_len: int, *, allow_newline: bool = True) -> str | None:
    """合法＝非空白字串、≤上限、僅可列印字元（Tab 允許；換行僅 allow_newline）、不含 `<` `>`；回 strip 後文字，否則 None。

    W3030（P3-1）：對白單句 allow_newline=False——換行會偽造 `## summary` 標頭並破壞「每句一行」（A4）。
    """
    if type(value) is not str or not value.strip() or len(value) > max_len:
        return None
    allowed = "\n\t" if allow_newline else "\t"
    if any(c in "<>" or not (c.isprintable() or c in allowed) for c in value):
        return None
    return value.strip()


def _seconds(value: Any) -> float | None:
    if type(value) not in (int, float) or not math.isfinite(value):
        return None
    return float(value)


def coerce_dialogue(value: Any, duration_sec: float | None) -> list[dict[str, Any]]:
    """驗證並正規化對白列；`[]` 為明確清空。任一句非法 → 整組拒收。"""
    if type(value) is not list or len(value) > MAX_LINES:
        raise DialogueError("DIALOGUE_INVALID", f"dialogue must be a list of at most {MAX_LINES} lines")
    out: list[dict[str, Any]] = []
    prev_end: float | None = None
    for line in value:
        if type(line) is not dict or not _LINE_KEYS <= set(line) or not set(line) <= _LINE_KEYS | _TIMING_KEYS:
            raise DialogueError("DIALOGUE_LINE_INVALID", "each line requires speaker and text (optional start_sec/end_sec)")
        speaker = line["speaker"]
        if type(speaker) is not str or not _SPEAKER_RE.fullmatch(speaker):
            raise DialogueError("DIALOGUE_LINE_INVALID", "speaker must be S1–S9")
        text = _clean_text(line["text"], MAX_LINE_CHARS, allow_newline=False)
        if text is None:
            raise DialogueError(
                "DIALOGUE_LINE_INVALID",
                f"text must be 1–{MAX_LINE_CHARS} printable single-line characters without < or >")
        row: dict[str, Any] = {"speaker": speaker, "text": text}
        timing = set(line) & _TIMING_KEYS
        if timing:
            if timing != _TIMING_KEYS:
                raise DialogueError("DIALOGUE_TIMING_INVALID", "start_sec and end_sec must be given together")
            start, end = _seconds(line["start_sec"]), _seconds(line["end_sec"])
            if start is None or end is None or start < 0 or end <= start:
                raise DialogueError("DIALOGUE_TIMING_INVALID", "require 0 <= start_sec < end_sec")
            if duration_sec is not None and end > duration_sec:
                raise DialogueError("DIALOGUE_TIMING_INVALID", f"end_sec exceeds shot duration {duration_sec}s")
            if prev_end is not None and start < prev_end:
                raise DialogueError("DIALOGUE_TIMING_INVALID", "timed lines must be in order and must not overlap")
            prev_end = end
            row["start_sec"], row["end_sec"] = start, end
        out.append(row)
    return out


def coerce_continuity(value: Any, shots: dict[str, Any], shot_id: str) -> dict[str, str] | None:
    """驗證跨切連戲；`{}` 為明確清空（回 None）。follows_shot_id 必須是存在且順序在前的鏡頭。"""
    if type(value) is not dict:
        raise DialogueError("CONTINUITY_INVALID", "continuity must be an object")
    if not value:
        return None
    if set(value) != _CONTINUITY_KEYS or type(value["follows_shot_id"]) is not str:
        raise DialogueError("CONTINUITY_INVALID", "continuity requires exactly follows_shot_id and scenetrans")
    raw_text = value["scenetrans"]
    if type(raw_text) is str and ("\n" in raw_text or "\r" in raw_text):
        raise DialogueError(
            SCENETRANS_LINE_INVALID, f"scenetrans must be a single line (no line breaks), 1–{MAX_SCENETRANS_CHARS} characters")
    text = _clean_text(raw_text, MAX_SCENETRANS_CHARS, allow_newline=False)
    if text is None:
        raise DialogueError(
            "CONTINUITY_INVALID", f"scenetrans must be 1–{MAX_SCENETRANS_CHARS} printable characters without < or >")
    target = shots.get(value["follows_shot_id"])
    if not isinstance(target, dict):
        raise DialogueError("CONTINUITY_SHOT_NOT_FOUND", f"shot {value['follows_shot_id']!r} does not exist")
    if not _precedes(target, shots.get(shot_id)):
        raise DialogueError("CONTINUITY_ORDER_INVALID", "follows_shot_id must be an earlier shot")
    return {"follows_shot_id": value["follows_shot_id"], "scenetrans": text}


def _precedes(earlier: Any, later: Any) -> bool:
    a = earlier.get("order") if isinstance(earlier, dict) else None
    b = later.get("order") if isinstance(later, dict) else None
    return type(a) is int and type(b) is int and a < b


def dialogue_view(shot: dict[str, Any]) -> dict[str, Any]:
    raw = shot.get("dialogue") if isinstance(shot, dict) else None
    if raw is None:
        return {"status": "not_built", "lines": []}
    try:
        # W3030：以鏡頭現行時長重驗（時長被縮短而對白超時 → invalid，不假裝 ready）。
        return {"status": "ready", "lines": coerce_dialogue(raw, shot.get("target_duration_sec"))}
    except DialogueError:
        return {"status": "invalid", "lines": []}


def continuity_view(shot: dict[str, Any], shots: dict[str, Any], shot_id: str) -> dict[str, Any]:
    raw = shot.get("continuity") if isinstance(shot, dict) else None
    if raw is None:
        return {"status": "not_built", "follows_shot_id": None, "scenetrans": None}
    try:
        value = coerce_continuity(raw, shots, shot_id)
    except DialogueError:
        return {"status": "invalid", "follows_shot_id": None, "scenetrans": None}
    if value is None:
        return {"status": "not_built", "follows_shot_id": None, "scenetrans": None}
    return {"status": "ready", **value}


def render_dialogue_block(shot: dict[str, Any], shots: dict[str, Any], shot_id: str) -> str:
    """附在六段之後的對白＋連戲文字；兩者皆無則回空字串（H3-2 輸出逐位元組不變）。"""
    parts: list[str] = []
    if shot.get("dialogue") is not None:
        try:
            # W3030（P2 渲染層防禦）：以鏡頭現行 target_duration_sec 重驗已存對白；超時或損壞一律拒絕，不輸出半成品。
            lines = coerce_dialogue(shot["dialogue"], shot.get("target_duration_sec"))
        except DialogueError:
            raise DialogueError(
                "DIALOGUE_INVALID_STORED",
                "stored dialogue is corrupted or exceeds the shot duration; re-save it") from None
        if lines:
            parts.append("\n".join(f"({ln['speaker']})<d>{ln['text']}</d>" for ln in lines))
    if shot.get("continuity") is not None:
        try:
            value = coerce_continuity(shot["continuity"], shots, shot_id)
        except DialogueError as exc:
            if exc.code in (SCENETRANS_LINE_INVALID, "CONTINUITY_INVALID"):
                # W3115：已存連戲文字損壞或含換行（可偽造標頭）→ 不輸出半成品。
                raise DialogueError(
                    CONTINUITY_INVALID_STORED,
                    "stored continuity text is corrupted or contains line breaks; re-save or clear it") from None
            raise DialogueError(
                "CONTINUITY_BROKEN", "continuity target is missing or no longer earlier; re-link it") from None
        if value is not None:
            parts.append(f"<scenetrans>{value['scenetrans']}</scenetrans>")
    return "".join(f"\n{p}\n" for p in parts)
