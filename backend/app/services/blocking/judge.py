"""director-blocking-judge 逐鏡判定純函式（H1-H5 硬觸發／S1-S4 硬跳過／加權計分）。

規範來源：``D:\\AI\\skills\\director-blocking-judge\\SKILL.md``（第三節對齊 FILMPRINT）。
輸入為寬鬆的 shot dict 清單（未知鍵忽略、缺鍵取中性預設），輸出為確定性的
逐鏡判定（``WHITEBOX``／``REVIEW``／``SKIP``），**不觸發任何渲染**。

後處理規則：
- 同場（scene_key 相同）連續同判定 ``WHITEBOX`` → 首鏡保留、後續標
  ``merged_with_previous``（省算力：合併成一次白模）；
- 同場 ``WHITEBOX`` 超過 ``MAX_WHITEBOX_PER_SCENE = 3`` → 超出者降 ``REVIEW``
  （reason 加 ``SCENE_WHITEBOX_CAP``）交人決定；
- 前後鏡攝影機側（``camera_side``）不同且未宣告 ``axis_change`` → 強制
  ``REVIEW``（180° 軸線需人工確認，reason 加 ``AXIS_180_SUSPECT``）。
"""
from __future__ import annotations

from typing import Any

VERDICT_WHITEBOX = "WHITEBOX"
VERDICT_REVIEW = "REVIEW"
VERDICT_SKIP = "SKIP"
MAX_WHITEBOX_PER_SCENE = 3

_TRACKING_MOVES = frozenset({"tracking", "arc"})
_LARGE_PUSH_PULL = frozenset({"push", "pull", "truck", "pedestal"})
_STATIC_MOVES = frozenset({"static", "locked", "locked_off", "micro_shake"})
_CLOSE_SIZES = frozenset({"closeup", "cu", "extreme_closeup", "ecu"})
_WIDE_SIZES = frozenset({"wide", "ews", "extreme_wide", "long_shot", "ls"})


def _num(value: Any) -> float:
    return float(value) if type(value) in (int, float) and not isinstance(value, bool) else 0.0


def _normalize(shot: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(shot, dict):
        raise TypeError("each shot must be an object")
    duration = _num(shot.get("duration_sec"))
    move = str(shot.get("camera_move", "static")).strip().lower() or "static"
    magnitude = str(shot.get("move_magnitude", "")).strip().lower()
    on_screen = int(_num(shot.get("on_screen_characters")))
    moving = int(_num(shot.get("moving_characters")))
    size = str(shot.get("shot_size", "")).strip().lower()
    return {
        "shot_id": str(shot.get("shot_id", "")),
        "scene_key": str(shot.get("scene_key", "")).strip(),
        "duration_sec": duration,
        "camera_move": move,
        "move_magnitude": magnitude,
        "on_screen_characters": max(0, on_screen),
        "moving_characters": max(0, moving),
        "shot_size": size,
        "dialogue": shot.get("dialogue") is True or str(shot.get("dialogue", "")).lower() in {"true", "yes"},
        "axis_change": shot.get("axis_change") is True,
        "camera_side": str(shot.get("camera_side", "")).strip().lower(),
        "moving_ots": shot.get("moving_ots") is True,
        "prop_interaction": shot.get("prop_interaction") is True,
        "crowd_crossing": shot.get("crowd_crossing") is True,
        "all_static_locked": shot.get("all_static_locked") is True,
        "pan_tilt": shot.get("pan_tilt") is True or move in {"pan", "tilt"},
        "push_pull": shot.get("push_pull") is True or move in _LARGE_PUSH_PULL,
    }


def _score(normalized: dict[str, Any]) -> int:
    score = 0
    score += 2 * max(0, normalized["moving_characters"])
    if normalized["pan_tilt"]:
        score += 1
    if normalized["push_pull"]:
        score += 1
    if normalized["moving_ots"]:
        score += 2
    if normalized["prop_interaction"]:
        score += 2
    if normalized["duration_sec"] >= 8:
        score += 1
    if normalized["shot_size"] in _WIDE_SIZES and normalized["moving_characters"] >= 1:
        score += 1
    if normalized["crowd_crossing"]:
        score += 2
    if normalized["all_static_locked"]:
        score -= 2
    return score


def judge_shot(shot: dict[str, Any]) -> dict[str, Any]:
    """判定單一鏡頭：硬觸發 → ``WHITEBOX``；硬跳過 → ``SKIP``；否則加權計分。"""
    n = _normalize(shot)
    reasons: list[str] = []
    verdict: str | None = None
    if n["duration_sec"] >= 6:
        verdict, _ = VERDICT_WHITEBOX, reasons.append("H1:duration>=6")
    if verdict is None and n["camera_move"] in _TRACKING_MOVES:
        verdict, _ = VERDICT_WHITEBOX, reasons.append("H2:tracking_or_arc")
    if verdict is None and n["on_screen_characters"] >= 2 and n["moving_characters"] >= 2:
        verdict, _ = VERDICT_WHITEBOX, reasons.append("H3:two_plus_moving")
    if verdict is None and n["axis_change"]:
        verdict, _ = VERDICT_WHITEBOX, reasons.append("H4:axis_change")
    if (verdict is None and n["camera_move"] in _LARGE_PUSH_PULL
            and n["move_magnitude"] in {"large", "heavy"} and n["moving_characters"] >= 1):
        verdict, _ = VERDICT_WHITEBOX, reasons.append("H5:large_push_pull_with_motion")
    if verdict is None and (n["shot_size"] in _CLOSE_SIZES and n["camera_move"] in _STATIC_MOVES
                            and n["moving_characters"] == 0):
        verdict, _ = VERDICT_SKIP, reasons.append("S1:static_closeup")
    if verdict is None and n["dialogue"] and n["on_screen_characters"] <= 2 and n["moving_characters"] == 0:
        verdict, _ = VERDICT_SKIP, reasons.append("S2:static_dialogue")
    if verdict is None and n["on_screen_characters"] == 0:
        verdict, _ = VERDICT_SKIP, reasons.append("S3:empty_or_establishing")
    if verdict is None and 0 < n["duration_sec"] < 2:
        verdict, _ = VERDICT_SKIP, reasons.append("S4:insert_shot")
    if verdict is None:
        score = _score(n)
        verdict = VERDICT_WHITEBOX if score >= 5 else VERDICT_REVIEW if score >= 3 else VERDICT_SKIP
        reasons.append(f"weighted_score={score}")
    return {"shot_id": n["shot_id"], "scene_key": n["scene_key"],
            "verdict": verdict, "reasons": reasons,
            "camera_side": n["camera_side"], "axis_change": n["axis_change"]}


def judge_shots(shots: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """逐鏡判定＋省算力後處理（同場合併、每場上限、180° 軸線嫌疑）。"""
    if not isinstance(shots, list):
        raise TypeError("shots must be a list of shot objects")
    judged = [judge_shot(s) for s in shots]

    # 同場連續 WHITEBOX 合併：首鏡保留，後續標 merged_with_previous。
    prev_scene: str | None = None
    prev_verdict: str | None = None
    for row in judged:
        if (row["verdict"] == VERDICT_WHITEBOX and row["scene_key"]
                and row["scene_key"] == prev_scene and prev_verdict == VERDICT_WHITEBOX):
            row["merged_with_previous"] = True
            row["reasons"].append("same_scene_consecutive_whitebox_merged")
        else:
            row["merged_with_previous"] = False
        prev_scene, prev_verdict = row["scene_key"] or prev_scene, row["verdict"]

    # 每場 WHITEBOX 上限（合併視為一次）：超出 → REVIEW 交人。
    counts: dict[str, int] = {}
    for row in judged:
        if row["verdict"] != VERDICT_WHITEBOX:
            continue
        scene = row["scene_key"]
        counts[scene] = counts.get(scene, 0) + 1
        if scene and counts[scene] > MAX_WHITEBOX_PER_SCENE:
            row["verdict"] = VERDICT_REVIEW
            row["reasons"].append("SCENE_WHITEBOX_CAP")

    # 180° 軸線：相鄰鏡 camera_side 相異且未宣告 axis_change → REVIEW。
    prev_side = ""
    for index, row in enumerate(judged):
        side = row.get("camera_side") or ""
        if index and side and prev_side and side != prev_side and not row.get("axis_change"):
            if row["verdict"] != VERDICT_WHITEBOX:
                row["verdict"] = VERDICT_REVIEW
                row["reasons"].append("AXIS_180_SUSPECT")
            else:
                row["reasons"].append("AXIS_180_SUSPECT_NOTED")
        prev_side = side or prev_side
    return judged


__all__ = ["judge_shots", "judge_shot", "VERDICT_WHITEBOX", "VERDICT_REVIEW", "VERDICT_SKIP",
           "MAX_WHITEBOX_PER_SCENE"]
