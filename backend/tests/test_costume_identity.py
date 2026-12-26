"""K03-D：Costume ID、Product/Brand Identity 與跨集重用／鎖定覆寫拒止測試（L3–L5；視覺一致性 GATED NOT RUN）。"""
from __future__ import annotations

import pytest

from app.services.drama.asset_metadata import (
    AssetMetadataError,
    assert_brand_or_product_mutable,
    assert_costume_mutable,
    check_cross_episode_costume,
    compute_costume_digest,
    compute_costume_set_digest,
    validate_brand_spec,
    validate_costume_spec,
    validate_product_spec,
)


def _costume(**over):
    base = {
        "costume_id": "p1-hero-001",
        "character_id": "hero",
        "revision": 1,
        "name": "Taipei Trench Coat",
        "material": ["cotton", "gabardine"],
        "colors": ["#1A1A1A", "#C0A060"],
        "textures": ["matte"],
        "cut": "oversized_trench",
        "size": "L",
        "accessories": [{"name": "watch", "position": "left_wrist"}],
        "logo": {"name": "FP", "position": "collar"},
        "front_ref": "asset_coat_front",
        "back_ref": "asset_coat_back",
        "asset_ids": ["asset_coat_back", "asset_coat_front"],
        "cross_episode": True,
        "source_episodes": ["ep01", "ep02"],
        "updated_at": "2026-12-21T02:00:00Z",
        "updated_by": "director",
        "approval_status": "LOCKED",
    }
    base.update(over)
    return base


def test_costume_digest_excludes_updated_at_and_changes_on_costume_swap():
    c1 = validate_costume_spec(_costume(updated_at="2026-12-21T02:00:00Z", updated_by="u1"))
    c2 = validate_costume_spec(_costume(updated_at="2026-12-22T09:00:00Z", updated_by="u2"))
    assert compute_costume_digest(c1) == compute_costume_digest(c2)

    # 換裝後 costume_digest 必須改變，且不影響角色身份槽的 asset_set_digest（L3 不變量）
    c_alt = validate_costume_spec(_costume(colors=["#8B0000"], cut="leather_jacket"))
    assert compute_costume_digest(c_alt) != compute_costume_digest(c1)
    assert compute_costume_set_digest([c1, c_alt]) == compute_costume_set_digest([c_alt, c1])


def test_costume_unknown_field_and_locked_override_rejected():
    with pytest.raises(AssetMetadataError) as e_schema:
        validate_costume_spec(_costume(unexpected_field="x"))
    assert e_schema.value.code == "COSTUME_SCHEMA_INVALID"

    locked = validate_costume_spec(_costume(approval_status="LOCKED"))
    with pytest.raises(AssetMetadataError) as e_lock:
        assert_costume_mutable(locked)
    assert e_lock.value.code == "COSTUME_LOCKED_OVERRIDE"


def test_costume_cross_episode_reuse_and_conflict():
    ep1_c = validate_costume_spec(_costume(revision=1, cross_episode=True, source_episodes=["ep01"]))
    ep2_same = validate_costume_spec(_costume(revision=1, cross_episode=True, source_episodes=["ep01", "ep02"]))
    check_cross_episode_costume(ep1_c, ep2_same)

    ep2_diff_rev = validate_costume_spec(_costume(revision=2, cross_episode=True, source_episodes=["ep02"]))
    with pytest.raises(AssetMetadataError) as e_conf:
        check_cross_episode_costume(ep1_c, ep2_diff_rev)
    assert e_conf.value.code == "COSTUME_CROSS_EPISODE_CONFLICT"


def test_product_and_brand_identity_validation_and_lock_override():
    prod = validate_product_spec({
        "product_id": "prod-001",
        "name": "Oolong Tea Bottle",
        "material": ["glass"],
        "size": "500ml",
        "locked_refs": ["asset_bottle_front"],
        "approval_status": "LOCKED",
    })
    assert prod["product_id"] == "prod-001"
    with pytest.raises(AssetMetadataError) as e_prod:
        assert_brand_or_product_mutable(prod, changes={"locked_refs": ["asset_fake"]})
    assert e_prod.value.code == "BRAND_LOCKED_OVERRIDE"

    brand = validate_brand_spec({
        "brand_id": "brand-fp",
        "name": "FILMPRINT",
        "colors": ["#112233", "#AABBCC"],
        "logo": {"shape": "monogram", "position": "top_left"},
        "locked_refs": ["asset_logo_v1"],
        "approval_status": "LOCKED",
    })
    assert brand["brand_id"] == "brand-fp"
    with pytest.raises(AssetMetadataError) as e_brand:
        assert_brand_or_product_mutable(brand, changes={"colors": ["#FFFFFF"]})
    assert e_brand.value.code == "BRAND_LOCKED_OVERRIDE"

    with pytest.raises(AssetMetadataError) as e_bad_hex:
        validate_brand_spec({"brand_id": "b1", "colors": ["not-a-hex"]})
    assert e_bad_hex.value.code == "BRAND_SCHEMA_INVALID"
