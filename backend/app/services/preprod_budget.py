"""FP180-02 前製預算：鏡長總和檢查（fail-closed）。

鏡長來源（兩條，皆可）：
- production_create_shot.duration（整數或浮點秒）
- DramaEpisodeFragment.duration_sec（整數或浮點秒，nullable）

FP180-A4-FIX1（QA1 F1/F2/F3）：
- F1：總和以 ``math.fsum`` 精確累加（對給定浮點值序列回傳正確捨入的
  精確和，中間不產生逐步累加誤差），不再逐鏡 ``int()`` 截斷；
  門檻 ``MIN_TOTAL_SHOT_LENGTH_SEC=181`` 不放寬。
- F2：NaN／inf／-inf 一律 ``PreprodBudgetError``（統一例外型別，仍 fail-closed）。
- F3：duration 必須 >0；0、負數一律 ``PreprodBudgetError``。

語意決議（Chief 裁決，FP180-A4-WIRE）：空列表＝總長 0，``check_preprod_total_length``
回 ``False``（fail-closed 回缺口），不 raise。已接入：assemble-episode 送審成片
閘門（production_routes.py，render_mp4=True 時總長 <181 → 422 PREPROD_TOTAL_LENGTH_INSUFFICIENT）。
"""
from __future__ import annotations

import math
from typing import Any

MIN_TOTAL_SHOT_LENGTH_SEC = 181


class PreprodBudgetError(ValueError):
    """鏡長缺失或非法時的 fail-closed 錯誤。"""


def _shot_duration(shot: Any) -> float:
    if isinstance(shot, dict):
        value = shot.get("duration", shot.get("duration_sec"))
    else:
        value = getattr(shot, "duration", None)
        if value is None:
            value = getattr(shot, "duration_sec", None)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PreprodBudgetError(f"shot duration missing or invalid: {shot!r}")
    # F2：NaN/inf/-inf 一律 PreprodBudgetError（不讓 float('nan') 比較靜默通過或外洩其他例外）。
    if math.isnan(value) or math.isinf(value):
        raise PreprodBudgetError(f"shot duration must be finite: {value!r}")
    # F3：0 秒鏡無意義，一律拒止（涵蓋負數與 -inf）。
    if value <= 0:
        raise PreprodBudgetError(f"shot duration must be > 0: {value!r}")
    return float(value)


def total_shot_length_sec(shots: Any) -> float:
    """總鏡長秒數（math.fsum 精確累加）；任一 shot 缺 duration/duration_sec 即 raise（fail-closed）。"""
    return math.fsum(_shot_duration(shot) for shot in shots)


def check_preprod_total_length(shots: Any) -> bool:
    """總長 >= MIN_TOTAL_SHOT_LENGTH_SEC 才通過；否則回 False（fail-closed 回缺口）。"""
    return total_shot_length_sec(shots) >= MIN_TOTAL_SHOT_LENGTH_SEC
