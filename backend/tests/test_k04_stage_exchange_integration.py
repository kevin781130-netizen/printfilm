"""K04-D：SceneStage（K04-B）＋3D 安全匯入與 Blender 交換契約（K04-C）＋AssetRegistry（K03-D）端到端純 CPU 整合測試。"""
from __future__ import annotations

import struct

import pytest

from app.services.asset_registry import AssetRegistry, AssetRegistryError
from app.services.scene3d_exchange import (
    EXCHANGE_SCHEMA_VERSION,
    Scene3DExchangeError,
    build_blender_exchange_manifest,
    import_and_pin_3d_asset,
    verify_blender_exchange_manifest,
)
from app.services.scene3d_stage import (
    LightingRig,
    MultiCamRig,
    SceneStage,
    SceneStageError,
    Transform3D,
    compute_scene_digest,
    export_previs_camera_dict,
)


def _make_glb(payload: bytes) -> bytes:
    return b"glTF" + struct.pack("<II", 2, 12 + len(payload)) + payload


def _build_demo_stage(stage_asset_id: str) -> tuple[SceneStage, LightingRig, MultiCamRig]:
    stage = SceneStage()
    stage.add_node(
        "set_taipei",
        "set",
        asset_ref=stage_asset_id,
        transform=Transform3D(position=(0.0, 0.0, 0.0)),
    )
    stage.add_node(
        "hero_char",
        "character",
        parent_id="set_taipei",
        transform=Transform3D(position=(1.5, 0.0, 2.0), rotation_deg=(0.0, 45.0, 0.0)),
    )
    stage.add_node(
        "prop_neon",
        "prop",
        parent_id="set_taipei",
        transform=Transform3D(position=(-2.0, 3.0, 0.5)),
    )

    lighting = LightingRig()
    lighting.add_light("key_main", "key", intensity=120.0, color_temp_k=5600.0, position=(4.0, 5.0, 3.0))
    lighting.add_light("fill_soft", "fill", intensity=40.0, color_temp_k=6200.0, position=(-3.0, 2.5, 4.0))
    lighting.add_light("amb_night", "ambient", intensity=15.0, color_temp_k=4800.0)

    cameras = MultiCamRig()
    cameras.add_camera("cam_wide", yaw=25.0, pitch=15.0, distance=12.0, fov=45.0)
    cameras.add_camera("cam_close", yaw=-10.0, pitch=5.0, distance=3.5, fov=35.0)
    cameras.set_active("cam_close")
    return stage, lighting, cameras


def test_k04_end_to_end_stage_pin_and_blender_manifest_deterministic(tmp_path):
    reg = AssetRegistry()
    glb_path = tmp_path / "taipei_alley.glb"
    glb_path.write_bytes(_make_glb(b"taipei-alley-mesh-v1"))

    imported = import_and_pin_3d_asset(
        reg,
        asset_id="stage_taipei_alley",
        project_id="proj_k04",
        file_path=glb_path,
        allowed_root=tmp_path,
        holder="scene:S01",
        version=1,
    )
    stage, lighting, cameras = _build_demo_stage(imported["asset"]["asset_id"])

    # 驗證世界座標合成與 previs 機位字典橋接
    hero_world = stage.compute_world_transform("hero_char")
    assert hero_world.position == (1.5, 0.0, 2.0)

    active_previs = export_previs_camera_dict(cameras)
    assert active_previs == {"yaw": -10.0, "pitch": 5.0, "distance": 3.5, "fov": 35.0}

    stage_digest = "sha256:" + compute_scene_digest(stage, lighting, cameras)
    assets_payload = [
        {
            "asset_id": imported["asset"]["asset_id"],
            "version": imported["asset"]["version"],
            "sha256": imported["asset"]["digest"],
            "format": imported["validation"]["extension"],
            "pinned": reg.resolve("stage_taipei_alley", 1)["pinned"],
        }
    ]
    cameras_payload = [
        {"camera_id": cam.camera_id, "active": cam.camera_id == cameras.active_camera_id, **cam.to_previs_dict()}
        for cam in cameras.cameras()
    ]
    lights_payload = [light.to_dict() for light in lighting.lights()]

    m1 = build_blender_exchange_manifest(
        project_id="proj_k04",
        scene_id="scene_01",
        stage_digest=stage_digest,
        assets=assets_payload,
        cameras=cameras_payload,
        lights=lights_payload,
        mode="dry_run",
    )
    m2 = build_blender_exchange_manifest(
        project_id="proj_k04",
        scene_id="scene_01",
        stage_digest=stage_digest,
        assets=assets_payload,
        cameras=cameras_payload,
        lights=lights_payload,
        mode="dry_run",
    )
    assert m1.schema_version == EXCHANGE_SCHEMA_VERSION
    assert m1.to_canonical_json() == m2.to_canonical_json()
    assert m1.manifest_digest == m2.manifest_digest
    assert verify_blender_exchange_manifest(m1.to_dict()) is True

    tampered_manifest = m1.to_dict()
    tampered_manifest["stage_digest"] = "sha256:" + "0" * 64
    assert verify_blender_exchange_manifest(tampered_manifest) is False


def test_k04_integration_gates_live_blender_and_pinned_override(tmp_path):
    reg = AssetRegistry()
    v1_glb = tmp_path / "prop_v1.glb"
    v1_glb.write_bytes(_make_glb(b"prop-v1"))

    imported = import_and_pin_3d_asset(
        reg,
        asset_id="prop_lantern",
        project_id="proj_k04",
        file_path=v1_glb,
        allowed_root=tmp_path,
        holder="scene:S01",
        version=1,
    )
    stage, lighting, cameras = _build_demo_stage(imported["asset"]["asset_id"])
    stage.lock_node("set_taipei")

    # 1) 鎖定節點不可被覆寫或移除
    with pytest.raises(SceneStageError) as exc_stage:
        stage.update_node("set_taipei", transform=Transform3D(position=(9.0, 0.0, 0.0)))
    assert exc_stage.value.code == "SCENE_NODE_LOCKED"

    # 2) 已 pin 之 3D 資產被不同內容覆寫同版本 → 拒止 ASSET_PINNED_OVERRIDE
    bad_glb = tmp_path / "prop_v1_tampered.glb"
    bad_glb.write_bytes(_make_glb(b"prop-v1-tampered"))
    with pytest.raises(AssetRegistryError) as exc_pin:
        import_and_pin_3d_asset(
            reg,
            asset_id="prop_lantern",
            project_id="proj_k04",
            file_path=bad_glb,
            allowed_root=tmp_path,
            holder="scene:S01",
            version=1,
        )
    assert exc_pin.value.code == "ASSET_PINNED_OVERRIDE"

    # 3) Blender live_gpu_gated 未帶明確核准令牌 → 拒止 BLENDER_LIVE_GATED
    stage_digest = "sha256:" + compute_scene_digest(stage, lighting, cameras)
    with pytest.raises(Scene3DExchangeError) as exc_gate:
        build_blender_exchange_manifest(
            project_id="proj_k04",
            scene_id="scene_01",
            stage_digest=stage_digest,
            assets=[{"asset_id": "prop_lantern", "version": 1}],
            cameras=[export_previs_camera_dict(cameras)],
            lights=[l.to_dict() for l in lighting.lights()],
            mode="live_gpu_gated",
        )
    assert exc_gate.value.code == "BLENDER_LIVE_GATED"
