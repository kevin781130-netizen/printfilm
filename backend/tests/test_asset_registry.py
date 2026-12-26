"""K03-D：統一 13 類 Asset Registry、Pin 防覆寫與 ASSET_LICENSE_SCHEMA 驗證測試（L1/L4/L5）。"""
from __future__ import annotations

import hashlib

import pytest

from app.services.asset_registry import ASSET_TYPES, AssetRegistry, AssetRegistryError
from app.services.drama.asset_metadata import AssetMetadataError, validate_license_spec


def _confirmed_license(**over):
    base = {
        "license_id": "internal-proprietary-v1",
        "source": {
            "type": "user_supplied",
            "name": "studio_shoot",
            "retrieved_at": "2026-12-21T02:00:00Z",
            "attribution": "FILMPRINT Studio",
        },
        "terms": "Internal production use permitted",
        "commercial": True,
        "redistribute": False,
        "modification": True,
        "authorization_status": "confirmed",
        "verified_by": "chief",
        "verified_at": "2026-12-21T02:00:00Z",
    }
    base.update(over)
    return base


def test_registry_supports_exact_13_asset_types_and_rejects_unknown():
    assert len(ASSET_TYPES) == 13
    reg = AssetRegistry()
    for idx, asset_type in enumerate(ASSET_TYPES, 1):
        rec = reg.register({
            "asset_id": f"a_{idx}",
            "project_id": 1,
            "type": asset_type,
            "version": 1,
            "digest": "a" * 64,
            "media_ref": f"/static/generated/p1/a_{idx}.bin",
            "kind": "file",
            "provenance": _confirmed_license(),
        }, require_verified_license=True)
        assert rec["type"] == asset_type
    assert len(reg.list(1)) == 13

    with pytest.raises(AssetRegistryError) as exc_info:
        reg.register({
            "asset_id": "bad_type",
            "project_id": 1,
            "type": "unknown_category",
            "version": 1,
            "digest": "b" * 64,
            "media_ref": "/static/generated/p1/x.bin",
        })
    assert exc_info.value.code == "ASSET_TYPE_UNKNOWN"


def test_registry_pin_prevents_override_and_allows_unrelated_new_version(tmp_path):
    reg = AssetRegistry()
    f1 = tmp_path / "hero_v1.png"
    f1.write_bytes(b"hero-v1-bytes")
    d1 = hashlib.sha256(b"hero-v1-bytes").hexdigest()
    d2 = hashlib.sha256(b"hero-v1-tampered").hexdigest()

    reg.register({
        "asset_id": "hero_front",
        "project_id": 1,
        "type": "character_ref",
        "version": 1,
        "digest": d1,
        "media_ref": str(f1),
        "provenance": _confirmed_license(),
    }, require_verified_license=True)

    # verify 與 resolve 通過
    assert reg.verify("hero_front", 1, file_path=f1)["digest"] == d1
    assert reg.resolve("hero_front", 1)["media_ref"] == str(f1)

    # pin 後：相同 digest 覆寫為冪等 no-op；不同 digest 覆寫一律拒止 ASSET_PINNED_OVERRIDE
    pin = reg.pin("hero_front", 1, holder="shot:S01")
    assert pin["asset_id"] == "hero_front"
    reg.register({
        "asset_id": "hero_front",
        "project_id": 1,
        "type": "character_ref",
        "version": 1,
        "digest": d1,
        "media_ref": str(f1),
    })
    with pytest.raises(AssetRegistryError) as exc_override:
        reg.register({
            "asset_id": "hero_front",
            "project_id": 1,
            "type": "character_ref",
            "version": 1,
            "digest": d2,
            "media_ref": str(f1),
        })
    assert exc_override.value.code == "ASSET_PINNED_OVERRIDE"

    # 新增無關版本 v2 不破壞既有 v1 pin
    reg.register({
        "asset_id": "hero_front",
        "project_id": 1,
        "type": "character_ref",
        "version": 2,
        "digest": d2,
        "media_ref": str(f1),
    })
    snap = reg.snapshot(1)
    assert snap["snapshot_digest"].startswith("sha256:")
    assert len(snap["pins"]) == 1

    # 非持有者不得釋放 pin；原持有者可釋放
    with pytest.raises(AssetRegistryError) as exc_forbid:
        reg.release_pin("hero_front", 1, holder="shot:OTHER")
    assert exc_forbid.value.code == "PIN_FORBIDDEN"
    reg.release_pin("hero_front", 1, holder="shot:S01")


def test_license_validation_rejects_unverified_and_conflict():
    # 未確認授權（pending/unknown）在 require_verified_license=True 時拒止 LICENSE_UNVERIFIED
    reg = AssetRegistry()
    with pytest.raises(AssetRegistryError) as exc_unv:
        reg.register({
            "asset_id": "unv_1",
            "project_id": 1,
            "type": "character_ref",
            "version": 1,
            "digest": "c" * 64,
            "media_ref": "/static/generated/p1/u.png",
            "provenance": _confirmed_license(authorization_status="pending"),
        }, require_verified_license=True)
    assert exc_unv.value.code == "LICENSE_UNVERIFIED"

    # prohibited 與 commercial=True 衝突 → LICENSE_CONFLICT
    with pytest.raises(AssetMetadataError) as exc_conf:
        validate_license_spec(_confirmed_license(authorization_status="prohibited", commercial=True))
    assert exc_conf.value.code == "LICENSE_CONFLICT"
