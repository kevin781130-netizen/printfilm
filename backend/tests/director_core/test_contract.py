"""KNIFE 01-A Shot Contract tests (RED: full contract suite)."""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.director_core.contract import DirectorMode, ShotContract

MODES = [member.value for member in DirectorMode]

SCHEMA_PATH = (
    Path(__file__).resolve().parents[3]
    / "docs"
    / "knife01_core"
    / "SHOT_CONTRACT_SCHEMA.json"
)

ALL_FIELDS = {
    "contract_version",
    "project_id",
    "episode_id",
    "scene_id",
    "shot_id",
    "revision",
    "director_mode",
    "start_frame",
    "end_frame",
    "duration",
    "fps",
    "character_refs",
    "scene_ref",
    "prop_refs",
    "costume_refs",
    "performance",
    "emotion",
    "blocking",
    "camera",
    "lens",
    "camera_path",
    "lighting",
    "visual_style",
    "start_frame_ref",
    "end_frame_ref",
    "pose_refs",
    "depth_refs",
    "audio_refs",
    "dialogue",
    "continuity_constraints",
    "locked_fields",
    "generation_profile",
    "qa_requirements",
    "approval_state",
    "extensions",
    "title",
    "description",
    "order",
}

FULL_DATA = {
    "shot_id": "shot_001",
    "project_id": 1,
    "director_mode": "motion_comic",
    "revision": 3,
    "contract_version": "1.0",
    "episode_id": 7,
    "scene_id": "scene_1",
    "start_frame": 0,
    "end_frame": 10,
    "fps": 5,
    "character_refs": ["char_1"],
    "scene_ref": "scene_1",
    "prop_refs": ["prop_1"],
    "costume_refs": ["char_1"],
    "performance": {"speed": "fast", "custom_key": 1},
    "emotion": "happy",
    "blocking": "static",
    "camera": {"lens": "35mm", "extra_key": "keep"},
    "lens": {"focal": 50},
    "camera_path": "shots/shot_001.png",
    "lighting": {"key": "warm"},
    "visual_style": "anime",
    "start_frame_ref": "img_a",
    "end_frame_ref": "img_b",
    "pose_refs": ["pose_1"],
    "depth_refs": ["depth_1"],
    "audio_refs": ["audio_1"],
    "dialogue": "hello",
    "continuity_constraints": "none",
    "locked_fields": ["shot_id"],
    "generation_profile": {"model": "gpt"},
    "qa_requirements": {"must": "pass"},
    "approval_state": "approved",
    "extensions": {
        "source": "production_shot",
        "source_keys": ["title"],
        "production": {"title": "開場", "duration": 6},
        "director_mode_defaulted": False,
        "lossy": [],
    },
    "title": "開場",
    "description": "雨夜街口",
    "order": 2,
}


def base_data(**overrides):
    data = {
        "shot_id": "shot_001",
        "project_id": 1,
        "director_mode": "motion_comic",
        "revision": 1,
    }
    data.update(overrides)
    return data


def test_contract_has_all_fields():
    assert set(ShotContract.model_fields) == ALL_FIELDS


def test_six_director_modes():
    for mode in MODES:
        contract = ShotContract.model_validate(base_data(director_mode=mode))
        assert contract.director_mode.value == mode


def test_minimal_contract_defaults():
    contract = ShotContract.model_validate(base_data())
    assert contract.contract_version == "1.0"
    assert contract.episode_id is None
    assert contract.scene_id is None
    assert contract.start_frame is None
    assert contract.end_frame is None
    assert contract.duration is None
    assert contract.fps is None
    assert contract.character_refs == []
    assert contract.scene_ref is None
    assert contract.prop_refs == []
    assert contract.costume_refs == []
    assert contract.performance is None
    assert contract.emotion is None
    assert contract.blocking is None
    assert contract.camera is None
    assert contract.lens is None
    assert contract.camera_path is None
    assert contract.lighting is None
    assert contract.visual_style is None
    assert contract.start_frame_ref is None
    assert contract.end_frame_ref is None
    assert contract.pose_refs == []
    assert contract.depth_refs == []
    assert contract.audio_refs == []
    assert contract.dialogue is None
    assert contract.continuity_constraints is None
    assert contract.locked_fields == []
    assert contract.generation_profile is None
    assert contract.qa_requirements is None
    assert contract.approval_state is None
    assert contract.extensions == {}
    assert contract.title is None
    assert contract.description is None
    assert contract.order is None


def test_missing_required_rejected():
    with pytest.raises(ValidationError):
        ShotContract()
    for field in ("shot_id", "project_id", "director_mode", "revision"):
        data = base_data()
        data.pop(field)
        with pytest.raises(ValidationError):
            ShotContract.model_validate(data)


@pytest.mark.parametrize(
    "field,value",
    [
        ("shot_id", 123),
        ("project_id", "abc"),
        ("director_mode", "bogus"),
        ("revision", "one"),
        ("start_frame", "zero"),
        ("fps", "fast"),
    ],
)
def test_type_errors_rejected(field, value):
    data = base_data()
    data[field] = value
    with pytest.raises(ValidationError):
        ShotContract.model_validate(data)


def test_frame_duration_derived():
    data = base_data(start_frame=0, end_frame=10, fps=5)
    contract = ShotContract.model_validate(data)
    assert contract.duration == 2.0


def test_frame_duration_consistent_accepted():
    data = base_data(start_frame=0, end_frame=10, fps=5, duration=2.0)
    contract = ShotContract.model_validate(data)
    assert contract.duration == 2.0


def test_frame_mismatch_rejected():
    data = base_data(start_frame=0, end_frame=10, fps=5, duration=3.0)
    with pytest.raises(ValidationError):
        ShotContract.model_validate(data)


def test_locked_fields_invalid_key_rejected():
    with pytest.raises(ValidationError):
        ShotContract.model_validate(base_data(locked_fields=["bogus"]))


def test_locked_fields_valid_keys_accepted():
    contract = ShotContract.model_validate(
        base_data(locked_fields=["shot_id", "revision"])
    )
    assert contract.locked_fields == ["shot_id", "revision"]


def test_nested_unknown_keys_preserved():
    data = base_data(
        camera={"custom_key": "keep", "lens": "35mm"},
        lens={"focal": 50},
        lighting={"key": "warm"},
        performance={"speed": "fast"},
    )
    contract = ShotContract.model_validate(data)
    assert contract.camera is not None
    assert contract.camera.custom_key == "keep"
    assert contract.camera.lens == "35mm"
    assert contract.lens is not None
    assert contract.lens.focal == 50
    assert contract.lighting is not None
    assert contract.lighting.key == "warm"
    assert contract.performance is not None
    assert contract.performance.speed == "fast"


def test_roundtrip_preserves_fields():
    contract = ShotContract.model_validate(FULL_DATA)
    dumped = contract.model_dump()
    restored = ShotContract.model_validate(dumped)
    assert restored == contract
    assert restored.duration == 2.0
    assert restored.episode_id == 7
    assert restored.scene_id == "scene_1"
    assert restored.start_frame == 0
    assert restored.end_frame == 10
    assert restored.fps == 5
    assert restored.character_refs == ["char_1"]
    assert restored.scene_ref == "scene_1"
    assert restored.prop_refs == ["prop_1"]
    assert restored.costume_refs == ["char_1"]
    assert restored.pose_refs == ["pose_1"]
    assert restored.depth_refs == ["depth_1"]
    assert restored.audio_refs == ["audio_1"]
    assert restored.locked_fields == ["shot_id"]
    assert restored.generation_profile == {"model": "gpt"}
    assert restored.qa_requirements == {"must": "pass"}
    assert restored.approval_state == "approved"
    assert restored.emotion == "happy"
    assert restored.blocking == "static"
    assert restored.camera_path == "shots/shot_001.png"
    assert restored.visual_style == "anime"
    assert restored.start_frame_ref == "img_a"
    assert restored.end_frame_ref == "img_b"
    assert restored.dialogue == "hello"
    assert restored.continuity_constraints == "none"
    assert restored.extensions == FULL_DATA["extensions"]
    assert restored.title == "開場"
    assert restored.description == "雨夜街口"
    assert restored.order == 2
    assert restored.camera is not None
    assert restored.camera.model_dump() == {"lens": "35mm", "extra_key": "keep"}
    assert restored.lens is not None
    assert restored.lens.model_dump() == {"focal": 50}
    assert restored.lighting is not None
    assert restored.lighting.model_dump() == {"key": "warm"}
    assert restored.performance is not None
    assert restored.performance.model_dump() == {"speed": "fast", "custom_key": 1}


# ------------------------------------------------------------------ extensions / optional fields (W680)
ADAPTER_OUTPUT = {
    # 代表性 B 舊資料 adapter（ad.production_to_contract）輸出
    "contract_version": "1.0",
    "shot_id": "shot-2",
    "project_id": 7,
    "revision": 1,
    "duration": 3.5,
    "approval_state": "approved",
    "generation_profile": {"execution_mode": "image"},
    "camera": {"legacy_label": "close_up"},
    "director_mode": "motion_comic",
    "extensions": {
        "source": "production_shot",
        "source_keys": ["title", "duration"],
        "production": {"title": "開場", "duration": 6},
        "director_mode_defaulted": True,
        "lossy": [],
    },
}


def test_extensions_content_roundtrip():
    data = base_data(
        extensions={"lossy": [], "production": {"title": "t"}, "director_mode_defaulted": True},
        title="t",
        description="d",
        order=3,
    )
    contract = ShotContract.model_validate(data)
    assert contract.extensions == {"lossy": [], "production": {"title": "t"}, "director_mode_defaulted": True}
    dumped = contract.model_dump()
    restored = ShotContract.model_validate(dumped)
    assert restored.extensions == contract.extensions


def test_adapter_output_validated_by_shotcontract():
    contract = ShotContract.model_validate(ADAPTER_OUTPUT)
    assert contract.extensions == ADAPTER_OUTPUT["extensions"]
    assert contract.duration == 3.5
    assert contract.camera is not None
    assert contract.camera.legacy_label == "close_up"
    assert contract.approval_state == "approved"
    dumped = contract.model_dump()
    restored = ShotContract.model_validate(dumped)
    assert restored.extensions == contract.extensions
    assert restored.duration == 3.5
    assert restored.camera is not None
    assert restored.camera.legacy_label == "close_up"


def test_unknown_top_level_keys_still_ignored():
    contract = ShotContract.model_validate(base_data(unknown_key="x"))
    assert "unknown_key" not in contract.model_dump()


def test_schema_file_matches_export():
    from app.director_core.contract import export_json_schema

    assert SCHEMA_PATH.is_file(), f"schema file missing: {SCHEMA_PATH}"
    data = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    assert data == export_json_schema()
