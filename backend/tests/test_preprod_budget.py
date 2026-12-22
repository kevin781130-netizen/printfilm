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
