"""KNIFE 04 切片 B：scene3d_stage 純 CPU 測試（L1 層級座標／L2 防環鎖定／L3 多機位橋接／L4 digest 與序列化）。"""
from __future__ import annotations

import copy
import json
import math
import random

import pytest

from app.services import scene3d_stage as s3
from app.services.scene3d_stage import (
    LightingRig, MultiCamRig, SceneStage, SceneStageError, Transform3D,
    compute_scene_digest, export_previs_camera_dict,
)


def T(p=(0, 0, 0), r=(0, 0, 0), s=(1, 1, 1)) -> Transform3D:
    return Transform3D(p, r, s)


def code_of(fn, *a, **kw) -> str:
    with pytest.raises(SceneStageError) as exc:
        fn(*a, **kw)
    return exc.value.code


def approx3(a, b, tol=1e-6):
    return all(abs(x - y) <= tol for x, y in zip(a, b))


# ============================================================ L0 Transform3D

@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf"), "1", None, True, 1e12])
def test_transform_rejects_non_finite_or_bad_position(bad):
    assert code_of(Transform3D, (bad, 0, 0)) == "SCENE_INVALID_TRANSFORM"


@pytest.mark.parametrize("bad", [0, -1, float("nan"), float("inf"), 1e9])
def test_transform_scale_must_be_positive_finite(bad):
    assert code_of(Transform3D, (0, 0, 0), (0, 0, 0), (1, bad, 1)) == "SCENE_INVALID_TRANSFORM"


def test_transform_rejects_wrong_length_and_nan_rotation():
    assert code_of(Transform3D, (0, 0)) == "SCENE_INVALID_TRANSFORM"
    assert code_of(Transform3D, (0, 0, 0), (float("nan"), 0, 0)) == "SCENE_INVALID_TRANSFORM"


def test_transform_normalizes_negative_zero():
    t = Transform3D((-0.0, 0, 0))
    assert math.copysign(1.0, t.position[0]) == 1.0
    assert json.dumps(t.to_dict()) == json.dumps(Transform3D((0.0, 0, 0)).to_dict())


# ============================================================ L1 層級與世界座標

def test_world_translation_composes_through_hierarchy():
    st = SceneStage()
    st.add_node("set1", "set", transform=T(p=(10, 0, 0)))
    st.add_node("actor", "character", parent_id="set1", transform=T(p=(1, 2, 3)))
    w = st.compute_world_transform("actor")
    assert approx3(w.position, (11, 2, 3))
    assert approx3(w.scale, (1, 1, 1))


def test_world_rotation_z90_moves_child():
    st = SceneStage()
    st.add_node("pivot", "set", transform=T(r=(0, 0, 90)))
    st.add_node("p", "prop", parent_id="pivot", transform=T(p=(1, 0, 0)))
    w = st.compute_world_transform("p")
    assert approx3(w.position, (0, 1, 0))
    assert approx3(w.rotation_deg, (0, 0, 90))


def test_world_rotation_y90_and_x90_axes():
    st = SceneStage()
    st.add_node("a", "set", transform=T(r=(0, 90, 0)))
    st.add_node("b", "prop", parent_id="a", transform=T(p=(1, 0, 0)))
    assert approx3(st.compute_world_transform("b").position, (0, 0, -1))
    st.add_node("c", "set", transform=T(r=(90, 0, 0)))
    st.add_node("d", "prop", parent_id="c", transform=T(p=(0, 1, 0)))
    assert approx3(st.compute_world_transform("d").position, (0, 0, 1))


def test_world_scale_multiplies_and_scales_child_offset():
    st = SceneStage()
    st.add_node("big", "set", transform=T(s=(2, 2, 2)))
    st.add_node("p", "prop", parent_id="big", transform=T(p=(1, 1, 1), s=(3, 3, 3)))
    w = st.compute_world_transform("p")
    assert approx3(w.position, (2, 2, 2))
    assert approx3(w.scale, (6, 6, 6))


def test_world_matrix_order_is_translate_rotate_scale():
    st = SceneStage()
    st.add_node("n", "prop", transform=T(p=(5, 0, 0), r=(0, 0, 90), s=(2, 1, 1)))
    w = st.compute_world_transform("n")
    # 局部 +X 單位經 S(x2) 再轉 90°Z → (0,2,0)，再平移 (5,0,0)
    m = w.matrix
    assert approx3((m[0][0], m[1][0], m[2][0]), (0, 2, 0))
    assert approx3(w.position, (5, 0, 0))


def test_euler_roundtrip_via_decomposition():
    st = SceneStage()
    st.add_node("n", "prop", transform=T(r=(20, 30, 40)))
    assert approx3(st.compute_world_transform("n").rotation_deg, (20, 30, 40), 1e-5)


def test_root_world_is_identity_and_root_transform_applies_to_all():
    st = SceneStage()
    assert approx3(st.compute_world_transform("root").position, (0, 0, 0))
    st.update_node("root", transform=T(p=(0, 0, 100)))
    st.add_node("n", "prop", transform=T(p=(1, 0, 0)))
    assert approx3(st.compute_world_transform("n").position, (1, 0, 100))


def test_world_overflow_is_rejected_not_inf():
    st = SceneStage()
    parent = "root"
    for i in range(60):
        nid = f"n{i}"
        st.add_node(nid, "set", parent_id=parent, transform=T(p=(1e8, 0, 0), s=(1e6, 1e6, 1e6)))
        parent = nid
    with pytest.raises(SceneStageError) as exc:
        st.compute_world_transform(parent)
    assert exc.value.code == "SCENE_INVALID_TRANSFORM"


def test_deep_chain_no_recursion_error():
    st = SceneStage()
    parent = "root"
    for i in range(500):
        st.add_node(f"d{i}", "prop", parent_id=parent, transform=T(p=(1, 0, 0)))
        parent = "d%d" % i
    assert approx3(st.compute_world_transform(parent).position, (500, 0, 0))
    assert len(st.ancestors(parent)) == 500


def test_add_node_validation():
    st = SceneStage()
    assert code_of(st.add_node, "x", "monster") == "SCENE_INVALID_KIND"
    assert code_of(st.add_node, "x", "prop", parent_id="nope") == "SCENE_PARENT_NOT_FOUND"
    st.add_node("x", "prop")
    assert code_of(st.add_node, "x", "prop") == "SCENE_NODE_EXISTS"
    assert code_of(st.add_node, "bad id!", "prop") == "SCENE_INVALID_NODE_ID"
    assert code_of(st.add_node, "../x", "prop") == "SCENE_INVALID_NODE_ID"
    assert code_of(st.add_node, "root", "prop") == "SCENE_ROOT_PROTECTED"
    assert code_of(st.add_node, "r2", "root") == "SCENE_ROOT_PROTECTED"
    assert code_of(st.get_node, "ghost") == "SCENE_NODE_NOT_FOUND"
    assert code_of(st.compute_world_transform, "ghost") == "SCENE_NODE_NOT_FOUND"


@pytest.mark.parametrize("ref", ["/etc/passwd", "C:\\x\\y.glb", "a/../b", "..\\x", "a\x00b", "", "x" * 257, 5])
def test_asset_ref_rejects_paths_and_garbage(ref):
    st = SceneStage()
    assert code_of(st.add_node, "n", "prop", asset_ref=ref) == "SCENE_INVALID_ASSET_REF"


def test_asset_ref_accepts_identifiers():
    st = SceneStage()
    assert st.add_node("n", "character", asset_ref="asset:char-001/front").asset_ref == "asset:char-001/front"
    assert st.add_node("m", "prop").asset_ref is None


def test_children_descendants_ancestors_ordering():
    st = SceneStage()
    st.add_node("a", "set")
    st.add_node("b", "prop", parent_id="a")
    st.add_node("c", "prop", parent_id="a")
    st.add_node("d", "prop", parent_id="b")
    assert st.children_of("a") == ["b", "c"]
    assert st.descendants("a") == ["b", "d", "c"]
    assert st.ancestors("d") == ["b", "a", "root"]


def test_remove_node_removes_subtree_and_returns_ids():
    st = SceneStage()
    st.add_node("a", "set")
    st.add_node("b", "prop", parent_id="a")
    assert st.remove_node("a") == ["a", "b"]
    assert len(st) == 1
    assert code_of(st.get_node, "b") == "SCENE_NODE_NOT_FOUND"
    assert code_of(st.remove_node, "root") == "SCENE_ROOT_PROTECTED"
    assert code_of(st.remove_node, "ghost") == "SCENE_NODE_NOT_FOUND"


def test_reparent_keeps_local_transform_changes_world():
    st = SceneStage()
    st.add_node("a", "set", transform=T(p=(10, 0, 0)))
    st.add_node("b", "set", transform=T(p=(0, 20, 0)))
    st.add_node("n", "prop", parent_id="a", transform=T(p=(1, 0, 0)))
    st.update_node("n", parent_id="b")
    assert st.get_node("n").transform.position == (1.0, 0.0, 0.0)
    assert approx3(st.compute_world_transform("n").position, (1, 20, 0))


# ============================================================ L2 防環

def test_cycle_self_parent_detected():
    st = SceneStage()
    st.add_node("a", "set")
    assert code_of(st.update_node, "a", parent_id="a") == "SCENE_CYCLE_DETECTED"


def test_cycle_descendant_parent_detected_and_state_unchanged():
    st = SceneStage()
    st.add_node("a", "set")
    st.add_node("b", "set", parent_id="a")
    st.add_node("c", "set", parent_id="b")
    before = st.compute_stage_digest()
    assert code_of(st.update_node, "a", parent_id="c") == "SCENE_CYCLE_DETECTED"
    assert st.compute_stage_digest() == before
    assert st.get_node("a").parent_id == "root"


def test_root_cannot_be_reparented():
    st = SceneStage()
    st.add_node("a", "set")
    assert code_of(st.update_node, "root", parent_id="a") == "SCENE_ROOT_PROTECTED"


def test_reparent_to_missing_parent():
    st = SceneStage()
    st.add_node("a", "set")
    assert code_of(st.update_node, "a", parent_id="ghost") == "SCENE_PARENT_NOT_FOUND"


def test_from_dict_rejects_cycle_in_serialized_data():
    st = SceneStage()
    st.add_node("a", "set")
    st.add_node("b", "set", parent_id="a")
    data = st.to_dict()
    for n in data["nodes"]:
        if n["node_id"] == "a":
            n["parent_id"] = "b"
    assert code_of(SceneStage.from_dict, data) == "SCENE_CYCLE_DETECTED"


# ============================================================ L2 鎖定

def test_locked_node_rejects_update_remove_reparent():
    st = SceneStage()
    st.add_node("a", "character", transform=T(p=(1, 2, 3)), locked=True)
    st.add_node("b", "set")
    before = st.compute_stage_digest()
    assert code_of(st.update_node, "a", transform=T(p=(9, 9, 9))) == "SCENE_NODE_LOCKED"
    assert code_of(st.update_node, "a", asset_ref="asset:x") == "SCENE_NODE_LOCKED"
    assert code_of(st.update_node, "a", parent_id="b") == "SCENE_NODE_LOCKED"
    assert code_of(st.remove_node, "a") == "SCENE_NODE_LOCKED"
    assert st.compute_stage_digest() == before


def test_unlock_then_update_succeeds():
    st = SceneStage()
    st.add_node("a", "prop", locked=True)
    st.unlock_node("a")
    st.update_node("a", transform=T(p=(4, 0, 0)))
    assert st.get_node("a").transform.position == (4.0, 0.0, 0.0)
    st.lock_node("a")
    assert code_of(st.update_node, "a", transform=T()) == "SCENE_NODE_LOCKED"


def test_locked_ancestor_freezes_subtree_and_blocks_add():
    st = SceneStage()
    st.add_node("set1", "set")
    st.add_node("kid", "prop", parent_id="set1")
    st.lock_node("set1")
    assert code_of(st.update_node, "kid", transform=T(p=(1, 0, 0))) == "SCENE_NODE_LOCKED"
    assert code_of(st.add_node, "new", "prop", parent_id="set1") == "SCENE_NODE_LOCKED"
    assert code_of(st.remove_node, "kid") == "SCENE_NODE_LOCKED"


def test_locked_descendant_blocks_moving_or_removing_ancestor():
    st = SceneStage()
    st.add_node("a", "set")
    st.add_node("b", "character", parent_id="a", locked=True)
    assert code_of(st.update_node, "a", transform=T(p=(5, 0, 0))) == "SCENE_NODE_LOCKED"
    assert code_of(st.remove_node, "a") == "SCENE_NODE_LOCKED"
    # 不移動後代世界姿態的操作（asset_ref）仍可
    st.update_node("a", asset_ref="asset:set-a")
    assert st.get_node("a").asset_ref == "asset:set-a"
    assert st.get_node("b") is not None


def test_cannot_move_node_under_locked_parent():
    st = SceneStage()
    st.add_node("lockedset", "set", locked=True)
    st.add_node("n", "prop")
    assert code_of(st.update_node, "n", parent_id="lockedset") == "SCENE_NODE_LOCKED"


def test_locked_world_pose_is_stable_under_failed_ancestor_edit():
    st = SceneStage()
    st.add_node("a", "set", transform=T(p=(1, 0, 0)))
    st.add_node("b", "character", parent_id="a", transform=T(p=(0, 1, 0)), locked=True)
    w0 = st.compute_world_transform("b")
    with pytest.raises(SceneStageError):
        st.update_node("a", transform=T(p=(100, 0, 0)))
    assert st.compute_world_transform("b") == w0


# ============================================================ L3 燈光

def test_lighting_all_types_accepted():
    rig = LightingRig()
    for i, t in enumerate(("key", "fill", "rim", "practical")):
        rig.add_light(f"l{i}", t, intensity=2.0, color_temp_k=3200, position=(1, 2, 3))
    rig.add_light("amb", "ambient", intensity=0.2)
    assert sorted(l.light_type for l in rig.lights()) == ["ambient", "fill", "key", "practical", "rim"]
    assert rig.get_light("amb").position is None


@pytest.mark.parametrize("kw", [
    {"intensity": -0.1}, {"intensity": float("nan")}, {"intensity": float("inf")}, {"intensity": 1e6},
    {"intensity": True}, {"color_temp_k": 999}, {"color_temp_k": 40001}, {"color_temp_k": 0},
    {"color_temp_k": -5600}, {"color_temp_k": float("nan")},
])
def test_light_rejects_bad_intensity_or_temperature(kw):
    rig = LightingRig()
    assert code_of(rig.add_light, "k", "key", position=(0, 0, 1), **kw) == "LIGHT_INVALID"
    assert rig.lights() == []


def test_light_position_rules_and_type():
    rig = LightingRig()
    assert code_of(rig.add_light, "k", "key") == "LIGHT_INVALID"
    assert code_of(rig.add_light, "a", "ambient", position=(0, 0, 0)) == "LIGHT_INVALID"
    assert code_of(rig.add_light, "x", "spot", position=(0, 0, 0)) == "LIGHT_INVALID"
    assert code_of(rig.add_light, "k", "key", position=(float("nan"), 0, 0)) == "LIGHT_INVALID"
    assert code_of(rig.add_light, "bad id", "key", position=(0, 0, 0)) == "LIGHT_INVALID"


def test_light_update_remove_lock_and_missing():
    rig = LightingRig()
    rig.add_light("k", "key", position=(0, 0, 1))
    rig.update_light("k", intensity=3.5, color_temp_k=4300)
    assert rig.get_light("k").intensity == 3.5 and rig.get_light("k").color_temp_k == 4300.0
    assert code_of(rig.update_light, "k", intensity=-1) == "LIGHT_INVALID"
    assert rig.get_light("k").intensity == 3.5, "失敗更新不得改動既有狀態"
    assert code_of(rig.add_light, "k", "fill", position=(0, 0, 0)) == "LIGHT_EXISTS"
    rig.set_locked("k", True)
    assert code_of(rig.update_light, "k", intensity=1.0) == "LIGHT_LOCKED"
    assert code_of(rig.remove_light, "k") == "LIGHT_LOCKED"
    rig.set_locked("k", False)
    rig.remove_light("k")
    assert code_of(rig.get_light, "k") == "LIGHT_NOT_FOUND"
    assert code_of(rig.update_light, "k", intensity=1) == "LIGHT_NOT_FOUND"


def test_light_ambient_update_cannot_gain_position():
    rig = LightingRig()
    rig.add_light("amb", "ambient")
    assert code_of(rig.update_light, "amb", position=(0, 0, 0)) == "LIGHT_INVALID"


# ============================================================ L3 多機位＋previs 橋接

def test_first_camera_becomes_active_and_switch():
    rig = MultiCamRig()
    assert rig.active_camera_id is None
    rig.add_camera("A", yaw=10)
    rig.add_camera("B", yaw=90)
    assert rig.active_camera_id == "A"
    rig.set_active("B")
    assert rig.active_camera_id == "B"
    assert export_previs_camera_dict(rig)["yaw"] == 90.0


def test_set_active_unknown_raises_camera_not_found_and_keeps_active():
    rig = MultiCamRig()
    rig.add_camera("A")
    assert code_of(rig.set_active, "ghost") == "CAMERA_NOT_FOUND"
    assert rig.active_camera_id == "A"
    assert code_of(rig.export_previs_camera_dict, "ghost") == "CAMERA_NOT_FOUND"
    assert code_of(MultiCamRig().export_previs_camera_dict) == "CAMERA_NOT_FOUND"


def test_locked_camera_rejects_update_and_remove():
    rig = MultiCamRig()
    rig.add_camera("A", locked=True)
    before = rig.compute_digest()
    assert code_of(rig.update_camera, "A", yaw=1) == "CAMERA_LOCKED"
    assert code_of(rig.remove_camera, "A") == "CAMERA_LOCKED"
    assert rig.compute_digest() == before
    rig.set_locked("A", False)
    rig.update_camera("A", yaw=1)
    assert rig.get_camera("A").yaw == 1.0


def test_locked_camera_can_still_be_activated():
    rig = MultiCamRig()
    rig.add_camera("A")
    rig.add_camera("B", locked=True)
    rig.set_active("B")
    assert rig.active_camera_id == "B"


def test_remove_active_camera_falls_back_deterministically():
    rig = MultiCamRig()
    for c in ("C", "A", "B"):
        rig.add_camera(c)
    rig.set_active("C")
    rig.remove_camera("C")
    assert rig.active_camera_id == "A"
    rig.remove_camera("A")
    rig.remove_camera("B")
    assert rig.active_camera_id is None


@pytest.mark.parametrize("kw", [
    {"distance": 1.99}, {"distance": 0}, {"distance": -3}, {"distance": float("nan")}, {"distance": 1e4},
    {"fov": 19.9}, {"fov": 110.1}, {"fov": 0}, {"fov": float("inf")},
    {"pitch": 90.1}, {"pitch": -90.1}, {"yaw": float("nan")}, {"yaw": "10"}, {"yaw": True},
])
def test_camera_rejects_values_the_previs_renderer_would_silently_clamp(kw):
    rig = MultiCamRig()
    assert code_of(rig.add_camera, "A", **kw) == "CAMERA_INVALID"
    assert rig.cameras() == []


def test_camera_duplicate_and_missing_and_bad_id():
    rig = MultiCamRig()
    rig.add_camera("A")
    assert code_of(rig.add_camera, "A") == "CAMERA_EXISTS"
    assert code_of(rig.get_camera, "Z") == "CAMERA_NOT_FOUND"
    assert code_of(rig.update_camera, "Z", yaw=1) == "CAMERA_NOT_FOUND"
    assert code_of(rig.add_camera, "bad id") == "CAMERA_INVALID"


def test_export_dict_has_exactly_renderer_keys_in_order_and_float_values():
    rig = MultiCamRig()
    rig.add_camera("A", yaw=30, pitch=-10, distance=12, fov=35)
    d = export_previs_camera_dict(rig, "A")
    assert list(d.keys()) == ["yaw", "pitch", "distance", "fov"]
    assert d == {"yaw": 30.0, "pitch": -10.0, "distance": 12.0, "fov": 35.0}
    assert all(type(v) is float for v in d.values())
    d["yaw"] = 999.0
    assert rig.get_camera("A").yaw == 30.0, "輸出為拷貝，不得回寫機位"


def test_export_default_matches_render_previs_default_camera():
    rig = MultiCamRig()
    rig.add_camera("A")
    assert rig.export_previs_camera_dict() == {"yaw": 25.0, "pitch": 20.0, "distance": 8.0, "fov": 50.0}


def test_export_is_consumable_by_real_previs_renderer(tmp_path):
    """橋接真實驗證：dict 直接餵給 production_pipeline 的軟體預演渲染器（唯讀使用，不改該檔）。"""
    from app.printfilm_studio import production_pipeline as pp

    rig = MultiCamRig()
    rig.add_camera("wide", yaw=10, pitch=15, distance=12, fov=80)
    rig.add_camera("close", yaw=70, pitch=5, distance=3, fov=30)
    out = {}
    for cid in ("wide", "close"):
        spec = {"camera": rig.export_previs_camera_dict(cid),
                "objects": [{"name": "S", "kind": "person", "x": 0.0, "y": 0.0, "z": 0.0, "scale": 1.0,
                             "color": "#b7a0ce"}]}
        size, sha = pp._render_simple_3d_previs_png(tmp_path / f"{cid}.png", shot_id="S1", scene_spec=spec)
        assert size > 0 and len(sha) == 64
        out[cid] = sha
    assert out["wide"] != out["close"], "不同機位必須產生不同預演畫面"
    # 同機位重渲染結果確定
    spec = {"camera": rig.export_previs_camera_dict("wide"),
            "objects": [{"name": "S", "kind": "person", "x": 0.0, "y": 0.0, "z": 0.0, "scale": 1.0,
                         "color": "#b7a0ce"}]}
    _, sha2 = pp._render_simple_3d_previs_png(tmp_path / "wide2.png", shot_id="S1", scene_spec=spec)
    assert sha2 == out["wide"]


def test_validated_range_equals_renderer_clamp_range():
    """若渲染器的夾值範圍日後改變，此測試提醒同步 CAMERA_* 常數。"""
    import inspect
    from app.printfilm_studio import production_pipeline as pp

    src = inspect.getsource(pp._render_simple_3d_previs_png)
    assert f"max({s3.CAMERA_MIN_DISTANCE}," in src
    assert f"max({s3.CAMERA_MIN_FOV}, min({s3.CAMERA_MAX_FOV}," in src


# ============================================================ L4 digest／序列化

def _build():
    st = SceneStage()
    st.add_node("set1", "set", asset_ref="asset:set-1", transform=T(p=(1, 2, 3), r=(0, 45, 0), s=(1, 2, 1)))
    st.add_node("hero", "character", parent_id="set1", asset_ref="asset:hero", transform=T(p=(0.5, 0, -1.25)),
                locked=True)
    st.add_node("lamp", "light", parent_id="set1")
    st.add_node("camnode", "camera")
    lr = LightingRig()
    lr.add_light("key", "key", intensity=3, color_temp_k=3200, position=(2, 3, 4))
    lr.add_light("amb", "ambient", intensity=0.1)
    cr = MultiCamRig()
    cr.add_camera("A", yaw=10)
    cr.add_camera("B", yaw=80, locked=True)
    cr.set_active("B")
    return st, lr, cr


def test_stage_digest_is_64_hex_and_stable():
    st, _, _ = _build()
    d = st.compute_stage_digest()
    assert len(d) == 64 and all(c in "0123456789abcdef" for c in d)
    assert d == st.compute_stage_digest()
    st2, _, _ = _build()
    assert st2.compute_stage_digest() == d


def test_stage_digest_independent_of_insertion_order():
    items = [("a", "set"), ("b", "prop"), ("c", "character"), ("d", "light")]
    digests = set()
    rng = random.Random(7)
    for _ in range(8):
        order = items[:]
        rng.shuffle(order)
        st = SceneStage()
        for nid, kind in order:
            st.add_node(nid, kind, transform=T(p=(ord(nid), 0, 0)))
        digests.add(st.compute_stage_digest())
    assert len(digests) == 1


@pytest.mark.parametrize("mutate", [
    lambda st: st.update_node("lamp", transform=T(p=(0, 0, 0.0001))),
    lambda st: st.update_node("set1", asset_ref="asset:other"),
    lambda st: st.unlock_node("hero"),
    lambda st: st.add_node("extra", "prop"),
    lambda st: st.remove_node("camnode"),
    lambda st: st.update_node("lamp", parent_id="root"),
])
def test_stage_digest_changes_on_any_state_change(mutate):
    st, _, _ = _build()
    before = st.compute_stage_digest()
    mutate(st)
    assert st.compute_stage_digest() != before


def test_digest_unchanged_by_failed_operations():
    st, lr, cr = _build()
    d0 = compute_scene_digest(st, lr, cr)
    for fn in (lambda: st.update_node("hero", transform=T(p=(9, 9, 9))),
               lambda: st.update_node("set1", parent_id="lamp"),
               lambda: st.add_node("hero", "prop"),
               lambda: lr.update_light("key", intensity=-1),
               lambda: cr.update_camera("B", yaw=1),
               lambda: cr.set_active("ghost")):
        with pytest.raises(SceneStageError):
            fn()
    assert compute_scene_digest(st, lr, cr) == d0


def test_scene_digest_covers_all_three_parts():
    st, lr, cr = _build()
    base = compute_scene_digest(st, lr, cr)
    lr.update_light("key", intensity=3.1)
    d1 = compute_scene_digest(st, lr, cr)
    assert d1 != base
    cr.set_active("A")
    d2 = compute_scene_digest(st, lr, cr)
    assert d2 not in (base, d1), "active 機位切換必須改變整體指紋"
    st.add_node("x", "prop")
    assert compute_scene_digest(st, lr, cr) not in (base, d1, d2)


def test_json_roundtrip_preserves_everything():
    st, lr, cr = _build()
    d0 = compute_scene_digest(st, lr, cr)
    st2 = SceneStage.from_json(st.to_json())
    lr2 = LightingRig.from_dict(json.loads(json.dumps(lr.to_dict())))
    cr2 = MultiCamRig.from_dict(json.loads(json.dumps(cr.to_dict())))
    assert compute_scene_digest(st2, lr2, cr2) == d0
    assert st2.get_node("hero").locked is True
    assert cr2.active_camera_id == "B"
    assert cr2.get_camera("B").locked is True
    assert st2.compute_world_transform("hero") == st.compute_world_transform("hero")
    # 還原後的保護行為仍有效
    assert code_of(st2.update_node, "hero", transform=T()) == "SCENE_NODE_LOCKED"
    assert code_of(cr2.update_camera, "B", yaw=1) == "CAMERA_LOCKED"


def test_roundtrip_is_idempotent_text():
    st, _, _ = _build()
    t1 = st.to_json()
    assert SceneStage.from_json(t1).to_json() == t1


def test_to_dict_is_pure_json_types():
    st, lr, cr = _build()
    for obj in (st.to_dict(), lr.to_dict(), cr.to_dict()):
        assert json.loads(json.dumps(obj, allow_nan=False)) == obj


def test_from_dict_rejects_malformed_input():
    st, lr, cr = _build()
    good = st.to_dict()
    bad_version = copy.deepcopy(good); bad_version["schema_version"] = 2
    assert code_of(SceneStage.from_dict, bad_version) == "SCENE_SCHEMA_INVALID"
    extra = copy.deepcopy(good); extra["extra"] = 1
    assert code_of(SceneStage.from_dict, extra) == "SCENE_SCHEMA_INVALID"
    no_root = copy.deepcopy(good); no_root["nodes"] = [n for n in no_root["nodes"] if n["node_id"] != "root"]
    assert code_of(SceneStage.from_dict, no_root) == "SCENE_SCHEMA_INVALID"
    orphan = copy.deepcopy(good)
    for n in orphan["nodes"]:
        if n["node_id"] == "lamp":
            n["parent_id"] = "ghost"
    assert code_of(SceneStage.from_dict, orphan) == "SCENE_PARENT_NOT_FOUND"
    dup = copy.deepcopy(good); dup["nodes"].append(copy.deepcopy(dup["nodes"][1]))
    assert code_of(SceneStage.from_dict, dup) == "SCENE_NODE_EXISTS"
    second_root = copy.deepcopy(good)
    second_root["nodes"].append({"node_id": "root2", "parent_id": None, "kind": "root", "asset_ref": None,
                                 "transform": T().to_dict(), "locked": False})
    assert code_of(SceneStage.from_dict, second_root) == "SCENE_ROOT_PROTECTED"
    bad_scale = copy.deepcopy(good)
    bad_scale["nodes"][1]["transform"]["scale"] = [0, 1, 1]
    assert code_of(SceneStage.from_dict, bad_scale) == "SCENE_INVALID_TRANSFORM"
    bad_path = copy.deepcopy(good)
    bad_path["nodes"][1]["asset_ref"] = "../../secret"
    assert code_of(SceneStage.from_dict, bad_path) == "SCENE_INVALID_ASSET_REF"
    assert code_of(SceneStage.from_json, "{not json") == "SCENE_SCHEMA_INVALID"
    assert code_of(SceneStage.from_dict, []) == "SCENE_SCHEMA_INVALID"
    # JSON 的 NaN token 也必須被拒
    good_text = st.to_json()
    nan_text = good_text.replace('"position":[1.0,2.0,3.0]', '"position":[NaN,2.0,3.0]')
    assert nan_text != good_text
    assert code_of(SceneStage.from_json, nan_text) in ("SCENE_INVALID_TRANSFORM", "SCENE_SCHEMA_INVALID")

    lg = lr.to_dict(); lg["lights"][0]["intensity"] = -1
    assert code_of(LightingRig.from_dict, lg) == "LIGHT_INVALID"
    cg = cr.to_dict(); cg["active_camera_id"] = "ghost"
    assert code_of(MultiCamRig.from_dict, cg) == "CAMERA_NOT_FOUND"
    cg2 = cr.to_dict(); cg2["active_camera_id"] = None
    assert code_of(MultiCamRig.from_dict, cg2) == "CAMERA_INVALID"
    cg3 = cr.to_dict(); cg3["cameras"][0]["fov"] = 5
    assert code_of(MultiCamRig.from_dict, cg3) == "CAMERA_INVALID"


def test_stage_node_cap_enforced(monkeypatch):
    monkeypatch.setattr(s3, "MAX_NODES", 3)
    st = SceneStage()
    st.add_node("a", "prop")
    st.add_node("b", "prop")
    assert code_of(st.add_node, "c", "prop") == "SCENE_TOO_MANY_NODES"


def test_module_has_no_forbidden_scope_or_deps():
    """K05 範圍與新增第三方依賴的靜態護欄。"""
    import inspect
    src = inspect.getsource(s3)
    for forbidden in ("shot_size", "movement", "axis_180", "eyeline", "import bpy", "subprocess", "nvidia", "torch"):
        assert forbidden not in src, forbidden
    imports = {l.split()[1].split(".")[0] for l in src.splitlines() if l.startswith(("import ", "from "))}
    assert imports <= {"__future__", "hashlib", "json", "math", "re", "dataclasses", "typing"}
