"""K04-C：3D 資產安全匯入驗證器、K03 AssetRegistry 銜接與 Blender 交換契約純 CPU 測試。"""
from __future__ import annotations

import hashlib
import json
import struct

import pytest

from app.services.asset_registry import AssetRegistry, AssetRegistryError
from app.services.scene3d_exchange import (
    DEFAULT_MAX_ASSET_BYTES,
    EXCHANGE_SCHEMA_VERSION,
    SUPPORTED_3D_EXTENSIONS,
    BlenderExchangeManifest,
    Scene3DExchangeError,
    build_blender_exchange_manifest,
    import_and_pin_3d_asset,
    validate_3d_asset_file,
    verify_blender_exchange_manifest,
)


def _valid_glb_bytes(payload: bytes = b"dummy-glb-body") -> bytes:
    total_len = 12 + len(payload)
    return b"glTF" + struct.pack("<II", 2, total_len) + payload


def _valid_gltf_bytes(extra: dict | None = None) -> bytes:
    doc = {"asset": {"version": "2.0", "generator": "filmprint-test"}, "scenes": [{"nodes": []}]}
    if extra:
        doc.update(extra)
    return json.dumps(doc).encode("utf-8")


def _valid_obj_bytes() -> bytes:
    return b"# FILMPRINT test cube\nv 0.0 0.0 0.0\nv 1.0 0.0 0.0\nv 0.0 1.0 0.0\nf 1 2 3\n"


def _valid_fbx_binary_bytes() -> bytes:
    return b"Kaydara FBX Binary  \x00\x1a\x00" + b"\x00" * 32


def test_supported_3d_formats_validate_and_compute_sha256(tmp_path):
    assert SUPPORTED_3D_EXTENSIONS == (".glb", ".gltf", ".fbx", ".obj")
    assert DEFAULT_MAX_ASSET_BYTES == 256 * 1024 * 1024

    samples = {
        "hero.glb": _valid_glb_bytes(),
        "stage.gltf": _valid_gltf_bytes(),
        "prop.obj": _valid_obj_bytes(),
        "rig.fbx": _valid_fbx_binary_bytes(),
    }
    for name, raw in samples.items():
        p = tmp_path / name
        p.write_bytes(raw)
        info = validate_3d_asset_file(p, allowed_root=tmp_path)
        assert info["extension"] == p.suffix.lower()
        assert info["size_bytes"] == len(raw)
        assert info["sha256"] == hashlib.sha256(raw).hexdigest()


def test_unsupported_format_rejected(tmp_path):
    bad = tmp_path / "script.blend"
    bad.write_bytes(b"BLENDER-v300")
    with pytest.raises(Scene3DExchangeError) as exc:
        validate_3d_asset_file(bad, allowed_root=tmp_path)
    assert exc.value.code == "UNSUPPORTED_3D_FORMAT"


def test_path_traversal_unc_and_outside_root_rejected(tmp_path):
    allowed = tmp_path / "assets"
    allowed.mkdir()
    outside = tmp_path / "outside.glb"
    outside.write_bytes(_valid_glb_bytes())

    for bad_path in (
        allowed / ".." / "outside.glb",
        str(allowed) + "\\..\\outside.glb",
        r"\\evil-server\share\model.glb",
        "//evil-server/share/model.glb",
        outside,
        str(allowed / "bad\x00.glb"),
    ):
        with pytest.raises(Scene3DExchangeError) as exc:
            validate_3d_asset_file(bad_path, allowed_root=allowed)
        assert exc.value.code == "UNSAFE_ASSET_PATH"


def test_oversized_asset_rejected(tmp_path):
    big = tmp_path / "big.glb"
    big.write_bytes(_valid_glb_bytes(b"x" * 200))
    with pytest.raises(Scene3DExchangeError) as exc:
        validate_3d_asset_file(big, allowed_root=tmp_path, max_bytes=64)
    assert exc.value.code == "ASSET_TOO_LARGE"


def test_corrupt_headers_rejected(tmp_path):
    cases = {
        "bad_magic.glb": b"NOTG" + struct.pack("<II", 2, 16) + b"1234",
        "short.glb": b"glTF\x02",
        "bad_json.gltf": b"{not valid json",
        "missing_asset.gltf": b'{"scenes": []}',
        "empty.obj": b"",
        "binary_nul.obj": b"v 0 0 0\x00\xff\xfe",
        "bad.fbx": b"random garbage header bytes",
    }
    for name, raw in cases.items():
        p = tmp_path / name
        p.write_bytes(raw)
        with pytest.raises(Scene3DExchangeError) as exc:
            validate_3d_asset_file(p, allowed_root=tmp_path)
        assert exc.value.code == "ASSET_CORRUPT_HEADER", f"failed on {name}"


def test_import_and_pin_3d_asset_with_k03_registry_prevents_override(tmp_path):
    reg = AssetRegistry()
    v1_file = tmp_path / "stage_v1.glb"
    v1_file.write_bytes(_valid_glb_bytes(b"stage-v1"))

    imported = import_and_pin_3d_asset(
        reg,
        asset_id="stage_taipei",
        project_id=101,
        file_path=v1_file,
        allowed_root=tmp_path,
        holder="scene:S01",
        version=1,
    )
    assert imported["asset"]["asset_id"] == "stage_taipei"
    assert imported["asset"]["type"] == "previs"
    assert imported["pin"]["holder"] == "scene:S01"
    assert reg.resolve("stage_taipei", 1)["pinned"] is True

    # 相同內容重覆匯入為冪等 no-op
    same = import_and_pin_3d_asset(
        reg,
        asset_id="stage_taipei",
        project_id=101,
        file_path=v1_file,
        allowed_root=tmp_path,
        holder="scene:S01",
        version=1,
    )
    assert same["asset"]["digest"] == imported["asset"]["digest"]

    # 不同內容覆寫同版本 pinned 資產 → 觸發 K03 AssetRegistry 的 ASSET_PINNED_OVERRIDE
    tampered = tmp_path / "stage_v1_tampered.glb"
    tampered.write_bytes(_valid_glb_bytes(b"stage-v1-tampered"))
    with pytest.raises(AssetRegistryError) as exc:
        import_and_pin_3d_asset(
            reg,
            asset_id="stage_taipei",
            project_id=101,
            file_path=tampered,
            allowed_root=tmp_path,
            holder="scene:S01",
            version=1,
        )
    assert exc.value.code == "ASSET_PINNED_OVERRIDE"

    # 新增 version=2 不破壞 version=1 的 pin
    v2 = import_and_pin_3d_asset(
        reg,
        asset_id="stage_taipei",
        project_id=101,
        file_path=tampered,
        allowed_root=tmp_path,
        holder="scene:S02",
        version=2,
    )
    assert v2["asset"]["version"] == 2
    assert reg.resolve("stage_taipei", 1)["pinned"] is True


def test_blender_exchange_manifest_deterministic_and_verifiable():
    m1 = build_blender_exchange_manifest(
        project_id="proj-1",
        scene_id="sc-01",
        stage_digest="sha256:" + "1" * 64,
        assets=[{"asset_id": "a1", "version": 1, "sha256": "a" * 64, "format": ".glb"}],
        cameras=[{"id": "cam_main", "fov_deg": 39.6, "pos": [0, -5, 1.6]}],
        lights=[{"id": "key_1", "type": "area", "intensity": 120.0}],
        mode="dry_run",
    )
    m2 = build_blender_exchange_manifest(
        project_id="proj-1",
        scene_id="sc-01",
        stage_digest="sha256:" + "1" * 64,
        assets=[{"format": ".glb", "sha256": "a" * 64, "version": 1, "asset_id": "a1"}],
        cameras=[{"pos": [0, -5, 1.6], "fov_deg": 39.6, "id": "cam_main"}],
        lights=[{"intensity": 120.0, "type": "area", "id": "key_1"}],
        mode="dry_run",
    )
    assert isinstance(m1, BlenderExchangeManifest)
    assert m1.schema_version == EXCHANGE_SCHEMA_VERSION == "filmprint.blender_exchange.v1"
    assert m1.to_canonical_json() == m2.to_canonical_json()
    assert m1.manifest_digest == m2.manifest_digest
    assert verify_blender_exchange_manifest(m1.to_dict()) is True

    tampered = m1.to_dict()
    tampered["scene_id"] = "sc-99"
    assert verify_blender_exchange_manifest(tampered) is False


def test_blender_live_gpu_gated_requires_approval_token():
    with pytest.raises(Scene3DExchangeError) as exc:
        build_blender_exchange_manifest(
            project_id="proj-1",
            scene_id="sc-01",
            stage_digest="sha256:" + "2" * 64,
            assets=[],
            cameras=[],
            lights=[],
            mode="live_gpu_gated",
        )
    assert exc.value.code == "BLENDER_LIVE_GATED"

    with pytest.raises(Scene3DExchangeError) as exc_blank:
        build_blender_exchange_manifest(
            project_id="proj-1",
            scene_id="sc-01",
            stage_digest="sha256:" + "2" * 64,
            assets=[],
            cameras=[],
            lights=[],
            mode="live_gpu_gated",
            approval_token="   ",
        )
    assert exc_blank.value.code == "BLENDER_LIVE_GATED"

    approved = build_blender_exchange_manifest(
        project_id="proj-1",
        scene_id="sc-01",
        stage_digest="sha256:" + "2" * 64,
        assets=[],
        cameras=[],
        lights=[],
        mode="live_gpu_gated",
        approval_token="USER-APPROVED-RTX5090-001",
    )
    assert approved.mode == "live_gpu_gated"
    assert approved.approval_digest is not None
    assert "USER-APPROVED-RTX5090-001" not in approved.to_canonical_json()
    assert verify_blender_exchange_manifest(approved.to_dict()) is True

    with pytest.raises(Scene3DExchangeError) as exc_mode:
        build_blender_exchange_manifest(
            project_id="proj-1",
            scene_id="sc-01",
            stage_digest="sha256:" + "2" * 64,
            assets=[],
            cameras=[],
            lights=[],
            mode="auto_execute",
        )
    assert exc_mode.value.code == "INVALID_EXCHANGE_MODE"
