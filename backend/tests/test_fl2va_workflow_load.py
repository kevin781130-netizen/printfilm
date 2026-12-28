"""H3 S3b-2: FL2VA workflow loading (graph->Template converter) + manifest-driven route table.

Covers: converter on the real gap workflow (E:, skip-guarded) and synthetic graphs, fail-closed on
underivable fields, registry load_dir graph hook, selectable templates, hybrid same-file regression,
manifest-driven default route table (null costs -> registration order), empty-registry fail-closed
(no silent mock fallback), and lora_refs != [] rejection. Zero GPU, no E: writes.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.services import fl2va_auto_route as route_mod
from app.services.comfyui.workflow_graph_convert import WorkflowGraphError, graph_to_template
from app.services.comfyui.workflow_registry import WorkflowRegistry
from app.services.fl2va_manifest import Fl2vaManifestRegistry
from app.printfilm_studio import h3_model_inventory as inv
from tests.test_h3_s3_5_auto_route import CLEARED, DECIDED, SWAP, jref, mref

GAP_WORKFLOW = Path(r"E:\ShuZhidaoyan\app\comfyui\ComfyUI\custom_nodes\ComfyUI-H3-Motion-Context"
                    r"\example_workflows\MiniMax H3 - fl2va - ref2va.json")
ENV = "FILMPRINT_H3_RATING_DECISIONS"

SYNTHETIC_VIDEO_GRAPH = {
    "id": "synth-1", "revision": 3,
    "nodes": [
        {"id": 1, "type": "LoadImage", "widgets_values": ["ref.png"]},
        {"id": 2, "type": "SaveVideo", "widgets_values": []},
    ],
    "links": [[1, 1, 2, 0, 0, "IMAGE"]],
    "definitions": {}, "groups": [],
}
SYNTHETIC_TEXT_ONLY_GRAPH = {
    "id": "synth-2", "revision": None,
    "nodes": [
        {"id": 1, "type": "CLIPTextEncode", "widgets_values": ["a cat"]},
        {"id": 2, "type": "SaveImage", "widgets_values": []},
    ],
    "links": [[1, 1, 2, 0, 0, "IMAGE"]],
}


@pytest.fixture
def decisions(tmp_path, monkeypatch):
    rows = [{"id": i, "sha256": next(e["sha256"] for e in inv.load_h3_inventory()["entries"] if e["id"] == i),
             "content_rating": r, "decided_at": "2026-12-28T00:41:47Z", "confirmer": "user",
             "rating_source": "operator_review", "rating_decision_id": f"card-direct:{i}"} for i, r in DECIDED.items()]
    p = tmp_path / "decisions.jsonl"
    p.write_bytes(("\r\n".join(json.dumps(r) for r in rows) + "\r\n").encode())
    monkeypatch.setenv(ENV, str(p))
    return p


# ------------------------------------------------------------------ converter: real gap workflow
@pytest.mark.skipif(not GAP_WORKFLOW.is_file(), reason="gap workflow not present on this machine")
def test_real_gap_graph_converts_with_43_nodes_and_64_links():
    graph = json.loads(GAP_WORKFLOW.read_text(encoding="utf-8"))
    data = graph_to_template(graph, filename=GAP_WORKFLOW.name, declared={})
    assert data["workflow_id"] == "minimax_h3_fl2va_ref2va"          # slug of the filename
    assert data["version"] == "0"                                     # graph revision (0 present -> "0")
    assert data["runtime"] == "comfyui"                               # the graph schema itself is ComfyUI
    assert data["task_category"] == "image_to_video"                  # derived: LoadImage/MiniMaxH3*ToVideo + SaveVideo
    assert data["output_type"] == "video"                             # derived: SaveVideo/CreateVideo nodes
    prompt = data["prompt"]
    assert len(prompt) == 43                                          # all 43 nodes preserved
    assert len(graph["nodes"]) == 43
    assert all(isinstance(v, dict) and v.get("class_type") for v in prompt.values())
    assert {v["class_type"] for v in prompt.values()} == {n["type"] for n in graph["nodes"]}
    # every original node field survives verbatim next to the added class_type
    by_id = {str(n["id"]): n for n in graph["nodes"]}
    for pid, entry in prompt.items():
        for key, value in by_id[pid].items():
            assert entry[key] == value
    assert data["links"] == graph["links"] and len(data["links"]) == 64
    assert data["definitions"] == graph["definitions"]
    # a real Template passes the registry check
    from app.services.comfyui.workflow_registry import _check_template
    reg = WorkflowRegistry()
    reg.register(_check_template(data, "test"))
    assert reg.get("minimax_h3_fl2va_ref2va").workflow_id == "minimax_h3_fl2va_ref2va"


@pytest.mark.skipif(not GAP_WORKFLOW.is_file(), reason="gap workflow not present on this machine")
def test_real_gap_graph_template_registers_and_is_selectable():
    from app.services.comfyui.workflow_registry import _check_template
    graph = json.loads(GAP_WORKFLOW.read_text(encoding="utf-8"))
    data = graph_to_template(graph, filename=GAP_WORKFLOW.name,
                             declared={"served_model_ids": ["minimax-h3-ref2va"]})   # manifest-declared value
    reg = WorkflowRegistry()
    reg.register(_check_template(data, "test"))
    tpl = reg.get("minimax_h3_fl2va_ref2va")
    assert tpl.version == "0" and tpl.task_category == "image_to_video" and tpl.output_type == "video"
    picked = reg.select("minimax-h3-ref2va", output_type="video", has_reference=True)
    assert picked.workflow_id == "minimax_h3_fl2va_ref2va"


# ------------------------------------------------------------------ converter: fail-closed
def test_converter_fail_closed_when_graph_shape_missing():
    with pytest.raises(WorkflowGraphError) as e:
        graph_to_template({"id": "x"}, filename="x.json")
    assert "nodes/links" in e.value.missing


def test_converter_fail_closed_when_category_underivable():
    # text-only input + image output: no rule maps this to a supported task_category
    with pytest.raises(WorkflowGraphError) as e:
        graph_to_template(SYNTHETIC_TEXT_ONLY_GRAPH, filename="text.json")
    assert "task_category" in e.value.missing


def test_converter_synthetic_graph_derives_category_and_version():
    data = graph_to_template(SYNTHETIC_VIDEO_GRAPH, filename="MiniMax H3 - fl2va - ref2va.json")
    assert data["task_category"] == "image_to_video" and data["output_type"] == "video"
    assert data["version"] == "3"                      # revision present
    assert len(data["prompt"]) == 2 and data["links"] == SYNTHETIC_VIDEO_GRAPH["links"]


def test_converter_version_defaults_to_one_when_revision_absent():
    graph = {k: v for k, v in SYNTHETIC_VIDEO_GRAPH.items() if k != "revision"}
    assert graph_to_template(graph, filename="x.json")["version"] == "1"


def test_converter_never_invents_served_model_ids():
    data = graph_to_template(SYNTHETIC_VIDEO_GRAPH, filename="x.json")
    assert data["served_model_ids"] == []              # nothing declared -> empty, never fabricated


# ------------------------------------------------------------------ registry load_dir graph hook
def test_load_dir_registers_comfyui_graph_file(tmp_path):
    (tmp_path / "MiniMax H3 - fl2va - ref2va.json").write_text(
        json.dumps(SYNTHETIC_VIDEO_GRAPH), encoding="utf-8")
    reg = WorkflowRegistry()
    reg.load_dir(tmp_path, source="test")
    assert reg.issues == []
    tpl = reg.get("minimax_h3_fl2va_ref2va")
    assert tpl.task_category == "image_to_video" and len(tpl.required_nodes()) == 2


def test_load_dir_fail_closed_on_underivable_graph(tmp_path):
    (tmp_path / "text_only.json").write_text(json.dumps(SYNTHETIC_TEXT_ONLY_GRAPH), encoding="utf-8")
    reg = WorkflowRegistry()
    reg.load_dir(tmp_path, source="test")
    assert reg.templates() == [] and reg.issues and "task_category" in reg.issues[0]["error"]


# ------------------------------------------------------------------ manifest-driven route table
def _engine_reg(decisions, *mids):
    r = Fl2vaManifestRegistry()
    for mid in mids:
        r.register({"manifest_id": mid, "lora_refs": [mref(CLEARED)]})
    return r


def test_manifest_driven_default_selects_fl2va_first_on_null_costs(decisions):
    reg = _engine_reg(decisions, "minimax-h3-fl2va", "minimax-h3-ref2va-comfyui")
    out = route_mod.select_route({"lora_refs": [jref(CLEARED)]}, registry=reg)   # no table -> manifest-driven
    assert out["selected"] == "minimax-h3-fl2va" and out["engine"] == "minimax-h3-fl2va"
    assert out["est_cost"] is None and out["data_source"] == "MANIFEST"
    assert "cost" in out["cost_note"].lower()          # no cost data noted


def test_manifest_driven_null_costs_follow_registration_order(decisions):
    reg = _engine_reg(decisions, "minimax-h3-ref2va-comfyui", "minimax-h3-fl2va")
    out = route_mod.select_route({"lora_refs": [jref(CLEARED)]}, registry=reg)
    assert out["selected"] == "minimax-h3-ref2va-comfyui"     # registered first wins when costs are null


def test_manifest_driven_default_empty_registry_fails_closed(decisions):
    reg = Fl2vaManifestRegistry()
    with pytest.raises(route_mod.Fl2vaRouteError) as e:
        route_mod.select_route({"lora_refs": [jref(CLEARED)]}, registry=reg)
    assert e.value.code == "ROUTE_TABLE_EMPTY"                 # no silent fallback to the mock table


def test_mock_table_ids_are_not_route_candidates(decisions):
    # the mock fixture ids are not engine manifests: registering them yields no candidates
    reg = Fl2vaManifestRegistry()
    reg.register({"manifest_id": "mock-fl2va-sdcpp", "lora_refs": [mref(CLEARED)]})
    with pytest.raises(route_mod.Fl2vaRouteError) as e:
        route_mod.select_route({"lora_refs": [jref(CLEARED)]}, registry=reg)
    assert e.value.code == "ROUTE_TABLE_EMPTY"


def test_explicit_table_fixture_still_honored(decisions):
    reg = _engine_reg(decisions, "m-a")
    rows = [{"route_id": "r-a", "engine": "minimax-h3-fl2va", "manifest_id": "m-a",
             "est_cost": 2.0, "est_available": True, "basis": "ESTIMATED", "source": "MOCK"}]
    out = route_mod.select_route({"lora_refs": [jref(CLEARED)]}, registry=reg, table=rows)
    assert out["selected"] == "r-a" and out["est_cost"] == 2.0


def test_nonempty_lora_refs_still_rejected_at_route_level(decisions):
    # A request carrying lora_refs the manifest never declared stays fail-closed (the manifest
    # declares only CLEARED; SWAP is undeclared). Restricted-without-ack stays covered by the
    # existing auto-route suite (LORA_RESTRICTED).
    reg = _engine_reg(decisions, "minimax-h3-fl2va")
    with pytest.raises(route_mod.Fl2vaRouteError) as e:
        route_mod.select_route({"lora_refs": [jref(SWAP)]}, registry=reg)
    assert e.value.code == "NO_ELIGIBLE_ROUTE"
    assert any(code == "LORA_REF_NOT_IN_MANIFEST" for _, code in e.value.rejected)


# ------------------------------------------------------------------ hybrid same-file regression
def test_hybrid_fl2va_and_ref2va_use_the_same_file():
    from app.services.engines import adapters
    from app.services import h3_ref2va_executor as executor
    hybrid = "minimax/minimax_h3_hybrid_fl2va_ref2va_b25-49-int8.safetensors"
    assert adapters.H3_WEIGHTS["fl2va_model"] == adapters.H3_WEIGHTS["ref2va_model"] == hybrid
    # the ref2va executor's default unet_name points at the same hybrid file
    import inspect
    assert "minimax_h3_hybrid_fl2va_ref2va_b25-49-int8.safetensors" in inspect.getsource(executor)