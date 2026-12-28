"""W3634: unet_name resolved from /object_info by basename; optional cleanup nodes dropped and rewired; others fail-closed."""
from __future__ import annotations

import json

import pytest

from tests.test_e2e_one_shot import CLASSES, WF, FakeComfy, _adapter, _clean_real_routes, _m, object_info, wf_path  # noqa: F401

FULL = {**WF,
        "136": {"class_type": "RAMCleanup", "inputs": {"anything": ["137", 0], "retry_times": 3}},
        "137": {"class_type": "VRAMCleanup", "inputs": {"anything": ["130", 0], "offload_model": True}},
        "200": {"class_type": "SaveVideo", "inputs": {"filename_prefix": "x", "video": ["136", 0]}}}


@pytest.fixture
def full_wf(tmp_path):
    p = tmp_path / "full.json"
    p.write_text(json.dumps(FULL), encoding="utf-8")
    return p


async def _run(tmp_path, adapter):
    return await _m("e2e_one_shot").run_one_shot("idea", out_dir=tmp_path / "e2e", authorize_gpu=True, adapter=adapter,
                                                wait_timeout=5)


async def test_unet_name_is_resolved_by_basename_from_object_info(tmp_path, wf_path):
    fake = FakeComfy()
    out = await _run(tmp_path, _adapter(fake, wf_path))
    assert out["status"] == "OK"
    assert fake.posts[0][1]["prompt"]["127"]["inputs"]["unet_name"] == "minimax_h3_fl2va_pruned_int8_convrot.safetensors"


async def test_unet_subfolder_choice_is_matched_too(tmp_path, wf_path):
    fake = FakeComfy(info=object_info(unets=["video/minimax_h3_fl2va_pruned_int8_convrot.safetensors"]))
    await _run(tmp_path, _adapter(fake, wf_path))
    assert fake.posts[0][1]["prompt"]["127"]["inputs"]["unet_name"] == "video/minimax_h3_fl2va_pruned_int8_convrot.safetensors"


def test_new_style_combo_options_are_read():
    info = object_info()
    info["UNETLoader"]["input"]["required"]["unet_name"] = ["COMBO", {"options": UNETS_NEW}]
    assert _m("comfyui_h3_video").unet_choices(info) == UNETS_NEW


UNETS_NEW = ["minimax_h3_fl2va_pruned_int8_convrot.safetensors"]


@pytest.mark.parametrize("unets", [[], ["other.gguf"], ["minimax_h3_fl2va_pruned_int8_convrot.safetensors.bak"]])
async def test_missing_unet_fails_closed_and_names_the_file(tmp_path, wf_path, unets):
    fake = FakeComfy(info=object_info(unets=unets))
    out = await _run(tmp_path, _adapter(fake, wf_path))
    assert (out["status"], out["cause"], out["retry_safe"]) == ("REFUSED", "SUBMIT_FAILED", True) and fake.posts == []
    assert "minimax_h3_fl2va_pruned_int8_convrot.safetensors" in out["cause_summary"] and "UNETLoader" in out["cause_summary"]


async def test_cleanup_nodes_absent_are_removed_and_downstream_rewired(tmp_path, full_wf):
    fake = FakeComfy()
    out = await _run(tmp_path, _adapter(fake, full_wf))
    wf = fake.posts[0][1]["prompt"]
    assert out["status"] == "OK" and "136" not in wf and "137" not in wf
    assert wf["200"]["inputs"]["video"] == ["130", 0]
    assert not any(isinstance(v, list) and v and v[0] in ("136", "137") for n in wf.values() for v in n["inputs"].values())


async def test_cleanup_nodes_present_are_kept(tmp_path, full_wf):
    fake = FakeComfy(info=object_info(extra=("RAMCleanup", "VRAMCleanup")))
    await _run(tmp_path, _adapter(fake, full_wf))
    wf = fake.posts[0][1]["prompt"]
    assert wf["136"]["class_type"] == "RAMCleanup" and wf["200"]["inputs"]["video"] == ["136", 0]


async def test_other_missing_node_is_refused_and_named(tmp_path, full_wf):
    fake = FakeComfy(info=object_info(classes=tuple(c for c in CLASSES if c != "CreateVideo")))
    out = await _run(tmp_path, _adapter(fake, full_wf))
    assert (out["cause"], out["retry_safe"]) == ("SUBMIT_FAILED", True) and fake.posts == []
    assert "CreateVideo" in out["cause_summary"]
