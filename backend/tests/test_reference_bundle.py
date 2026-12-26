"""K03-C：h3.reference_bundle.v1 編譯器、拒絕碼族與 identity_reference_runtime 發送前整合測試。"""
from __future__ import annotations

from copy import deepcopy

import pytest

from app.services.drama.reference_resolver import IdentityReferenceError
from app.services.identity_reference_runtime import inspect_submission, verify_reference_bundle
from app.services.media_ref_limits import MAX_REFERENCE_IMAGES
from app.services.reference_bundle import (
    SCHEMA_VERSION,
    ReferenceBundleError,
    compile_reference_bundle,
    validate_reference_bundle,
)


def _slot(asset_id: str, status: str = "APPROVED", digest: str | None = None) -> dict:
    return {
        "asset_id": asset_id,
        "digest": digest or f"sha256:{asset_id.ljust(64, '0')[:64]}",
        "media_ref": f"/static/generated/p1/{asset_id}.png",
        "approval_status": status,
    }


def _locked_character(char_id: str = "char_a", *, version: int = 1, pack_status: str = "APPROVED_LOCKED",
                      extra_slots: dict | None = None) -> dict:
    slots = {
        "front": _slot(f"{char_id}_front"),
        "side": _slot(f"{char_id}_side"),
        "back": _slot(f"{char_id}_back"),
    }
    if extra_slots:
        slots.update(extra_slots)
    return {
        "id": char_id,
        "version": version,
        "pack_asset_id": f"pack_{char_id}_v{version}",
        "approval_status": pack_status,
        "slots": slots,
    }


def test_compile_bundle_deterministic_same_digest():
    char_a = _locked_character("char_a")
    char_b = _locked_character("char_b")

    b1 = compile_reference_bundle(
        project_id=1,
        shot_id="S01",
        characters=[char_a, char_b],
        scene_references=["/static/generated/p1/scene.png"],
        shot_prompt="Two characters talking in Taipei night market",
    )
    # 角色順序顛倒仍應產出完全一致的確定性 bundle_digest
    b2 = compile_reference_bundle(
        project_id=1,
        shot_id="S01",
        characters=[deepcopy(char_b), deepcopy(char_a)],
        scene_references=["/static/generated/p1/scene.png"],
        shot_prompt="Two characters talking in Taipei night market",
    )

    assert b1["schema_version"] == SCHEMA_VERSION == "h3.reference_bundle.v1"
    assert b1["bundle_digest"].startswith("sha256:")
    assert b1["bundle_digest"] == b2["bundle_digest"]
    assert [c["id"] for c in b1["characters"]] == ["char_a", "char_b"]
    for c in b1["characters"]:
        assert c["identity_digest"].startswith("sha256:")
        assert c["asset_set_digest"].startswith("sha256:")
        assert set(c["three_views"].keys()) == {"front", "side", "back"}
    assert validate_reference_bundle(b1)["bundle_digest"] == b1["bundle_digest"]


@pytest.mark.parametrize("bad_status", ["PENDING", "APPROVED", "DRAFT", "", None])
def test_unlocked_or_unapproved_pack_rejected(bad_status):
    char = _locked_character("char_a", pack_status=bad_status)
    with pytest.raises(ReferenceBundleError) as exc_info:
        compile_reference_bundle(project_id=1, shot_id="S01", characters=[char])
    assert exc_info.value.code == "LOCKED_CHARACTER_PACK_REQUIRED"


def test_missing_required_slot_rejected():
    char = _locked_character("char_a")
    del char["slots"]["back"]
    with pytest.raises(ReferenceBundleError) as exc_info:
        compile_reference_bundle(project_id=1, shot_id="S01", characters=[char])
    assert exc_info.value.code == "REQUIRED_SLOT_EMPTY"


def test_unapproved_slot_rejected():
    char = _locked_character("char_a")
    char["slots"]["side"]["approval_status"] = "PENDING"
    with pytest.raises(ReferenceBundleError) as exc_info:
        compile_reference_bundle(project_id=1, shot_id="S01", characters=[char])
    assert exc_info.value.code == "SLOT_REVIEW_INCOMPLETE"


def test_reference_limit_exceeded_rejected():
    # MAX_REFERENCE_IMAGES == 9；4 位角色 × 3 槽 = 12 張參考圖 → 超過上限 9
    chars = [_locked_character(f"char_{i}") for i in range(4)]
    assert MAX_REFERENCE_IMAGES == 9
    with pytest.raises(ReferenceBundleError) as exc_info:
        compile_reference_bundle(project_id=1, shot_id="S01", characters=chars)
    assert exc_info.value.code == "REFERENCE_LIMIT_EXCEEDED"


def test_tampered_bundle_digest_rejected():
    bundle = compile_reference_bundle(project_id=1, shot_id="S01", characters=[_locked_character("char_a")])
    tampered = deepcopy(bundle)
    tampered["shot_prompt"] = "tampered prompt"
    with pytest.raises(ReferenceBundleError) as exc_info:
        validate_reference_bundle(tampered)
    assert exc_info.value.code == "BUNDLE_DIGEST_MISMATCH"


def test_runtime_optional_verify_reference_bundle_hook():
    # 未傳 bundle：舊流程 100% 不變
    assert verify_reference_bundle(None) is None
    assert inspect_submission("POST", "https://api.example.com/v1/videos", {"json": {}}) == []

    # 合法 bundle 通過
    valid_bundle = compile_reference_bundle(project_id=1, shot_id="S01", characters=[_locked_character("char_a")])
    checked = verify_reference_bundle(valid_bundle)
    assert checked is not None and checked["bundle_digest"] == valid_bundle["bundle_digest"]
    assert inspect_submission("POST", "https://api.example.com/v1/videos", {"json": {}}, bundle=valid_bundle) == []

    # 遭竄改 bundle 於發送前被拒絕
    tampered = deepcopy(valid_bundle)
    tampered["shot_prompt"] = "injected"
    with pytest.raises(IdentityReferenceError) as exc_info:
        inspect_submission("POST", "https://api.example.com/v1/videos", {"json": {}}, bundle=tampered)
    assert exc_info.value.code == "BUNDLE_DIGEST_MISMATCH"
