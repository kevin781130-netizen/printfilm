"""FP180-A12 CPU 合約測試：角色定稿包／重生影響／H3 槽位分配／relay 驗證模型。

沿用既有真實物件：character_slot_model.SLOT_SPECS（face_closeup 可選槽）、
character_turnaround_service.TurnaroundSpec、reference_bundle.compute_asset_set_digest。
"""
from __future__ import annotations

import pytest

from app.services.character_contract import (
    CharacterContractError,
    allocate_h3_ref_slots,
    build_character_finalization_package,
    build_finalization_packages,
    mark_regeneration_impact,
    validate_relay_settings,
)
from app.services.character_slot_model import OPTIONAL_SLOTS, REQUIRED_SLOTS, SLOT_BY_KEY
from app.services.character_turnaround_service import TurnaroundSpec
from app.services.reference_bundle import compute_asset_set_digest


def _char(**overrides):
    base = {
        "character_id": "c1", "name": "主角",
        "slots": {
            "front": {"version": "v1", "asset_id": "a-front"},
            "side": {"version": "v1", "asset_id": "a-side"},
            "back": {"version": "v1", "asset_id": "a-back"},
            "face_closeup": {"version": "v1", "asset_id": "a-closeup"},
        },
        "voice_version": "voice-7", "costume_version": "v2", "prop_versions": [{"name": "劍", "version": "v1"}],
    }
    base.update(overrides)
    return base


# ---------- K03 槽位語意相容（真實規格物件） ----------

def test_k03_slots_alignment_with_real_specs():
    assert set(REQUIRED_SLOTS) == {"front", "side", "back"}
    assert "face_closeup" in OPTIONAL_SLOTS
    assert SLOT_BY_KEY["face_closeup"]["required"] is False
    assert SLOT_BY_KEY["face_closeup"]["role"] == "identity"


def test_turnaround_spec_shape_compat():
    spec = TurnaroundSpec(project_id=1, character_id="c1", prompt="p",
                          costume_version="v2")
    assert spec.views == ["front", "side", "back"]  # 定稿包三視圖語意與既有 spec 一致


# ---------- 定稿包 ----------

def test_package_ok_and_closeup_optional_semantics():
    pkg = build_character_finalization_package(_char())
    assert pkg["face_closeup_available"] is True
    no_closeup = build_character_finalization_package(
        _char(slots={k: v for k, v in _char()["slots"].items() if k != "face_closeup"}))
    assert no_closeup["face_closeup_available"] is False  # 可選槽缺＝明確標記不拒
    assert no_closeup["slots"]["face_closeup"] is None


def test_package_missing_items_report_character_and_item():
    bad = _char(slots={"front": {"version": "v1"}, "side": {"version": ""},
                       "back": {"version": "v1"}},
                voice_version=None)
    with pytest.raises(CharacterContractError) as ctx:
        build_character_finalization_package(bad)
    assert ctx.value.code == "CHARACTER_INCOMPLETE"
    assert "主角" in str(ctx.value.details["character"])
    joined = " ".join(ctx.value.details["missing"])
    assert "side" in joined and "voice_version" in joined  # side 空版本＋聲線缺；front 僅缺 asset_id 不算缺件


def test_package_duplicates_caps_and_bad_values():
    with pytest.raises(CharacterContractError) as ctx:
        build_finalization_packages([_char(), _char(character_id="c1", name="主角")])
    assert ctx.value.code == "DUPLICATE_CHARACTER"
    with pytest.raises(CharacterContractError):
        build_character_finalization_package(
            _char(slots={**_char()["slots"], "front": {"version": "v" * 300}}))
    with pytest.raises(CharacterContractError):
        build_character_finalization_package(
            _char(slots={**_char()["slots"], "front": {"version": "v1\u200bx"}}))
    with pytest.raises(CharacterContractError):
        build_character_finalization_package(
            _char(slots={**_char()["slots"], "front": {"version": True}}))
    many_props = [{"name": f"p{i}", "version": "v1"} for i in range(33)]
    with pytest.raises(CharacterContractError) as ctx:
        build_character_finalization_package(_char(prop_versions=many_props))
    assert ctx.value.code == "LIMIT_EXCEEDED"


def test_package_digest_compat_with_reference_bundle():
    """定稿包 slots 與 reference_bundle 的 canonical digest 慣例相容（真實函式）。"""
    pkg = build_character_finalization_package(_char())
    slots = {k: {"asset_id": v["asset_id"], "status": "LOCKED"}
             for k, v in pkg["slots"].items() if isinstance(v, dict)}
    digest_a = compute_asset_set_digest(slots)
    digest_b = compute_asset_set_digest(slots)
    assert digest_a == digest_b
    assert digest_a.startswith("sha256:") and len(digest_a) == 64 + len("sha256:")


# ---------- 重生影響範圍 ----------

def test_regen_marks_only_old_version_refs_and_flags_none_when_no_refs():
    pkg = build_character_finalization_package(_char())
    refs = [
        {"ref_key": "shot-01", "character_id": "c1", "view": "front", "version": "v1"},
        {"ref_key": "bundle-digest-x", "character_id": "c1", "view": "side", "version": "v1"},
        {"ref_key": "shot-09", "character_id": "c2", "view": "front", "version": "v1"},
    ]
    out = mark_regeneration_impact(pkg, character_id="c1", view="front",
                                   new_version="v2", downstream_refs=refs)
    assert [a["ref_key"] for a in out["affected"]] == ["shot-01"]
    assert out["affected"][0]["needs_recheck"] is True
    empty = mark_regeneration_impact(pkg, character_id="c1", view="front",
                                     new_version="v2", downstream_refs=[])
    assert empty["affected"] == []


def test_regen_ambiguous_version_and_guards():
    pkg = build_character_finalization_package(_char())
    refs = [
        {"ref_key": "shot-01", "character_id": "c1", "view": "front", "version": "v1"},
        {"ref_key": "shot-01", "character_id": "c1", "view": "front", "version": "v2"},
    ]
    with pytest.raises(CharacterContractError) as ctx:
        mark_regeneration_impact(pkg, character_id="c1", view="front",
                                 new_version="v2", downstream_refs=refs)
    assert ctx.value.code == "AMBIGUOUS_VERSION"
    with pytest.raises(CharacterContractError) as ctx2:
        mark_regeneration_impact(pkg, character_id="c1", view="front",
                                 new_version="v1", downstream_refs=[])
    assert ctx2.value.code == "INVALID_FIELD"
    with pytest.raises(CharacterContractError) as ctx3:
        mark_regeneration_impact(pkg, character_id="c1", view="three_quarter",
                                 new_version="v9", downstream_refs=[])
    assert ctx3.value.code == "INVALID_FIELD"
    other = build_character_finalization_package(_char(character_id="c9"))
    with pytest.raises(CharacterContractError) as ctx4:
        mark_regeneration_impact(other, character_id="c1", view="front",
                                 new_version="v9", downstream_refs=[])
    assert ctx4.value.code == "CHARACTER_MISMATCH"


# ---------- H3 槽位分配（v3 §6.2） ----------

def _pkgs(n):
    return [build_character_finalization_package(
        _char(character_id=f"c{i}", name=f"角色{i}")) for i in range(n)]


def test_slots_1_2_3_person_default_and_upgrade():
    one = allocate_h3_ref_slots(_pkgs(1), tail_frame=True, drive_audio=True)
    assert one["total_media"] == 3  # 每人 front 1：1+tail+drive
    one_up = allocate_h3_ref_slots(_pkgs(1), upgrade_characters=["c0"],
                                   tail_frame=True, drive_audio=True)
    assert one_up["total_media"] == 5  # 升級 +2：3 圖＋tail＋drive（v3 §6.2）
    three = allocate_h3_ref_slots(_pkgs(3))
    assert three["images"] == 3 and three["total_media"] == 3
    upgraded = allocate_h3_ref_slots(_pkgs(3), upgrade_characters=["c0", "c1", "c2"],
                                     tail_frame=True, drive_audio=True)
    assert upgraded["images"] == 9 and upgraded["total_media"] == 11  # 9+tail+drive=11≤12


def test_slots_budget_exceeded_and_upgrade_requires_views():
    with pytest.raises(CharacterContractError) as ctx:
        allocate_h3_ref_slots(_pkgs(3), upgrade_characters=["c0", "c1", "c2"],
                              tail_frame=True, drive_audio=True, ref_videos=3)
    assert ctx.value.code == "SLOT_BUDGET_EXCEEDED"
    assert ctx.value.details["over"]["total"]["used"] == 14  # 9+tail+drive+3視頻=14>12
    with pytest.raises(CharacterContractError) as ctx2:
        allocate_h3_ref_slots(_pkgs(4))
    assert ctx2.value.code == "SLOT_BUDGET_EXCEEDED"
    partial = [{"character_id": "c0", "slots": {"front": {"version": "v1", "asset_id": None}}}]  # 僅 front（呼叫端直給的未完成包）
    with pytest.raises(CharacterContractError) as ctx3:
        allocate_h3_ref_slots(partial, upgrade_characters=["c0"])
    assert ctx3.value.code == "CHARACTER_INCOMPLETE"


def test_slots_rejects_bad_counts_and_mode():
    with pytest.raises(CharacterContractError) as ctx:
        allocate_h3_ref_slots(_pkgs(1), ref_videos=True)
    assert ctx.value.code == "INVALID_FIELD"
    with pytest.raises(CharacterContractError):
        allocate_h3_ref_slots(_pkgs(1), mode="fl2va")


# ---------- relay 設定驗證模型（G4） ----------

def test_relay_settings_validate_and_reject():
    ok = validate_relay_settings({"enabled": True, "segment_sec": 8, "tail_first": True})
    assert ok == {"enabled": True, "segment_sec": 8.0, "tail_first": True}
    for bad in ({"enabled": 1, "segment_sec": 8, "tail_first": True},
                {"enabled": True, "segment_sec": "8", "tail_first": True},
                {"enabled": True, "segment_sec": float("nan"), "tail_first": True},
                {"enabled": True, "segment_sec": 3.9, "tail_first": True},
                {"enabled": True, "segment_sec": 15.1, "tail_first": True},
                {"enabled": True, "segment_sec": 10**400, "tail_first": True},
                None):
        with pytest.raises(CharacterContractError):
            validate_relay_settings(bad)


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
