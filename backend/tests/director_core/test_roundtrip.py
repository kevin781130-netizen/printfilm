"""K01-P1-1：production shot 經 B→A→B（含 ShotContract model_dump）完整往返後 back == prod。

P1-1：contract 經 ``ShotContract.model_validate(...).model_dump(mode="json")`` 會補出
30 餘個 None/[] 預設欄位；contract_to_production 不得把這些「原 production 沒有的
空欄位」寫進 ``shot["director_core"]``（exclude_defaults 語意：只寫回非預設值）。
"""
from __future__ import annotations

from typing import Any

import pytest

from app.director_core import adapters
from app.director_core.contract import ShotContract


def full_roundtrip(prod: dict[str, Any]) -> dict[str, Any]:
    """B（production_to_contract）→ A（ShotContract 驗證＋model_dump）→ B（contract_to_production）。"""
    contract = adapters.production_to_contract(prod)
    dumped = ShotContract.model_validate(contract).model_dump(mode="json")
    return adapters.contract_to_production(dumped)


def _prod_shots() -> dict[str, dict[str, Any]]:
    return {
        "minimal": {
            "shot_id": "shot_rt_min", "project_id": 7, "revision": 3,
        },
        "mapped_keys": {
            "shot_id": "shot_rt_mapped", "project_id": 1, "revision": 1,
            "target_duration_sec": 12.5, "camera": "legacy-cam",
            "approval_status": "approved", "execution_mode": {"model": "seedance"},
            "custom_field": {"a": 1},
        },
        "partial_core": {
            "shot_id": "shot_rt_core", "project_id": 2, "revision": 5,
            "director_core": {
                "dialogue": "hi", "character_refs": ["legacy:characters:1"],
                "generation_profile": {"engine": "seedance", "steps": 30},
                "locked_fields": ["dialogue"], "performance": {"intent": "look_left"},
            },
        },
        "frames_consistent": {
            "shot_id": "shot_rt_frames", "project_id": 4, "revision": 2,
            "target_duration_sec": 2.0,
            "director_core": {"start_frame": 0, "end_frame": 48, "fps": 24},
        },
        "extra_keys": {
            "shot_id": "shot_rt_extra", "project_id": 9, "revision": 11,
            "notes": "keep me", "tags": ["x", "y"],
            "nested": {"deep": {"list": [1, 2, {"z": None}]}},
        },
        "rich_production": {
            "shot_id": "shot_rt_rich", "project_id": 3, "revision": 8,
            "target_duration_sec": 6.0, "camera": "close_up", "approval_status": "approved",
            "execution_mode": "image", "title": "開場",
            "previs": {"sha256": "a" * 64, "scene": {"objects": []}},
            "director_core": {"dialogue": "narration", "visual_style": "noir"},
        },
    }


@pytest.mark.parametrize("make", sorted(_prod_shots()), ids=sorted(_prod_shots()))
def test_full_roundtrip_back_equals_prod(make: str):
    prod = _prod_shots()[make]
    assert full_roundtrip(prod) == prod


def test_roundtrip_does_not_inflate_director_core_with_default_fields():
    """空 production shot 往返後不得膨脹出 director_core（30 餘個 None/[] 預設欄位）。"""
    prod = {"shot_id": "shot_rt_junk", "project_id": 2, "revision": 1}
    back = full_roundtrip(prod)
    assert "director_core" not in back
    for key in ("episode_id", "character_refs", "locked_fields", "dialogue", "title", "order"):
        contract = adapters.production_to_contract(prod)
        dumped = ShotContract.model_validate(contract).model_dump(mode="json")
        assert key in dumped  # model_dump 仍補出預設欄位（contract 層正常）


def test_pure_dict_roundtrip_still_lossless_without_pydantic():
    """純 dict 往返（不經 model_dump）維持原本無損語意。"""
    prod = _prod_shots()["partial_core"]
    assert adapters.contract_to_production(adapters.production_to_contract(prod)) == prod


def test_frames_without_duration_synthesize_duration_on_roundtrip():
    """contract validator 會推導 duration：往返後多出 target_duration_sec 是推導結果而非預設污染。"""
    prod = {
        "shot_id": "shot_rt_syn", "project_id": 4, "revision": 2,
        "director_core": {"start_frame": 0, "end_frame": 48, "fps": 24},
    }
    back = full_roundtrip(prod)
    assert back == {**prod, "target_duration_sec": 2.0}
