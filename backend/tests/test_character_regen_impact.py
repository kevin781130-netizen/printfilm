"""FP180-S4 角色重生影響：受影響鏡頭標 needs_recheck 並要求重核准，不可串位，
重核准版本守衛、核准後旗標清除。"""
from __future__ import annotations

import pytest

from app.services.drama.character_finalization import (
    CharacterFinalizationError,
    apply_regeneration,
    approve_shot,
    is_shot_dispatchable,
    reapprove_shot,
)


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


def test_character_regen_impact_marks_only_matching_shots():
    shots = [
        _shot("s1", [_ref()]),
        _shot("s2", [_ref(view="side")]),
        _shot("s3", [_ref(cid="char-B")]),
        _shot("s4", [_ref(version="v2")]),
    ]
    result = apply_regeneration(shots, character_id="char-A", view="front",
                                old_version="v1", new_version="v2")
    assert result["affected_shot_ids"] == ["s1"]
    assert result["requires_reapproval"] is True
    by_id = {s["shot_id"]: s for s in result["shots"]}
    assert by_id["s1"]["needs_recheck"] is True
    assert by_id["s1"]["reapproval_required"] is True
    for sid in ("s2", "s3", "s4"):
        assert by_id[sid]["needs_recheck"] is False
        assert by_id[sid]["reapproval_required"] is False
    # 輸入不被原地修改
    assert shots[0]["needs_recheck"] is False


def test_character_regen_impact_no_refs_honest_empty():
    result = apply_regeneration([_shot("s1", [_ref(view="back")])],
                                character_id="char-A", view="front",
                                old_version="v1", new_version="v2")
    assert result["affected_shot_ids"] == []
    assert result["requires_reapproval"] is False


def test_character_regen_impact_same_version_rejected():
    with pytest.raises(CharacterFinalizationError) as exc:
        apply_regeneration([_shot("s1", [_ref()])], character_id="char-A", view="front",
                           old_version="v1", new_version="v1")
    assert exc.value.code == "INVALID_FIELD"


def test_character_regen_impact_misassignment_rejected():
    shots = [_shot("s1", [_ref(cid="char-B", asset_id="asset-1")])]
    registry = {"asset-1": "char-A"}  # asset 登記屬於 A，卻被 B 引用
    with pytest.raises(CharacterFinalizationError) as exc:
        apply_regeneration(shots, character_id="char-A", view="front",
                           old_version="v1", new_version="v2", asset_registry=registry)
    assert exc.value.code == "CHARACTER_MISMATCH"


def test_character_regen_impact_requires_reapproval_and_blocks_dispatch():
    shot = _shot("s1", [_ref()])
    assert is_shot_dispatchable(shot) is True
    result = apply_regeneration([shot], character_id="char-A", view="front",
                                old_version="v1", new_version="v2")
    flagged = result["shots"][0]
    assert is_shot_dispatchable(flagged) is False


def test_character_regen_impact_reapprove_clears_flags_and_guards_version():
    shot = _shot("s1", [_ref()])
    flagged = apply_regeneration([shot], character_id="char-A", view="front",
                                 old_version="v1", new_version="v2")["shots"][0]
    with pytest.raises(CharacterFinalizationError) as exc:
        reapprove_shot(flagged, version=1)  # 舊版核准不可續跑
    assert exc.value.code == "STALE_VERSION"
    fixed = reapprove_shot(flagged, version=2)
    assert fixed["needs_recheck"] is False
    assert fixed["reapproval_required"] is False
    assert fixed["approval"] == {"status": "approved", "version": 2}
    assert is_shot_dispatchable(fixed) is True


def test_character_regen_impact_initial_approve_clears_flags():
    shot = _shot("s1", [_ref()], approval={"status": "pending", "version": 0})
    assert is_shot_dispatchable(shot) is False
    approved = approve_shot(shot, version=1)
    assert approved["approval"] == {"status": "approved", "version": 1}
    assert approved["needs_recheck"] is False
    assert is_shot_dispatchable(approved) is True
