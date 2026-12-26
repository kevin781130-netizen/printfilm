"""H3-REF2VA-B1｜劇本 → MiniMax-H3 Ref2VA 10/12/15 秒文戲單元規劃器（純 stdlib、fail-closed）。

字數預算杜絕 IndexTTS-2 語速超時後被迫加速：10s ≤26 字、12s ≤32 字、15s ≤42 字
（只計實義字元，標點與空白不計）。每句必綁 ``speaker_id``（S1/S2）且
``on_screen_speaker`` 必須等於 ``speaker_id``（說話人一定在畫面上）。
"""
from __future__ import annotations

import unicodedata
from typing import Any, Iterable, Mapping

UNIT_CHAR_BUDGET = {10: 26, 12: 32, 15: 42}
SPEAKER_IDS = frozenset({"S1", "S2"})
MAX_LINES = 500


class UnitPlanError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


def count_chars(text: str) -> int:
    """實義字元數：排除空白、標點與符號。"""
    return sum(1 for ch in text if not ch.isspace() and unicodedata.category(ch)[0] not in "PSZC")


def _line(raw: Any, idx: int) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise UnitPlanError("INVALID_LINE", f"line[{idx}] must be a mapping")
    sid = raw.get("speaker_id")
    if sid not in SPEAKER_IDS or type(sid) is not str:
        raise UnitPlanError("INVALID_SPEAKER", f"line[{idx}].speaker_id must be S1 or S2")
    on = raw.get("on_screen_speaker")
    if type(on) is not str or on != sid:
        raise UnitPlanError("SPEAKER_NOT_ON_SCREEN", f"line[{idx}] speaker {sid} must be on screen (got {on!r})")
    text = raw.get("text")
    if type(text) is not str or not text.strip():
        raise UnitPlanError("INVALID_TEXT", f"line[{idx}].text must be a non-empty string")
    if any(unicodedata.category(ch) == "Cc" for ch in text):
        raise UnitPlanError("INVALID_TEXT", f"line[{idx}].text contains control characters")
    n = count_chars(text)
    if n == 0:
        raise UnitPlanError("INVALID_TEXT", f"line[{idx}].text has no speakable characters")
    return {"speaker_id": sid, "on_screen_speaker": on, "text": text.strip(), "chars": n}


def _fit(chars: int, max_unit: int) -> int | None:
    for sec in sorted(UNIT_CHAR_BUDGET):
        if sec <= max_unit and chars <= UNIT_CHAR_BUDGET[sec]:
            return sec
    return None


def plan_units(lines: Any, *, max_unit_sec: Any = 15) -> list[dict[str, Any]]:
    """依序貪婪裝箱；單句超過最大單元預算 fail-closed（要求改寫台詞，禁止加速）。"""
    if type(max_unit_sec) is not int or max_unit_sec not in UNIT_CHAR_BUDGET:
        raise UnitPlanError("INVALID_UNIT_SEC", f"max_unit_sec must be one of {sorted(UNIT_CHAR_BUDGET)}")
    if isinstance(lines, (str, bytes, Mapping)) or not isinstance(lines, Iterable):
        raise UnitPlanError("INVALID_LINES", "lines must be a list")
    items = [_line(r, i) for i, r in enumerate(lines)]
    if not items:
        raise UnitPlanError("EMPTY_SCRIPT", "at least one line is required")
    if len(items) > MAX_LINES:
        raise UnitPlanError("TOO_MANY_LINES", f"{len(items)} lines exceeds {MAX_LINES}")
    cap = UNIT_CHAR_BUDGET[max_unit_sec]
    units: list[list[dict[str, Any]]] = []
    cur: list[dict[str, Any]] = []
    for i, ln in enumerate(items):
        if ln["chars"] > cap:
            raise UnitPlanError(
                "LINE_EXCEEDS_UNIT_BUDGET",
                f"line[{i}] has {ln['chars']} chars > {cap} ({max_unit_sec}s unit); rewrite or split it",
            )
        if cur and sum(x["chars"] for x in cur) + ln["chars"] > cap:
            units.append(cur)
            cur = []
        cur.append(ln)
    units.append(cur)
    out = []
    for n, u in enumerate(units, 1):
        chars = sum(x["chars"] for x in u)
        sec = _fit(chars, max_unit_sec)
        assert sec is not None
        out.append({
            "unit_id": f"U{n:03d}",
            "unit_sec": sec,
            "char_count": chars,
            "char_budget": UNIT_CHAR_BUDGET[sec],
            "speakers": sorted({x["speaker_id"] for x in u}),
            "lines": u,
        })
    return out
