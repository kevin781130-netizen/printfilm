"""FP180-S4 F7 slot→path 解析：manifest 查表、safe path 根檢查、實體檔 sha256 驗證。"""
from __future__ import annotations

import hashlib

import pytest

from app.services.character_contract import build_character_finalization_package
from app.services.drama.character_finalization import (
    CharacterFinalizationError,
    resolve_character_slot,
)


def _package(asset_id, version="v1"):
    return build_character_finalization_package({
        "name": "角色A", "character_id": "char-A",
        "slots": {"front": {"version": version, "asset_id": asset_id},
                  "side": {"version": version, "asset_id": asset_id},
                  "back": {"version": version, "asset_id": asset_id}},
        "voice_version": "voice-1", "costume_version": "cost-1", "prop_versions": [],
    })


def _write(root, rel, data: bytes):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def test_f7_resolve_ok_returns_absolute_path(tmp_path):
    data = b"fake-png-bytes-front"
    digest = _write(tmp_path, "char-A/front_v1.png", data)
    manifest = {("char-A", "front", "v1"): {"path": "char-A/front_v1.png", "expected_sha256": digest}}
    resolved = resolve_character_slot(_package(digest), view="front",
                                      allowed_root=tmp_path, manifest=manifest)
    assert resolved == str((tmp_path / "char-A" / "front_v1.png").resolve())


def test_f7_resolve_sha_mismatch_rejected(tmp_path):
    _write(tmp_path, "char-A/front_v1.png", b"tampered-bytes")
    manifest = {("char-A", "front", "v1"): {"path": "char-A/front_v1.png",
                                            "expected_sha256": "0" * 64}}
    with pytest.raises(CharacterFinalizationError) as exc:
        resolve_character_slot(_package("0" * 64), view="front",
                               allowed_root=tmp_path, manifest=manifest)
    assert exc.value.code == "F7_SHA_MISMATCH"


def test_f7_resolve_asset_id_mismatch_rejected(tmp_path):
    digest = _write(tmp_path, "char-A/front_v1.png", b"real-bytes")
    manifest = {("char-A", "front", "v1"): {"path": "char-A/front_v1.png"}}  # 無 expected_sha256
    with pytest.raises(CharacterFinalizationError) as exc:
        resolve_character_slot(_package("f" * 64), view="front",  # slot asset_id 與實檔不符
                               allowed_root=tmp_path, manifest=manifest)
    assert exc.value.code == "F7_SHA_MISMATCH"


def test_f7_resolve_outside_root_rejected(tmp_path):
    outside = tmp_path.parent / "outside_f7_escape.png"
    outside.write_bytes(b"escape")
    try:
        manifest = {("char-A", "front", "v1"): {"path": str(outside)}}
        with pytest.raises(Exception) as exc:  # Scene3DExchangeError：根外路徑
            resolve_character_slot(_package("0" * 64), view="front",
                                   allowed_root=tmp_path, manifest=manifest)
        assert "UNSAFE_ASSET_PATH" in str(exc.value)
    finally:
        outside.unlink(missing_ok=True)


def test_f7_resolve_traversal_rejected(tmp_path):
    manifest = {("char-A", "front", "v1"): {"path": "../escape.png"}}
    with pytest.raises(Exception) as exc:
        resolve_character_slot(_package("0" * 64), view="front",
                               allowed_root=tmp_path, manifest=manifest)
    assert "UNSAFE_ASSET_PATH" in str(exc.value)


def test_f7_resolve_missing_file_rejected(tmp_path):
    manifest = {("char-A", "front", "v1"): {"path": "char-A/nope.png"}}
    with pytest.raises(CharacterFinalizationError) as exc:
        resolve_character_slot(_package("0" * 64), view="front",
                               allowed_root=tmp_path, manifest=manifest)
    assert exc.value.code == "F7_FILE_NOT_FOUND"


def test_f7_resolve_missing_slot_rejected(tmp_path):
    with pytest.raises(CharacterFinalizationError) as exc:
        resolve_character_slot(_package("0" * 64, version="v9"), view="front",
                               allowed_root=tmp_path, manifest={})
    assert exc.value.code == "F7_SLOT_NOT_FOUND"


def test_f7_resolve_cross_character_manifest_rejected(tmp_path):
    digest = _write(tmp_path, "char-B/front_v1.png", b"char-b-bytes")
    manifest = {("char-A", "front", "v1"): {"path": "char-B/front_v1.png",
                                            "character_id": "char-B",
                                            "expected_sha256": digest}}
    with pytest.raises(CharacterFinalizationError) as exc:
        resolve_character_slot(_package(digest), view="front",
                               allowed_root=tmp_path, manifest=manifest)
    assert exc.value.code == "CHARACTER_MISMATCH"
