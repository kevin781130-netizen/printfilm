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
            "region": region or {"x": 0.1, "y": 0.2, "w": 0.3, "h": 0.6}}


def _control() -> dict:
    return {"pose": "pose_ref.png", "depth": "depth_ref.png", "mask": "mask_ref.png"}


def _chained_shots() -> list[dict]:
    """逐鏡 1／2／3 人配置；首尾幀連戲（上一鏡尾幀＝下一鏡首幀）。"""
    return [
        {"shot_id": "shot-01", "duration_sec": 2, "characters": [_char("主角")],
         "control": _control(), "first_frame": "f0", "last_frame": "f1"},
        {"shot_id": "shot-02", "duration_sec": 2,
         "characters": [_char("主角"), _char("女主", ref="turnaround-asset-2")],
         "control": _control(), "first_frame": "f1", "last_frame": "f2"},
        {"shot_id": "shot-03", "duration_sec": 2,
         "characters": [_char("主角"), _char("女主", ref="turnaround-asset-2"),
                        _char("配角", ref="turnaround-asset-3")],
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


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
