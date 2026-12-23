"""FP180-A8 CPU 合約測試：白模預演→動態模型控制輸入（沿用既有真實物件）。"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.services.kepu_continuity import previous_shot
from app.services.previs_control_contract import (
    PrevisControlError,
    attach_previs_assets,
    build_dynamic_model_control_plan,
    missing_control_inputs,
    validate_first_last_frame_continuity,
)
from app.services.scene3d_exchange import verify_blender_exchange_manifest
from app.services.scene3d_stage import MultiCamRig


def _rig() -> MultiCamRig:
    rig = MultiCamRig()
    rig.add_camera("camA", yaw=25.0, pitch=20.0, distance=8.0, fov=50.0)
    return rig


def _char(name: str, ref: str = "turnaround-asset-1", region=None) -> dict:
    return {"name": name, "ref_asset_id": ref,
            "region": region or {"x": 0.05, "y": 0.2, "w": 0.3, "h": 0.6}}


def _control() -> dict:
    return {"pose": "pose_ref.png", "depth": "depth_ref.png", "mask": "mask_ref.png"}


def _chained_shots() -> list[dict]:
    """逐鏡 1／2／3 人配置（各自不同 region）；首尾幀連戲（上一鏡尾幀＝下一鏡首幀）。"""
    return [
        {"shot_id": "shot-01", "duration_sec": 2, "characters": [_char("主角")],
         "control": _control(), "first_frame": "f0", "last_frame": "f1"},
        {"shot_id": "shot-02", "duration_sec": 2,
         "characters": [_char("主角"), _char("女主", ref="turnaround-asset-2",
                                             region={"x": 0.4, "y": 0.2, "w": 0.3, "h": 0.6})],
         "control": _control(), "first_frame": "f1", "last_frame": "f2"},
        {"shot_id": "shot-03", "duration_sec": 2,
         "characters": [_char("主角"), _char("女主", ref="turnaround-asset-2",
                                             region={"x": 0.4, "y": 0.2, "w": 0.3, "h": 0.6}),
                        _char("配角", ref="turnaround-asset-3",
                              region={"x": 0.65, "y": 0.2, "w": 0.3, "h": 0.6})],
         "control": _control(), "first_frame": "f2", "last_frame": "f3"},
    ]


def test_build_ok_with_real_camrig_and_three_configs():
    plan = build_dynamic_model_control_plan(_chained_shots(), cameras=_rig(), fps=24)
    assert plan["total_sec"] == 6.0
    assert [len(s["characters"]) for s in plan["shots"]] == [1, 2, 3]
    assert all(c["occlusion_tracking"] == "placeholder" for s in plan["shots"] for c in s["characters"])
    traj = plan["shots"][0]["camera_trajectory"]
    assert traj["camera_id"] == "camA" and traj["yaw"] == 25.0 and traj["fov"] == 50.0
    assert plan["shots"][1]["start_sec"] == 2.0 and plan["shots"][1]["end_sec"] == 4.0
    validate_first_last_frame_continuity(plan)  # 連戲通過不 raise


def test_missing_inputs_fail_closed_with_shot_and_timecode():
    shots = _chained_shots()
    shots[1]["control"].pop("mask")
    shots[1]["characters"][0]["region"] = {"x": 0.1}
    with pytest.raises(PrevisControlError) as ctx:
        build_dynamic_model_control_plan(shots, cameras=_rig())
    assert ctx.value.code == "CONTROL_MISSING"
    text = repr(ctx.value.details)
    assert "shot-02" in text and "2.00s-4.00s" in text
    assert "mask" in text and "region" in text


def test_missing_camera_trajectory_fail_closed():
    with pytest.raises(PrevisControlError) as ctx:
        build_dynamic_model_control_plan(_chained_shots(), cameras=None)
    assert ctx.value.code == "CONTROL_MISSING"
    assert any("相機軌跡缺失" in str(v) for v in ctx.value.details["violations"])


def test_continuity_break_reports_prev_next_and_timecode():
    plan = build_dynamic_model_control_plan(_chained_shots(), cameras=_rig())
    plan["shots"][2]["first_frame"] = "mismatch"
    with pytest.raises(PrevisControlError) as ctx:
        validate_first_last_frame_continuity(plan)
    assert ctx.value.code == "CONTINUITY_BREAK"
    detail = ctx.value.details["breaks"][0]
    assert detail["prev_shot"] == "shot-02" and detail["next_shot"] == "shot-03"
    assert detail["timecode"] == "4.00s"


def test_character_bounds_fail_closed():
    zero = _chained_shots()
    zero[0]["characters"] = []
    four = _chained_shots()
    four[2]["characters"] = [_char(f"p{i}", ref=f"r{i}") for i in range(4)]
    with pytest.raises(PrevisControlError):
        build_dynamic_model_control_plan(zero, cameras=_rig())
    with pytest.raises(PrevisControlError):
        build_dynamic_model_control_plan(four, cameras=_rig())


def test_object_shots_compat_with_kepu_previous_shot():
    """A6 教訓：不只手寫 dict——用屬性物件（kepu_continuity 同款形狀）驗相容。"""
    obj_shots = [
        SimpleNamespace(shot_id=f"obj-{i}", shot_no=i + 1, duration_sec=2,
                        characters=[_char("主角")], control=_control(),
                        first_frame=f"g{i}", last_frame=f"g{i + 1}")
        for i in range(2)
    ]
    plan = build_dynamic_model_control_plan(obj_shots, cameras=_rig())
    assert plan["shots"][0]["shot_id"] == "obj-0"
    validate_first_last_frame_continuity(plan)
    # kepu_continuity 既有真實函式（shot_no 形狀）：shot_no=2 之上一鏡即 obj-0
    assert previous_shot(obj_shots, 2) is obj_shots[0]


def test_blender_unavailable_does_not_fail_and_bad_manifest_rejected():
    plan = build_dynamic_model_control_plan(_chained_shots(), cameras=_rig())
    out = attach_previs_assets(plan, None)  # 缺 Blender／manifest：不失敗
    assert out["previs_assets"] == {"blender_unavailable": True}
    assert verify_blender_exchange_manifest({"not": "a manifest"}) is False
    with pytest.raises(PrevisControlError) as ctx:
        attach_previs_assets(plan, {"not": "a manifest"})
    assert ctx.value.code == "PREVIS_ASSET_INVALID"


def test_missing_control_inputs_helper_lists_entries():
    plan = build_dynamic_model_control_plan(_chained_shots(), cameras=_rig())
    assert missing_control_inputs(plan) == []
    plan["shots"][1]["control"]["depth"] = None
    plan["shots"][2]["last_frame"] = ""
    listed = missing_control_inputs(plan)
    assert "shot-02@2.00s-4.00s:depth" in listed
    assert "shot-03@4.00s-6.00s:last_frame" in listed


# ---------------------------------------------------------------------------
# FP180-A8-FIX1（只追加）：M1 逐檔驗證、M2 有限數值、M3 相機型別、M4/M5 驗證缺口
# ---------------------------------------------------------------------------

import hashlib  # noqa: E402
import struct  # noqa: E402

from app.services.scene3d_exchange import (  # noqa: E402
    _canonical_digest,
    build_blender_exchange_manifest,
)


def _glb(root, name="white.glb", payload=b"box"):
    data = b"glTF" + struct.pack("<II", 2, 12 + len(payload)) + payload
    root.mkdir(parents=True, exist_ok=True)
    (root / name).write_bytes(data)
    return root / name


def _manifest(path, sha):
    return build_blender_exchange_manifest(
        project_id="p1", scene_id="sc1", stage_digest="d" * 64,
        assets=[{"path": str(path), "sha256": sha}],
        cameras=[], lights=[], mode="dry_run").to_dict()


def test_m1_valid_manifest_verifies_real_file(tmp_path):
    plan = build_dynamic_model_control_plan(_chained_shots(), cameras=_rig())
    f = _glb(tmp_path / "assets")
    manifest = _manifest(f, hashlib.sha256(f.read_bytes()).hexdigest())
    out = attach_previs_assets(plan, manifest, allowed_root=tmp_path / "assets")
    assert out["previs_assets"]["manifest_verified"] is True
    assert out["previs_assets"]["asset_count"] == 1
    assert plan.get("previs_assets") == {"blender_unavailable": True}  # 不原地改寫呼叫端 plan


def test_m1_tampered_file_rejected(tmp_path):
    f = _glb(tmp_path / "assets")
    good_sha = hashlib.sha256(f.read_bytes()).hexdigest()
    manifest = _manifest(f, good_sha)
    f.write_bytes(b"glTF" + struct.pack("<II", 2, 16) + b"TAMPERED")
    with pytest.raises(PrevisControlError) as ctx:
        attach_previs_assets(_chained_plan(), manifest, allowed_root=tmp_path / "assets")
    assert ctx.value.code == "PREVIS_ASSET_INVALID" and "sha256" in str(ctx.value)


def test_m1_deleted_file_rejected(tmp_path):
    f = _glb(tmp_path / "assets")
    manifest = _manifest(f, hashlib.sha256(f.read_bytes()).hexdigest())
    f.unlink()
    with pytest.raises(PrevisControlError) as ctx:
        attach_previs_assets(_chained_plan(), manifest, allowed_root=tmp_path / "assets")
    assert ctx.value.code == "PREVIS_ASSET_INVALID"


def test_m1_path_escape_absolute_and_unc_rejected(tmp_path):
    inside = _glb(tmp_path / "assets")
    outside = tmp_path / "outside" / "o.glb"
    outside.parent.mkdir(parents=True, exist_ok=True)
    outside.write_bytes(inside.read_bytes())
    plan = _chained_plan()
    for bad_path in (str(outside), "../outside/o.glb", "\\\\server\\share\\a.glb", "C:/Windows/win.ini"):
        manifest = _manifest(bad_path, hashlib.sha256(outside.read_bytes()).hexdigest())
        with pytest.raises(PrevisControlError) as ctx:
            attach_previs_assets(plan, manifest, allowed_root=tmp_path / "assets")
        assert ctx.value.code == "PREVIS_ASSET_INVALID"


def test_m1_empty_assets_and_recomputed_digest_attack_rejected(tmp_path):
    f = _glb(tmp_path / "assets")
    real_sha = hashlib.sha256(f.read_bytes()).hexdigest()
    plan = _chained_plan()
    empty = build_blender_exchange_manifest(
        project_id="p1", scene_id="sc1", stage_digest="d" * 64,
        assets=[], cameras=[], lights=[], mode="dry_run").to_dict()
    with pytest.raises(PrevisControlError):
        attach_previs_assets(plan, empty, allowed_root=tmp_path / "assets")
    # 攻擊：改 asset sha256 並重算 manifest digest → 逐檔實算比對仍拒
    forged = build_blender_exchange_manifest(
        project_id="p1", scene_id="sc1", stage_digest="d" * 64,
        assets=[{"path": str(f), "sha256": "0" * 64}],
        cameras=[], lights=[], mode="dry_run").to_dict()
    payload = {k: forged[k] for k in ("schema_version", "project_id", "scene_id",
                                      "stage_digest", "assets", "cameras", "lights", "mode")}
    forged["manifest_digest"] = _canonical_digest(payload)
    assert forged["manifest_digest"] != "0" * 64  # digest 已重算（模擬攻擊者能力）
    with pytest.raises(PrevisControlError) as ctx:
        attach_previs_assets(plan, forged, allowed_root=tmp_path / "assets")
    assert ctx.value.code == "PREVIS_ASSET_INVALID" and "sha256" in str(ctx.value)


def _chained_plan():
    return build_dynamic_model_control_plan(_chained_shots(), cameras=_rig())


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), 10**400])
def test_m2_nonfinite_duration_and_fps_rejected_as_contract_error(bad):
    shots = _chained_shots()
    shots[0]["duration_sec"] = bad
    with pytest.raises(PrevisControlError):
        build_dynamic_model_control_plan(shots, cameras=_rig())
    with pytest.raises(PrevisControlError):
        build_dynamic_model_control_plan(_chained_shots(), cameras=_rig(), fps=bad)


def test_m3_non_rig_cameras_rejected():
    for bad in (object(), {"camA": {}}, "camA"):
        with pytest.raises(PrevisControlError) as ctx:
            build_dynamic_model_control_plan(_chained_shots(), cameras=bad)
        assert ctx.value.code == "PREVIS_INVALID"


def test_m4_duplicate_shot_id_and_characters_and_overlap_rejected():
    dup_id = _chained_shots()
    dup_id[1]["shot_id"] = "shot-01"
    with pytest.raises(PrevisControlError) as ctx:
        build_dynamic_model_control_plan(dup_id, cameras=_rig())
    assert ctx.value.code == "DUPLICATE_SHOT_ID"
    same_name = _chained_shots()
    same_name[2]["characters"][1] = _char("主角")
    with pytest.raises(PrevisControlError):
        build_dynamic_model_control_plan(same_name, cameras=_rig())
    same_ref = _chained_shots()
    same_ref[2]["characters"][1] = _char("配角", ref="turnaround-asset-1")
    with pytest.raises(PrevisControlError):
        build_dynamic_model_control_plan(same_ref, cameras=_rig())
    overlap = _chained_shots()
    overlap[1]["characters"][1] = _char("女主", ref="turnaround-asset-2",
                                        region={"x": 0.05, "y": 0.2, "w": 0.3, "h": 0.6})  # 與主角完全重疊
    with pytest.raises(PrevisControlError) as ctx:
        build_dynamic_model_control_plan(overlap, cameras=_rig())
    assert "完全重疊" in str(ctx.value.details)


@pytest.mark.parametrize("region", [
    {"x": 0.1, "y": 0.2, "w": 0.95, "h": 0.6},   # x+w>1
    {"x": 0.1, "y": 0.2, "w": 0.3, "h": 0.9},    # y+h>1
    {"x": "0.1", "y": 0.2, "w": 0.3, "h": 0.6},  # 字串數字
    {"x": True, "y": 0.2, "w": 0.3, "h": 0.6},   # bool
    {"x": float("nan"), "y": 0.2, "w": 0.3, "h": 0.6},  # NaN
])
def test_m4_region_bounds_and_coercion_rejected(region):
    shots = _chained_shots()
    shots[0]["characters"][0]["region"] = region
    with pytest.raises(PrevisControlError):
        build_dynamic_model_control_plan(shots, cameras=_rig())


def test_m5_control_ref_format_and_caps():
    shots = _chained_shots()
    shots[0]["control"]["pose"] = "../../etc/passwd"
    with pytest.raises(PrevisControlError):
        build_dynamic_model_control_plan(shots, cameras=_rig())
    bad2 = _chained_shots()
    bad2[0]["control"]["mask"] = "C:/Windows/evil.png"
    with pytest.raises(PrevisControlError):
        build_dynamic_model_control_plan(bad2, cameras=_rig())
    zero = _chained_shots()
    zero[0]["characters"][0]["name"] = "主\u200b角"
    with pytest.raises(PrevisControlError):
        build_dynamic_model_control_plan(zero, cameras=_rig())
    with pytest.raises(PrevisControlError) as ctx:
        build_dynamic_model_control_plan(
            [{"shot_id": f"s{i}", "duration_sec": 1, "characters": [_char("主角")],
              "control": _control(), "first_frame": "a", "last_frame": "b"} for i in range(201)],
            cameras=_rig())
    assert ctx.value.code == "LIMIT_EXCEEDED"


def test_fix1_normal_plan_not_killed():
    """M4 上限不誤殺：600 秒 × 40 鏡正常案例。"""
    shots = [{"shot_id": f"shot-{i:02d}", "duration_sec": 15,
              "characters": [_char("主角", ref="turnaround-asset-1",
                                       region={"x": 0.05 * (i % 10), "y": 0.2, "w": 0.3, "h": 0.6})],
              "control": _control(),
              "first_frame": f"f{i}", "last_frame": f"f{i + 1}"}
             for i in range(40)]
    plan = build_dynamic_model_control_plan(shots, cameras=_rig())
    assert plan["total_sec"] == 600.0 and len(plan["shots"]) == 40
    validate_first_last_frame_continuity(plan)


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
