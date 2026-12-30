"""W4252：3 顆新 H3 主模型接線（template／專案選單／邏輯模型）——無 GPU、無 DB。"""
from __future__ import annotations

import copy

import pytest

from app.services.comfyui.workflow_registry import compatibility, get_workflow_registry
from app.services.h3_base_models import (BASE_MODELS, LOCAL_VIDEO_CHANNEL, merge_logical_models,
                                         missing_model_files)
from app.services.model_options import ModelCatalog
from tests.test_comfyui_ref2va_template import _info


def _info_with(unets: list[str]) -> dict:
    info = _info()
    info["UNETLoader"]["input"]["required"]["unet_name"] = [unets, {}]
    return info


@pytest.mark.parametrize("m", BASE_MODELS, ids=lambda m: m.model_id)
def test_template_resolves_to_own_unet_file(m):
    t = get_workflow_registry().select(m.model_id, output_type="video", has_reference=True)
    assert t.model_name({"node": "1", "input": "unet_name"}) == m.filename
    assert compatibility(t, _info_with([m.filename]))["status"] == "COMPATIBLE"


@pytest.mark.parametrize("m", BASE_MODELS, ids=lambda m: m.model_id)
def test_missing_file_reports_missing_model(m):
    t = get_workflow_registry().select(m.model_id, output_type="video", has_reference=True)
    res = compatibility(t, _info_with(["other.safetensors"]))
    assert any(p["code"] == "MISSING_MODEL" for p in res["problems"])


def test_models_are_interchangeable_not_bound_to_one():
    reg = get_workflow_registry()
    ids = {reg.select(m.model_id, output_type="video", has_reference=True).workflow_id for m in BASE_MODELS}
    assert len(ids) == len(BASE_MODELS)
    assert reg.select("minimax-h3-ref2va", output_type="video", has_reference=True).model_name(
        {"node": "1", "input": "unet_name"}) == "minimax_h3_hybrid_fl2va_ref2va_b25-49-int8.safetensors"


def test_turbo_defaults_to_8_steps():
    t = get_workflow_registry().select("h3-handtie-v2-turbo", output_type="video", has_reference=True)
    assert t.data["parameters"]["steps"]["default"] == 8


def test_project_model_options_list_and_validate():
    cat = ModelCatalog()
    ids = {o["id"] for o in cat.list_options("video")}
    for m in BASE_MODELS:
        assert m.model_id in ids and cat.validate_choice("video", m.model_id) == m.model_id
    assert {"minimax-h3-ref2va", "minimax-h3-fl2va"} <= ids


def test_merge_logical_models_idempotent_and_keeps_existing():
    from app.schemas_routing import LogicalModel
    existing = [LogicalModel(id="keep-me", name="x", capability="text")]
    once = merge_logical_models(existing)
    twice = merge_logical_models(once)
    assert [m.id for m in twice] == [m.id for m in once]
    assert existing[0].id == "keep-me" and once[0].id == "keep-me" and len(existing) == 1
    for m in BASE_MODELS:
        lm = next(x for x in once if x.id == m.model_id)
        assert lm.capability == "video" and lm.enabled
        assert [(b.channel_id, b.upstream_model) for b in lm.bindings] == [(LOCAL_VIDEO_CHANNEL, m.model_id)]


def test_merge_does_not_overwrite_operator_changes():
    from app.schemas_routing import LogicalModel
    mine = LogicalModel(id=BASE_MODELS[0].model_id, name="自訂", capability="video", enabled=False)
    out = merge_logical_models([mine])
    got = [x for x in out if x.id == mine.id]
    assert len(got) == 1 and got[0].name == "自訂" and got[0].enabled is False


def test_missing_model_files(tmp_path):
    assert {m.filename for m in BASE_MODELS} == set(missing_model_files(tmp_path))
    (tmp_path / BASE_MODELS[0].filename).write_bytes(b"x")
    assert BASE_MODELS[0].filename not in missing_model_files(tmp_path)
