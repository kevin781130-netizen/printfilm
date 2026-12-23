"""FP180-S4 F7 slot→path 解析：manifest 查表、safe path 根檢查、實體檔 sha256
嚴格驗證（slot.asset_id 必比對、manifest expected 僅附加）、大小上限、同 asset
不同角色拒絕。"""
from __future__ import annotations

import hashlib

import pytest

from app.services.character_contract import build_character_finalization_package
from app.services.drama import character_finalization as cf
from app.services.drama.character_finalization import (
    CharacterFinalizationError,
    resolve_character_slot,
)


def _package(asset_id, version="v1", cid="char-A"):
    return build_character_finalization_package({
        "name": "角色A", "character_id": cid,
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


def test_f7_resolve_manifest_expected_cannot_replace_slot_asset_id(tmp_path):
    """探針重現：slot 宣告 AAA，manifest 指向 b.png 並給 BBB 的 sha 必須拒。"""
    _write(tmp_path, "char-A/a.png", b"asset-aaa-bytes")
    digest_b = _write(tmp_path, "char-A/b.png", b"asset-bbb-bytes")
    manifest = {("char-A", "front", "v1"): {"path": "char-A/b.png",
                                            "expected_sha256": digest_b}}  # BBB 與 b.png 相符
    with pytest.raises(CharacterFinalizationError) as exc:
        resolve_character_slot(_package("a" * 64), view="front",  # slot 宣告 AAA ≠ 實檔 BBB
                               allowed_root=tmp_path, manifest=manifest)
    assert exc.value.code == "F7_SHA_MISMATCH"


def test_f7_resolve_missing_sha_everywhere_rejected(tmp_path):
    _write(tmp_path, "char-A/front_v1.png", b"some-bytes")
    manifest = {("char-A", "front", "v1"): {"path": "char-A/front_v1.png"}}  # manifest 無 sha
    with pytest.raises(CharacterFinalizationError) as exc:
        resolve_character_slot(_package(None), view="front",  # slot 也無 asset_id
                               allowed_root=tmp_path, manifest=manifest)
    assert exc.value.code == "F7_SHA_MISMATCH"


def test_f7_resolve_uppercase_sha_rejected(tmp_path):
    digest = _write(tmp_path, "char-A/front_v1.png", b"real-bytes")
    manifest = {("char-A", "front", "v1"): {"path": "char-A/front_v1.png",
                                            "expected_sha256": digest.upper()}}
    with pytest.raises(CharacterFinalizationError) as exc:
        resolve_character_slot(_package(digest.upper()), view="front",
                               allowed_root=tmp_path, manifest=manifest)
    assert exc.value.code == "F7_SHA_MISMATCH"


def test_f7_resolve_empty_file_rejected(tmp_path):
    digest = _write(tmp_path, "char-A/front_v1.png", b"")
    manifest = {("char-A", "front", "v1"): {"path": "char-A/front_v1.png",
                                            "expected_sha256": digest}}
    with pytest.raises(CharacterFinalizationError) as exc:
        resolve_character_slot(_package(digest), view="front",
                               allowed_root=tmp_path, manifest=manifest)
    assert exc.value.code == "F7_EMPTY_FILE"


def test_f7_resolve_oversize_file_rejected(tmp_path, monkeypatch):
    digest = _write(tmp_path, "char-A/front_v1.png", b"x" * 100)
    monkeypatch.setattr(cf, "MAX_ASSET_BYTES", 10)
    manifest = {("char-A", "front", "v1"): {"path": "char-A/front_v1.png"}}
    with pytest.raises(CharacterFinalizationError) as exc:
        resolve_character_slot(_package(digest), view="front",
                               allowed_root=tmp_path, manifest=manifest)
    assert exc.value.code == "F7_FILE_TOO_LARGE"


def test_f7_resolve_same_asset_different_character_rejected(tmp_path):
    digest = _write(tmp_path, "char-A/front_v1.png", b"shared-bytes")
    manifest = {("char-A", "front", "v1"): {"path": "char-A/front_v1.png"}}
    with pytest.raises(CharacterFinalizationError) as exc:
        resolve_character_slot(_package(digest), view="front",
                               allowed_root=tmp_path, manifest=manifest,
                               asset_registry={digest: "char-B"})  # 解析層即拒
    assert exc.value.code == "CHARACTER_MISMATCH"


def test_f7_resolve_view_whitelist_rejected(tmp_path):
    with pytest.raises(CharacterFinalizationError) as exc:
        resolve_character_slot(_package("0" * 64), view="top",
                               allowed_root=tmp_path, manifest={})
    assert exc.value.code == "INVALID_FIELD"


def test_f7_resolve_outside_root_rejected_as_module_error(tmp_path):
    outside = tmp_path.parent / "outside_f7_escape.png"
    outside.write_bytes(b"escape")
    try:
        manifest = {("char-A", "front", "v1"): {"path": str(outside)}}
        with pytest.raises(CharacterFinalizationError) as exc:
            resolve_character_slot(_package("0" * 64), view="front",
                                   allowed_root=tmp_path, manifest=manifest)
        assert exc.value.code == "UNSAFE_ASSET_PATH"
    finally:
        outside.unlink(missing_ok=True)


def test_f7_resolve_traversal_rejected_as_module_error(tmp_path):
    manifest = {("char-A", "front", "v1"): {"path": "../escape.png"}}
    with pytest.raises(CharacterFinalizationError) as exc:
        resolve_character_slot(_package("0" * 64), view="front",
                               allowed_root=tmp_path, manifest=manifest)
    assert exc.value.code == "UNSAFE_ASSET_PATH"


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
