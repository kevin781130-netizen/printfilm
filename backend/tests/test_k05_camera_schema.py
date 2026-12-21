"""KNIFE 05-A：Camera/Lens 結構化 schema（L1 enum／參數驗證，L3 K01 相容回歸）。純 CPU。"""
from __future__ import annotations

import json
import math

import pytest
from pydantic import ValidationError

from app.director_core import contract as c
from app.director_core.contract import (
    Camera, CameraAxis, Lens, Movement, PrevisRef, ShotContract, ShotSize,
    camera_from_legacy, normalize_legacy_camera, parse_movement, parse_shot_size,
)

SHOT_SIZES = ["extreme_wide", "wide", "full", "medium_wide", "medium", "medium_close_up", "close_up",
              "extreme_close_up", "insert", "pov", "over_the_shoulder"]
MOVEMENTS = ["pan", "tilt", "dolly_in", "dolly_out", "truck", "tracking", "orbit", "crane", "jib", "zoom",
             "handheld", "steadicam", "whip_pan", "rack_focus"]


def base(**kw):
    d = {"shot_id": "S1", "project_id": 1, "director_mode": "live_action_drama", "revision": 1}
    d.update(kw)
    return d


def bad(fn, *a, **kw):
    with pytest.raises((ValidationError, ValueError)):
        fn(*a, **kw)


# ============================================================ L1 enum

def test_enum_sizes_exactly_11_and_14_movements():
    assert [m.value for m in ShotSize] == SHOT_SIZES and len(SHOT_SIZES) == 11
    assert [m.value for m in Movement] == MOVEMENTS and len(MOVEMENTS) == 14


@pytest.mark.parametrize("v", SHOT_SIZES)
def test_every_shot_size_accepted_and_roundtrips(v):
    cam = Camera.model_validate({"shot_size": v})
    assert cam.shot_size is ShotSize(v)
    assert cam.model_dump(mode="json") == {"shot_size": v}


@pytest.mark.parametrize("v", MOVEMENTS)
def test_every_movement_accepted(v):
    assert Camera.model_validate({"movement": v}).movement is Movement(v)


@pytest.mark.parametrize("v", ["", "huge", "mediumm", "close up!", 5, True, [], {}, "medium shot extra",
                               "CLOSE_UPP", "dolly"])
def test_invalid_shot_size_rejected(v):
    bad(Camera.model_validate, {"shot_size": v})


@pytest.mark.parametrize("v", ["", "fly", "pann", 5, True, "dolly", "pan_left_right"])
def test_invalid_movement_rejected(v):
    bad(Camera.model_validate, {"movement": v})


@pytest.mark.parametrize("raw,expected", [
    ("Close-Up", "close_up"), ("CLOSE UP", "close_up"), ("CU", "close_up"), ("mcu", "medium_close_up"),
    ("Medium Close-Up", "medium_close_up"), ("ECU", "extreme_close_up"), ("OTS", "over_the_shoulder"),
    ("Over the Shoulder", "over_the_shoulder"), ("medium_shot", "medium"), ("Wide Shot", "wide"),
    ("EWS", "extreme_wide"), ("point of view", "pov"), ("  insert ", "insert"),
])
def test_shot_size_aliases_normalize_to_canonical(raw, expected):
    assert parse_shot_size(raw).value == expected
    assert Camera.model_validate({"shot_size": raw}).shot_size.value == expected


@pytest.mark.parametrize("raw,expected", [
    ("Dolly In", "dolly_in"), ("push-in", "dolly_in"), ("Whip Pan", "whip_pan"), ("follow focus", "rack_focus"),
    ("Rack", "rack_focus"), ("hand held", "handheld"), ("Tracking Shot", "tracking"), ("PAN", "pan"),
])
def test_movement_aliases(raw, expected):
    assert parse_movement(raw).value == expected


def test_enum_members_also_accepted_directly():
    cam = Camera(shot_size=ShotSize.pov, movement=Movement.orbit)
    assert cam.model_dump(mode="json") == {"shot_size": "pov", "movement": "orbit"}


# ============================================================ L1 攝影參數

def test_all_params_valid_roundtrip():
    data = {"focal_mm": 35, "aperture": 1.8, "shutter": 0.0208, "iso": 800, "fov_deg": 54.4,
            "focus_distance": 2.5, "dof": "shallow", "composition": "rule of thirds", "exposure": -0.7,
            "camera_height": 1.6, "camera_angle": "low_angle"}
    cam = Camera.model_validate(data)
    out = cam.model_dump(mode="json")
    assert out["focal_mm"] == 35.0 and out["iso"] == 800 and out["dof"] == "shallow"
    assert out["camera_angle"] == "low_angle" and out["exposure"] == -0.7
    assert Camera.model_validate(out).model_dump(mode="json") == out


@pytest.mark.parametrize("field,value", [
    ("focal_mm", 0), ("focal_mm", -35), ("focal_mm", 2001), ("focal_mm", float("nan")), ("focal_mm", float("inf")),
    ("focal_mm", "35"), ("focal_mm", True),
    ("aperture", 0.4), ("aperture", 129), ("aperture", -1), ("aperture", float("nan")),
    ("shutter", 0), ("shutter", -0.01), ("shutter", "fast"), ("shutter", "1/0"), ("shutter", "2/48"),
    ("shutter", float("inf")),
    ("iso", 0), ("iso", -100), ("iso", 409601), ("iso", 100.5), ("iso", True), ("iso", "800"),
    ("fov_deg", 0), ("fov_deg", 180), ("fov_deg", -5), ("fov_deg", float("nan")),
    ("focus_distance", 0), ("focus_distance", -1), ("focus_distance", float("inf")),
    ("dof", "blurry"), ("dof", 3), ("camera_angle", "sideways"), ("camera_angle", 1),
    ("composition", 5), ("composition", "x" * 201),
    ("exposure", 21), ("exposure", -21), ("exposure", float("nan")),
    ("camera_height", -0.1), ("camera_height", float("inf")), ("camera_height", True),
])
def test_invalid_params_rejected(field, value):
    bad(Camera.model_validate, {field: value})


def test_param_boundaries_accepted():
    for d in ({"focal_mm": 2000}, {"aperture": 0.5}, {"aperture": 128}, {"iso": 1}, {"iso": 409600},
              {"fov_deg": 179.9}, {"exposure": 20}, {"exposure": -20}, {"camera_height": 0}):
        Camera.model_validate(d)


@pytest.mark.parametrize("raw,secs", [("1/48", 1 / 48), ("1/ 250 s", 1 / 250), (0.5, 0.5), (2, 2.0)])
def test_shutter_accepts_fraction_string_or_seconds(raw, secs):
    assert math.isclose(Camera.model_validate({"shutter": raw}).shutter, secs)


def test_none_params_are_allowed_and_omitted():
    cam = Camera.model_validate({"focal_mm": None, "iso": None})
    assert cam.model_dump() == {"focal_mm": None, "iso": None}, "明確設定的 None 保留"
    assert Camera().model_dump() == {}


# ============================================================ L1 axis／previs

def test_axis_valid_and_crossing_exception_requires_reason():
    ax = CameraAxis.model_validate({"line_of_action_deg": 90, "screen_direction": "left_to_right"})
    assert ax.line_of_action_deg == 90.0
    ok = CameraAxis.model_validate({"crossing_exception": True, "crossing_reason": "  disorientation beat "})
    assert ok.crossing_reason == "disorientation beat"
    bad(CameraAxis.model_validate, {"crossing_exception": True})
    bad(CameraAxis.model_validate, {"crossing_exception": True, "crossing_reason": "   "})
    bad(CameraAxis.model_validate, {"crossing_reason": "because"})
    bad(CameraAxis.model_validate, {"crossing_exception": False, "crossing_reason": "because"})
    CameraAxis.model_validate({"crossing_exception": False})


@pytest.mark.parametrize("d", [
    {"line_of_action_deg": 361}, {"line_of_action_deg": -361}, {"line_of_action_deg": float("nan")},
    {"line_of_action_deg": "90"}, {"screen_direction": "up"}, {"screen_direction": 3},
    {"crossing_exception": "yes"}, {"crossing_exception": 1}, {"crossing_reason": 5},
])
def test_axis_invalid(d):
    bad(CameraAxis.model_validate, d)


def test_axis_nested_in_camera_and_screen_direction_normalized():
    cam = Camera.model_validate({"axis": {"screen_direction": "Left-To-Right", "line_of_action_deg": 45}})
    assert cam.axis.screen_direction.value == "left_to_right"
    assert cam.model_dump(mode="json")["axis"] == {"line_of_action_deg": 45.0, "screen_direction": "left_to_right"}


def test_previs_ref_matches_renderer_ranges():
    p = PrevisRef.model_validate({"yaw": 25, "pitch": 20, "distance": 8, "fov": 50})
    assert p.model_dump() == {"yaw": 25.0, "pitch": 20.0, "distance": 8.0, "fov": 50.0}
    for d in ({"distance": 1.99}, {"distance": 1001}, {"fov": 19}, {"fov": 111}, {"pitch": 91}, {"yaw": float("nan")},
              {"fov": "50"}, {"scene_ref": ""}, {"scene_ref": 5}):
        bad(PrevisRef.model_validate, d)
    PrevisRef.model_validate({"distance": 2, "fov": 20, "pitch": -90})


def test_previs_ref_consumable_by_previs_renderer_dict():
    """K04 的機位輸出格式 {yaw,pitch,distance,fov} 可直接成為 previs_ref。"""
    cam = Camera.model_validate({"previs_ref": {"yaw": 10.0, "pitch": 15.0, "distance": 12.0, "fov": 80.0}})
    assert cam.previs_ref.model_dump() == {"yaw": 10.0, "pitch": 15.0, "distance": 12.0, "fov": 80.0}


# ============================================================ Lens

def test_lens_fields_and_validation():
    lens = Lens.model_validate({"focal_length_mm": 50, "max_aperture": 1.4, "lens_notes": "vintage"})
    assert lens.model_dump() == {"focal_length_mm": 50.0, "max_aperture": 1.4, "lens_notes": "vintage"}
    for d in ({"focal_length_mm": 0}, {"focal_length_mm": float("nan")}, {"max_aperture": 0.1},
              {"max_aperture": "f2"}, {"lens_notes": 5}, {"lens_notes": "x" * 1001}):
        bad(Lens.model_validate, d)
    assert Lens().model_dump() == {}


# ============================================================ L3 K01 相容回歸

def test_old_free_form_camera_and_lens_dicts_roundtrip_unchanged():
    """與 K01 既有測試相同的舊形狀：任意鍵原樣保留，且新欄位不會出現在輸出。"""
    legacy_cam = {"lens": "35mm", "extra_key": "keep"}
    cam = Camera.model_validate(legacy_cam)
    assert cam.model_dump() == legacy_cam
    assert cam.extra_key == "keep" and cam.lens == "35mm"
    assert Camera.model_validate({"legacy_label": "close_up"}).model_dump() == {"legacy_label": "close_up"}
    assert Lens.model_validate({"focal": 35}).model_dump() == {"focal": 35}


def test_shot_contract_without_camera_unchanged():
    sc = ShotContract.model_validate(base())
    assert sc.camera is None and sc.lens is None
    dumped = sc.model_dump(mode="json")
    assert dumped["camera"] is None and dumped["lens"] is None
    assert ShotContract.model_validate(dumped).model_dump(mode="json") == dumped


def test_shot_contract_old_camera_dict_roundtrip_json():
    sc = ShotContract.model_validate(base(camera={"legacy_label": "close_up"}, lens={"focal": 35}))
    text = sc.model_dump_json()
    back = ShotContract.model_validate_json(text)
    assert back.model_dump(mode="json")["camera"] == {"legacy_label": "close_up"}
    assert back.model_dump(mode="json")["lens"] == {"focal": 35}


def test_shot_contract_new_camera_roundtrip_json():
    sc = ShotContract.model_validate(base(
        camera={"shot_size": "CU", "movement": "Dolly In", "focal_mm": 85, "axis": {"line_of_action_deg": 10}},
        lens={"focal_length_mm": 85, "max_aperture": 1.4}))
    d = sc.model_dump(mode="json")
    assert d["camera"] == {"shot_size": "close_up", "movement": "dolly_in", "focal_mm": 85.0,
                           "axis": {"line_of_action_deg": 10.0}}
    assert ShotContract.model_validate(json.loads(json.dumps(d))).model_dump(mode="json") == d


def test_shot_contract_rejects_invalid_nested_camera():
    bad(ShotContract.model_validate, base(camera={"shot_size": "gigantic"}))
    bad(ShotContract.model_validate, base(camera={"focal_mm": -1}))
    bad(ShotContract.model_validate, base(lens={"max_aperture": 0}))


def test_shot_contract_accepts_legacy_camera_string():
    sc = ShotContract.model_validate(base(camera="medium_shot"))
    assert sc.camera.legacy_label == "medium_shot"
    assert sc.camera.shot_size is ShotSize.medium
    sc2 = ShotContract.model_validate(base(camera="slow pan"))
    assert sc2.camera.movement is Movement.pan and sc2.camera.legacy_label == "slow pan"
    sc3 = ShotContract.model_validate(base(camera="cinematic vibes"))
    assert sc3.camera.model_dump() == {"legacy_label": "cinematic vibes"}
    sc4 = ShotContract.model_validate(base(camera=""))
    assert sc4.camera is None


def test_locked_fields_validation_regression():
    ShotContract.model_validate(base(locked_fields=["camera", "lens", "camera_path"]))
    bad(ShotContract.model_validate, base(locked_fields=["camera.shot_size"]))
    bad(ShotContract.model_validate, base(locked_fields=["nope"]))


def test_frame_duration_validator_regression():
    bad(ShotContract.model_validate, base(start_frame=0, end_frame=48, fps=24, duration=5.0))
    sc = ShotContract.model_validate(base(start_frame=0, end_frame=48, fps=24))
    assert sc.duration == 2.0


def test_top_level_unknown_keys_still_ignored():
    assert "unknown_key" not in ShotContract.model_validate(base(unknown_key="x")).model_dump()


# ============================================================ 舊字串正規化輔助

@pytest.mark.parametrize("raw,expect", [
    ("medium_shot", {"legacy_label": "medium_shot", "shot_size": "medium"}),
    ("close_up", {"legacy_label": "close_up", "shot_size": "close_up"}),
    ("Extreme Close-Up", {"legacy_label": "Extreme Close-Up", "shot_size": "extreme_close_up"}),
    ("medium close up", {"legacy_label": "medium close up", "shot_size": "medium_close_up"}),
    ("slow pan", {"legacy_label": "slow pan", "movement": "pan"}),
    ("close_up dolly in", {"legacy_label": "close_up dolly in", "shot_size": "close_up", "movement": "dolly_in"}),
    ("whip pan", {"legacy_label": "whip pan", "movement": "whip_pan"}),
    ("mystery", {"legacy_label": "mystery"}),
    ("dolly", {"legacy_label": "dolly"}),
])
def test_legacy_string_normalization(raw, expect):
    assert normalize_legacy_camera(raw) == expect
    assert camera_from_legacy(raw).model_dump(mode="json") == expect


def test_legacy_normalization_edge_cases_never_raise():
    assert normalize_legacy_camera(None) is None
    assert normalize_legacy_camera("") is None
    assert normalize_legacy_camera("   ") is None
    assert normalize_legacy_camera(42) == {"legacy_label": "42"}
    d = {"legacy_label": "x", "foo": 1}
    out = normalize_legacy_camera(d)
    assert out == d and out is not d, "dict 原樣（淺拷貝）返回，不重新驗證、不補欄位"
    assert normalize_legacy_camera(Camera.model_validate({"shot_size": "wide"})) == {"shot_size": "wide"}
    assert camera_from_legacy(None) is None
    assert normalize_legacy_camera("x" * 10000)["legacy_label"] == "x" * 10000


# ============================================================ schema 與範圍護欄

def test_exported_schema_lists_exact_enums_and_keeps_top_level_properties():
    schema = c.export_json_schema()
    assert schema["$defs"]["ShotSize"]["enum"] == SHOT_SIZES
    assert schema["$defs"]["Movement"]["enum"] == MOVEMENTS
    cam_props = set(schema["$defs"]["Camera"]["properties"])
    assert {"shot_size", "movement", "focal_mm", "aperture", "shutter", "iso", "fov_deg", "focus_distance", "dof",
            "composition", "exposure", "camera_height", "camera_angle", "axis", "previs_ref"} <= cam_props
    assert schema["$defs"]["Camera"]["additionalProperties"] is True, "extra=allow 必須保留"
    assert schema["$defs"]["Lens"]["additionalProperties"] is True
    assert "camera" in schema["properties"] and "locked_fields" in schema["properties"]
    assert set(schema["required"]) == {"shot_id", "project_id", "director_mode", "revision"}


def test_scope_guard_no_checker_or_foreign_imports():
    import inspect
    src = inspect.getsource(c)
    for forbidden in ("check_axis", "cinematography_rules", "director_ai", "scene3d_stage", "production_",
                      "import torch", "subprocess"):
        assert forbidden not in src, forbidden
