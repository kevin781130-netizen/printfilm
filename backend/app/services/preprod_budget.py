"""FP180-02 前製預算：鏡長總和檢查（fail-closed）。

鏡長來源（兩條，皆可）：
- production_create_shot.duration（整數秒）
- DramaEpisodeFragment.duration_sec（整數秒，nullable）
"""
from __future__ import annotations

from typing import Any

MIN_TOTAL_SHOT_LENGTH_SEC = 181


class PreprodBudgetError(ValueError):
    """鏡長缺失或非法時的 fail-closed 錯誤。"""


def _shot_duration(shot: Any) -> int:
    if isinstance(shot, dict):
        value = shot.get("duration", shot.get("duration_sec"))
    else:
        value = getattr(shot, "duration", None)
        if value is None:
            value = getattr(shot, "duration_sec", None)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PreprodBudgetError(f"shot duration missing or invalid: {shot!r}")
    if value < 0:
        raise PreprodBudgetError(f"shot duration must be >= 0: {value!r}")
    return int(value)


def total_shot_length_sec(shots: Any) -> int:
    """總鏡長秒數；任一 shot 缺 duration/duration_sec 即 raise（fail-closed）。"""
    total = 0
    for shot in shots:
        total += _shot_duration(shot)
    return total


def check_preprod_total_length(shots: Any) -> bool:
    """總長 >= MIN_TOTAL_SHOT_LENGTH_SEC 才通過；否則回 False（fail-closed 回缺口）。"""
    return total_shot_length_sec(shots) >= MIN_TOTAL_SHOT_LENGTH_SEC
