"""K05-FIX 桥接测试（FILMPRINT-K05-FIX-BRIDGE-R2）：真实 ShotContract → 检查器对映＋approve_proposal 连戏 fail-open 修复。

背景（K05_CLAUDE_FINAL_REVIEW §2）：K05-B 检查器原本只读顶层扁平键，K05-A 契约把资料放在
camera.axis.* 巢状——真实 ShotContract 送进检查器「侦测不到任何违规」（fail-open）。
本测试用**真实 ShotContract 实例**证明修复：SCREEN_DIRECTION／AXIS_180／crossing 豁免与拒绝、
approve_proposal 缺 shot_pair_current 时的真实连戏检查与 unassessed 回报。
"""
from __future__ import annotations

import copy

import pytest

from app.director_core.cinematography_rules import (
    CameraMovement,
    ShotSize,
    evaluate_sequence_cinematography,
    evaluate_shot_pair_cinematography,
    extract_cinematography_input,
)
from app.director_core.contract import ShotContract
from app.director_core.director_ai import DirectorProposalStore


def _contract(shot_id: str, *, screen_direction: str | None = None,
              crossing_exception: bool | None = None, crossing_reason: str | None = None,
              axis_side: str | None = None, scene_id: str = "SC1",
              revision: int = 1) -> ShotContract:
    """真实 ShotContract（camera.axis.* 巢状；axis_side 经 extensions 合规载体）。"""
    camera: dict = {}
    axis: dict = {}
    if screen_direction is not None:
        axis["screen_direction"] = screen_direction
    if crossing_exception is not None:
        axis["crossing_exception"] = crossing_exception
    if crossing_reason is not None:
        axis["crossing_reason"] = crossing_reason
    if axis:
        camera["axis"] = axis
    data: dict = {"shot_id": shot_id, "project_id": 1, "director_mode": "live_action_drama",
                  "revision": revision, "scene_id": scene_id}
    if camera:
        data["camera"] = camera
    if axis_side is not None:
        data["extensions"] = {"axis_side": axis_side}
    return ShotContract.model_validate(data)


def _codes(violations) -> list[str]:
    return [v.code for v in violations]


# ------------------------------------------------------------------ extract 对映

def test_extract_maps_real_shot_contract_nested_axis():
    contract = _contract("S1", screen_direction="left_to_right",
                         crossing_exception=True, crossing_reason="disorientation beat",
                         axis_side="left")
    before = contract.model_dump()
    d = extract_cinematography_input(contract)
    assert d["shot_id"] == "S1" and d["scene_id"] == "SC1"
    assert d["screen_direction"] == "left_to_right", "camera.axis.screen_direction 必须摊平到顶层键"
    assert d["crossing_exception"] is True
    assert d["crossing_reason"] == "disorientation beat"
    assert d["axis_side"] == "left", "extensions 合规载体必须读出"
    assert contract.model_dump() == before, "extract 不得修改输入"


def test_extract_flat_dict_passthrough_and_idempotent():
    flat = {"shot_id": "S1", "screen_direction": "right_to_left", "axis_side": "left"}
    snapshot = copy.deepcopy(flat)
    d1 = extract_cinematography_input(flat)
    d2 = extract_cinematography_input(d1)
    assert d1 == snapshot and d2 == d1, "扁平 dict 浅拷贝原样、幂等"
    assert flat == snapshot, "原 dict 不得被修改"


def test_extract_ots_equivalence_and_none_safe():
    assert extract_cinematography_input({"shot_size": "ots"})["shot_size"] == "over_the_shoulder"
    assert extract_cinematography_input({"shot_size": ShotSize.OTS})["shot_size"] == "over_the_shoulder"
    assert extract_cinematography_input({"shot_size": "over_the_shoulder"})["shot_size"] == "over_the_shoulder"
    assert extract_cinematography_input({"shot_size": "medium"})["shot_size"] == "medium"
    assert extract_cinematography_input(None) == {}
    assert extract_cinematography_input({}) == {}


def test_camera_movement_docstring_15_values_14_categories():
    assert len(CameraMovement) == 15, "K05-B 保持 15 值（rack_focus 与 follow_focus 分开）"
    assert "15 值涵蓋 14 類" in (CameraMovement.__doc__ or ""), "docstring 口径更新"


# ------------------------------------------------------------------ 真实 ShotContract 违规侦测（核心证明）

def test_real_contracts_screen_direction_violation_detected():
    c1 = _contract("S1", screen_direction="left_to_right")
    c2 = _contract("S2", screen_direction="right_to_left")
    pair = evaluate_shot_pair_cinematography(c1, c2)
    assert "SCREEN_DIRECTION" in _codes(pair), "真实 ShotContract 反向画面方向必须被抓到（修复前为 []）"
    seq = evaluate_sequence_cinematography([c1, c2])
    assert "SCREEN_DIRECTION" in _codes(seq)


def test_real_contracts_axis180_exception_waived_with_reason():
    c1 = _contract("S1", axis_side="left")
    c2 = _contract("S2", axis_side="right", crossing_exception=True,
                   crossing_reason="disorientation beat")
    violations = evaluate_shot_pair_cinematography(c1, c2)
    axis = [v for v in violations if v.code == "AXIS_180"]
    assert len(axis) == 1
    assert axis[0].severity == "info"
    assert axis[0].evidence["waived"] is True
    assert axis[0].evidence["crossing_reason"] == "disorientation beat"


def test_real_contracts_axis180_no_reason_rejected():
    """「缺理由」两层实证：契约层拒绝构建（K05-A 严格）；检查器层（非契约输入）fail-closed。"""
    from pydantic import ValidationError
    # 契约层：crossing_exception=True 而無 crossing_reason → ShotContract 构建即被拒
    # （故真实 ShotContract 世界里「有例外旗标却无理由」的锁不可能存在——契约先挡）
    with pytest.raises(ValidationError):
        _contract("S2", axis_side="right", crossing_exception=True)
    # 检查器层（扁平 dict 等非契约输入的纵深防御）：exception=True 缺理由 → AXIS_180 error
    c1 = {"shot_id": "S1", "scene_id": "SC1", "axis_side": "left"}
    c2 = {"shot_id": "S2", "scene_id": "SC1", "axis_side": "right", "crossing_exception": True}
    axis = [v for v in evaluate_shot_pair_cinematography(c1, c2) if v.code == "AXIS_180"]
    assert len(axis) == 1
    assert axis[0].severity == "error"
    assert axis[0].evidence["waived"] is False
    assert axis[0].evidence["reason_missing"] is True


def test_real_contracts_axis180_no_exception_flag_is_error():
    c1 = _contract("S1", axis_side="left")
    c2 = _contract("S2", axis_side="right")  # 无 crossing_exception
    axis = [v for v in evaluate_shot_pair_cinematography(c1, c2) if v.code == "AXIS_180"]
    assert len(axis) == 1 and axis[0].severity == "error"
    assert axis[0].evidence["waived"] is False


def test_real_contracts_same_direction_no_violation():
    c1 = _contract("S1", screen_direction="left_to_right", axis_side="left")
    c2 = _contract("S2", screen_direction="left_to_right", axis_side="left")
    assert _codes(evaluate_shot_pair_cinematography(c1, c2)) == []


# ------------------------------------------------------------------ approve_proposal fail-open 修复

def test_approve_proposal_uses_new_shot_continuity_without_shot_pair_current():
    store = DirectorProposalStore()
    target = _contract("S1", revision=1, screen_direction="right_to_left")
    store.propose(proposal_id="P1", target_shot_id="S1", source={"agent": "test"},
                  suggestions=[{"field": "camera", "value": {"axis": {"screen_direction": "left_to_right"}},
                                "rationale": "reverse for tension", "confidence": 0.9}],
                  base_revision=1)
    approved, new_shot = store.approve_proposal(
        "P1", target, reviewer_id="dir-1", reviewer_type="human",
        previous_shot_for_continuity={"shot_id": "S0", "scene_id": "SC1",
                                      "screen_direction": "right_to_left"})
    assert new_shot.camera.axis.screen_direction == "left_to_right"
    codes = [v["code"] for v in approved.continuity_summary]
    assert "SCREEN_DIRECTION" in codes, "缺 shot_pair_current 时必须以 new_shot 做真实连戏检查"
    assert approved.approval_state.value == "approved"


def test_approve_proposal_unassessed_when_both_sides_lack_data():
    store = DirectorProposalStore()
    target = _contract("S2", revision=1)  # 无 camera.axis、无 axis_side
    store.propose(proposal_id="P2", target_shot_id="S2", source={"agent": "test"},
                  suggestions=[{"field": "title", "value": "v2", "rationale": "rename",
                                "confidence": 0.7}],
                  base_revision=1)
    approved, new_shot = store.approve_proposal(
        "P2", target, reviewer_id="dir-1", reviewer_type="human",
        previous_shot_for_continuity={"shot_id": "S1", "scene_id": "SC1"})
    assert len(approved.continuity_summary) >= 1, "绝不可静默回空（fail-open）"
    entry = approved.continuity_summary[0]
    assert entry["continuity_status"] == "unassessed"
    assert entry["reason"] == "insufficient_cinematography_data"
    assert entry["code"] == "CONTINUITY_UNASSESSED"


def test_approve_proposal_axis180_waived_via_new_shot_axis_data():
    """跨轴豁免经 new_shot 实证：target extensions(axis_side=left) 继承＋camera 建议带例外理由；
    previous axis_side=right → 跨轴；new_shot 的 crossing_exception+reason → 豁免（info/waived）。
    （axis_side 非契约宣告栏位、extensions 非允许建议栏位——故跨轴侧别经 target extensions 携带。）"""
    store = DirectorProposalStore()
    target = _contract("S3", revision=1, axis_side="left")
    store.propose(proposal_id="P3", target_shot_id="S3", source={"agent": "test"},
                  suggestions=[{"field": "camera",
                                "value": {"axis": {"screen_direction": "left_to_right",
                                                   "crossing_exception": True,
                                                   "crossing_reason": "disorientation beat"}},
                                "rationale": "deliberate crossing", "confidence": 0.8}],
                  base_revision=1)
    approved, new_shot = store.approve_proposal(
        "P3", target, reviewer_id="dir-1", reviewer_type="human",
        previous_shot_for_continuity={"shot_id": "S2", "scene_id": "SC1", "axis_side": "right"})
    assert new_shot.extensions.get("axis_side") == "left", "target extensions 必须继承到 new_shot"
    assert new_shot.camera.axis.crossing_exception is True
    axis = [v for v in approved.continuity_summary if v["code"] == "AXIS_180"]
    assert axis, "new_shot 跨轴＋例外理由必须产生 AXIS_180 豁免记录"
    assert axis[0]["severity"] == "info" and axis[0]["evidence"]["waived"] is True
