"""FP180-S4 角色重生影響：委託 A12 mark_regeneration_impact 標 needs_recheck 並
要求重核准，不可串位、重核准綁定新角色版本、版本守衛、核准後旗標清除。"""
from __future__ import annotations

import pytest

from app.services.character_contract import build_character_finalization_package
from app.services.drama.character_finalization import (
    CharacterFinalizationError,
    apply_regeneration,
    approve_shot,
    is_shot_dispatchable,
    reapprove_shot,
)


def _package(cid="char-A", version="v1"):
    return build_character_finalization_package({
        "name": "角色A", "character_id": cid,
        "slots": {"front": {"version": version, "asset_id": "a" * 64},
                  "side": {"version": version, "asset_id": "b" * 64},
                  "back": {"version": version, "asset_id": "c" * 64}},
        "voice_version": "voice-1", "costume_version": "cost-1", "prop_versions": [],
    })


def _shot(shot_id, refs, approval=None):
    return {
        "shot_id": shot_id,
        "character_refs": refs,
        "needs_recheck": False,
        "reapproval_required": False,
        "approval": approval or {"status": "approved", "version": 1},
    }


def _ref(cid="char-A", view="front", version="v1", asset_id=None):
    return {"character_id": cid, "view": view, "version": version, "asset_id": asset_id}


def _regen(shots, *, package=None, new_version="v2", **kwargs):
    return apply_regeneration(package or _package(), shots,
                              character_id="char-A", view="front",
                              new_version=new_version, **kwargs)


def test_character_regen_impact_marks_only_matching_shots():
    shots = [
        _shot("s1", [_ref()]),
        _shot("s2", [_ref(view="side")]),
        _shot("s3", [_ref(cid="char-B")]),
        _shot("s4", [_ref(version="v2")]),
    ]
    result = _regen(shots)
    assert result["affected_shot_ids"] == ["s1"]
    assert result["requires_reapproval"] is True
    assert result["old_version"] == "v1"  # 由定稿包推得，非呼叫者自報
    assert result["new_version"] == "v2"
    by_id = {s["shot_id"]: s for s in result["shots"]}
    assert by_id["s1"]["needs_recheck"] is True
    assert by_id["s1"]["reapproval_required"] is True
    for sid in ("s2", "s3", "s4"):
        assert by_id[sid]["needs_recheck"] is False
        assert by_id[sid]["reapproval_required"] is False
    # 輸入不被原地修改
    assert shots[0]["needs_recheck"] is False


def test_character_regen_impact_no_refs_honest_empty():
    result = _regen([_shot("s1", [_ref(view="back")])])
    assert result["affected_shot_ids"] == []
    assert result["requires_reapproval"] is False


def test_character_regen_impact_same_version_rejected():
    with pytest.raises(CharacterFinalizationError) as exc:
        _regen([_shot("s1", [_ref()])], new_version="v1")
    assert exc.value.code == "INVALID_FIELD"


def test_character_regen_impact_package_character_mismatch_rejected():
    with pytest.raises(CharacterFinalizationError) as exc:
        _regen([_shot("s1", [_ref()])], package=_package(cid="char-B"))
    assert exc.value.code == "CHARACTER_MISMATCH"


def test_character_regen_impact_ambiguous_version_rejected():
    # 同一 shot 同時引用新舊版本 → A12 AMBIGUOUS_VERSION（轉成本模組錯誤型別）
    shot = _shot("s1", [_ref(version="v1"), _ref(version="v2")])
    with pytest.raises(CharacterFinalizationError) as exc:
        _regen([shot])
    assert exc.value.code == "AMBIGUOUS_VERSION"


def test_character_regen_impact_missing_shot_id_structured_error():
    shot = _shot("s1", [_ref()])
    del shot["shot_id"]
    with pytest.raises(CharacterFinalizationError) as exc:
        _regen([shot])
    assert exc.value.code == "INVALID_FIELD"


def test_character_regen_impact_misassignment_rejected():
    shots = [_shot("s1", [_ref(cid="char-B", asset_id="asset-1")])]
    registry = {"asset-1": "char-A"}  # asset 登記屬於 A，卻被 B 引用
    with pytest.raises(CharacterFinalizationError) as exc:
        _regen(shots, asset_registry=registry)
    assert exc.value.code == "CHARACTER_MISMATCH"


def test_character_regen_impact_list_owner_rejected():
    shots = [_shot("s1", [_ref(asset_id="asset-1")])]
    registry = {"asset-1": ["char-A"]}  # list 型 owner fail-closed
    with pytest.raises(CharacterFinalizationError) as exc:
        _regen(shots, asset_registry=registry)
    assert exc.value.code == "CHARACTER_MISMATCH"


def test_character_regen_impact_view_whitelist():
    with pytest.raises(CharacterFinalizationError) as exc:
        apply_regeneration(_package(), [_shot("s1", [_ref()])],
                           character_id="char-A", view="top", new_version="v2")
    assert exc.value.code == "INVALID_FIELD"


def test_character_regen_impact_requires_reapproval_and_blocks_dispatch():
    shot = _shot("s1", [_ref()])
    assert is_shot_dispatchable(shot) is True
    result = _regen([shot])
    flagged = result["shots"][0]
    assert is_shot_dispatchable(flagged) is False


def test_character_regen_impact_partial_flags_block_dispatch():
    # 只設其一旗標亦不可派單
    only_recheck = _shot("s1", [_ref()])
    only_recheck["needs_recheck"] = True
    assert is_shot_dispatchable(only_recheck) is False
    only_reapproval = _shot("s2", [_ref()])
    only_reapproval["reapproval_required"] = True
    assert is_shot_dispatchable(only_reapproval) is False


def test_character_regen_impact_reapprove_requires_updated_refs():
    shot = _shot("s1", [_ref()])  # refs 仍是 v1
    flagged = _regen([shot])["shots"][0]
    with pytest.raises(CharacterFinalizationError) as exc:
        reapprove_shot(flagged, version=2, expected_ref_versions={("char-A", "front"): "v2"})
    assert exc.value.code == "REFS_NOT_UPDATED"


def test_character_regen_impact_reapprove_clears_flags_after_ref_update():
    shot = _shot("s1", [_ref()])
    flagged = _regen([shot])["shots"][0]
    with pytest.raises(CharacterFinalizationError) as exc:
        reapprove_shot(flagged, version=1, expected_ref_versions={("char-A", "front"): "v2"})
    assert exc.value.code == "REFS_NOT_UPDATED"  # refs 未更新優先於版本檢查
    updated = dict(flagged)
    updated["character_refs"] = [_ref(version="v2")]  # 呼叫端先把 refs 指向新版本
    with pytest.raises(CharacterFinalizationError) as exc:
        reapprove_shot(updated, version=1, expected_ref_versions={("char-A", "front"): "v2"})
    assert exc.value.code == "STALE_VERSION"  # 舊版核准不可續跑
    fixed = reapprove_shot(updated, version=2, expected_ref_versions={("char-A", "front"): "v2"})
    assert fixed["needs_recheck"] is False
    assert fixed["reapproval_required"] is False
    assert fixed["approval"] == {"status": "approved", "version": 2}
    assert is_shot_dispatchable(fixed) is True


def test_character_regen_impact_bool_version_rejected():
    shot = _shot("s1", [_ref(version="v2")])
    with pytest.raises(CharacterFinalizationError) as exc:
        reapprove_shot(shot, version=True, expected_ref_versions={("char-A", "front"): "v2"})
    assert exc.value.code == "INVALID_FIELD"


def test_character_regen_impact_withdrawn_or_rejected_lower_version_rejected():
    for status in ("withdrawn", "rejected"):
        shot = _shot("s1", [_ref(version="v2")], approval={"status": status, "version": 3})
        with pytest.raises(CharacterFinalizationError) as exc:
            reapprove_shot(shot, version=2, expected_ref_versions={("char-A", "front"): "v2"})
        assert exc.value.code == "STALE_VERSION"


def test_character_regen_impact_initial_approve_clears_flags():
    shot = _shot("s1", [_ref()], approval={"status": "pending", "version": 0})
    assert is_shot_dispatchable(shot) is False
    approved = approve_shot(shot, version=1)
    assert approved["approval"] == {"status": "approved", "version": 1}
    assert approved["needs_recheck"] is False
    assert is_shot_dispatchable(approved) is True


def test_character_regen_impact_approve_shot_rejected_when_flagged():
    # 重生旗標下 approve_shot 必須拒（不得清旗標繞過新版綁定），改走 reapprove_shot
    flagged = _regen([_shot("s1", [_ref()])])["shots"][0]
    assert flagged["needs_recheck"] is True and flagged["reapproval_required"] is True
    with pytest.raises(CharacterFinalizationError) as exc:
        approve_shot(flagged, version=2)
    assert exc.value.code == "REAPPROVAL_REQUIRED"
    updated = dict(flagged)
    updated["character_refs"] = [_ref(version="v2")]
    fixed = reapprove_shot(updated, version=2, expected_ref_versions={("char-A", "front"): "v2"})
    assert is_shot_dispatchable(fixed) is True


def test_character_regen_impact_approve_shot_rejected_on_single_flag():
    # 只設其一旗標亦拒：任一旗標為真即不可走初次核准路徑
    for flag in ("needs_recheck", "reapproval_required"):
        shot = _shot("s1", [_ref()])
        shot[flag] = True
        with pytest.raises(CharacterFinalizationError) as exc:
            approve_shot(shot, version=2)
        assert exc.value.code == "REAPPROVAL_REQUIRED"


def test_character_regen_impact_approve_shot_ok_when_flags_clear():
    # 旗標皆未設時初次核准不受影響
    shot = _shot("s1", [_ref()], approval={"status": "pending", "version": 0})
    approved = approve_shot(shot, version=1)
    assert approved["approval"] == {"status": "approved", "version": 1}
    assert approved["needs_recheck"] is False
    assert approved["reapproval_required"] is False
