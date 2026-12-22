import pytest
from types import SimpleNamespace

from app.services.preprod_budget import (
    MIN_TOTAL_SHOT_LENGTH_SEC,
    PreprodBudgetError,
    check_preprod_total_length,
    total_shot_length_sec,
)


def test_total_meets_minimum():
    shots = [{"duration": 90}, SimpleNamespace(duration=91)]
    assert total_shot_length_sec(shots) == MIN_TOTAL_SHOT_LENGTH_SEC
    assert check_preprod_total_length(shots) is True


def test_total_below_minimum_fails():
    shots = [{"duration": 90}, {"duration": 90}]
    assert check_preprod_total_length(shots) is False


def test_missing_duration_fails_closed():
    with pytest.raises(PreprodBudgetError):
        check_preprod_total_length([{"title": "no duration"}])


def test_duration_sec_supported():
    shots = [SimpleNamespace(duration_sec=100), {"duration_sec": 81}]
    assert total_shot_length_sec(shots) == MIN_TOTAL_SHOT_LENGTH_SEC
    assert check_preprod_total_length(shots) is True


# ---------------------------------------------------------------------------
# FP180-A4-FIX1（只追加）：F1 浮點精確累加、F2 NaN/inf 統一例外、F3 0 秒拒止
# ---------------------------------------------------------------------------


def test_f1_float_durations_not_truncated():
    # 90.5+90.5 真值 181.0：修復前逐鏡 int() 截斷成 90+90=180 → False（誤判）
    shots = [{"duration": 90.5}, {"duration": 90.5}]
    assert total_shot_length_sec(shots) == 181.0
    assert check_preprod_total_length(shots) is True
    # 90.6+90.6 真值 181.2
    shots2 = [{"duration": 90.6}, {"duration": 90.6}]
    assert total_shot_length_sec(shots2) == 181.2
    assert check_preprod_total_length(shots2) is True


def test_f1_float_threshold_boundaries():
    assert check_preprod_total_length([{"duration": 180.99}]) is False
    assert check_preprod_total_length([{"duration": 181}]) is True
    assert check_preprod_total_length([{"duration": 181.01}]) is True


def test_f1_fsum_no_accumulation_drift():
    # 0.1 的浮點近似 ×1810：fsum 精確捨入得 ≥181（naive 逐鏡截斷會得 0 → False）
    many = [{"duration": 0.1}] * 1810
    total = total_shot_length_sec(many)
    assert total >= MIN_TOTAL_SHOT_LENGTH_SEC
    assert check_preprod_total_length(many) is True
    # 1800 鏡 0.1s＝真值 180.x 仍低於門檻 → False（門檻未放寬）
    assert check_preprod_total_length([{"duration": 0.1}] * 1800) is False


def test_f2_nan_rejected_as_preprod_budget_error():
    with pytest.raises(PreprodBudgetError):
        check_preprod_total_length([{"duration": float("nan")}])
    with pytest.raises(PreprodBudgetError):
        check_preprod_total_length([SimpleNamespace(duration_sec=float("nan"))])


def test_f2_inf_and_neg_inf_rejected():
    with pytest.raises(PreprodBudgetError):
        check_preprod_total_length([{"duration": float("inf")}])
    with pytest.raises(PreprodBudgetError):
        check_preprod_total_length([{"duration": float("-inf")}])
    with pytest.raises(PreprodBudgetError):
        total_shot_length_sec([SimpleNamespace(duration=float("-inf"))])


def test_f3_zero_duration_rejected():
    with pytest.raises(PreprodBudgetError):
        check_preprod_total_length([{"duration": 0}])
    # 混合串列中夾 0 秒鏡也必須拒（不得靜默忽略）
    with pytest.raises(PreprodBudgetError):
        check_preprod_total_length([{"duration": 0}, {"duration": 181}])


def test_f3_negative_duration_rejected():
    with pytest.raises(PreprodBudgetError):
        check_preprod_total_length([{"duration": -1}])


def test_f3_bool_duration_rejected():
    with pytest.raises(PreprodBudgetError):
        check_preprod_total_length([{"duration": True}])


def test_empty_shots_below_threshold_no_raise():
    assert total_shot_length_sec([]) == 0
    assert check_preprod_total_length([]) is False


def test_missing_duration_on_object_fails_closed():
    with pytest.raises(PreprodBudgetError):
        check_preprod_total_length([SimpleNamespace(title="no duration here")])
