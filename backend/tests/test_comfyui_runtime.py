"""ComfyUI Runtime Driver、Controller 受信任身分／External 模式、Workflow Template 與 LoRA 注入、ProviderAdapter。

全部在 tmp_path 與 httpx.MockTransport 內執行：不啟動 ComfyUI、不連資料庫、不讀真實模型。
"""
from __future__ import annotations

import copy
import hashlib
import json
import struct
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient

from app.services.comfyui.dispatch import lora_dispatch_blocker
from app.services.comfyui.graph import (
    LoraSelection,
    WorkflowError,
    apply_template,
    inject_loras,
    parse_lora_selections,
    validate_prompt_against_object_info,
)
from app.services.comfyui.options import current_generation_options, generation_options
from app.services.comfyui.workflow_registry import (
    WorkflowRegistry,
    WorkflowRegistryError,
    _check_template,
    compatibility,
    get_workflow_registry,
)
from app.services.engine_controller import (
    EngineProcessSpec,
    LocalEngineController,
    create_engine_controller_app,
    validate_trusted_runtimes,
)
from app.services.engines.profile import EngineProfile
from app.services.engines.registry import get_engine_registry
from tests.comfyui_fixtures import _object_info

TOKEN = "comfyui-test-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
T2I = "minimax-h3-image.t2i"
PDMD = "minimax_h3_pdmd_2nfe_comfyui.safetensors"
SWAP = "h3_character_swap_v1.5.safetensors"



@pytest.fixture(autouse=True)
def _loaded_files_match_inventory(monkeypatch):
    """P3-1b: these tests exercise the other gates; simulate files whose on-disk sha256 equals the S1 inventory."""
    from app.printfilm_studio import h3_model_inventory as inventory
    from app.services.comfyui import dispatch as _dispatch

    by_id = {e["id"]: e["sha256"] for e in inventory.load_h3_inventory()["entries"]}
    monkeypatch.setattr(_dispatch, "resolve_loaded_lora_sha256", lambda ids: {i: by_id.get(i) for i in ids})


def _safetensors(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    header = json.dumps({"__metadata__": {}}).encode("utf-8")
    path.write_bytes(struct.pack("<Q", len(header)) + header + b"\x00" * 16)
    return path




def _template(name: str = T2I) -> dict:
    return copy.deepcopy(get_workflow_registry().get(name).data)


# ---------------------------------------------------------------- Workflow Registry


def test_builtin_templates_are_versioned_and_valid():
    registry = get_workflow_registry()
    keys = {t.key for t in registry.templates()}
    assert {"minimax-h3-image.t2i@1.0.0", "minimax-h3-image.edit@1.0.0"} <= keys
    assert registry.issues == []
    t2i = registry.select("minimax-h3-image", output_type="image", has_reference=False)
    edit = registry.select("minimax-h3-image", output_type="image", has_reference=True)
    assert (t2i.workflow_id, edit.workflow_id) == ("minimax-h3-image.t2i", "minimax-h3-image.edit")
    public = t2i.public()
    assert "prompt" not in public and "targets" not in json.dumps(public["parameters"])


def test_registry_fails_closed_for_unsupported_model_or_video():
    registry = get_workflow_registry()
    with pytest.raises(WorkflowRegistryError) as exc:
        registry.select("minimax-h3-image", output_type="video", has_reference=False)
    assert exc.value.code == "WORKFLOW_REQUIRED"
    with pytest.raises(WorkflowRegistryError) as exc:
        registry.select("some-other-model", output_type="image", has_reference=False)
    assert exc.value.code == "WORKFLOW_REQUIRED"
    with pytest.raises(WorkflowRegistryError) as exc:
        registry.select("other", output_type="image", has_reference=False, workflow_id=T2I)
    assert exc.value.code == "WORKFLOW_MODEL_MISMATCH"


@pytest.mark.parametrize("mutate,expected", [
    (lambda t: t.update(runtime="sdcpp"), "runtime"),
    (lambda t: t["parameters"]["prompt"].update(targets=[["404", "prompt"]]), "錨點"),
    (lambda t: t["lora_anchors"][0].update(kind="clip_only"), "LoRA"),
    (lambda t: t.update(verification={"status": "TRUST_ME"}), "verification"),
])
def test_invalid_templates_are_rejected(mutate, expected):
    data = _template()
    mutate(data)
    with pytest.raises(WorkflowRegistryError) as exc:
        _check_template(data, "test")
    assert expected in str(exc.value)


def test_registry_dir_skips_broken_files_without_crashing(tmp_path):
    (tmp_path / "broken.json").write_text("{not json", encoding="utf-8")
    good = _template()
    good["version"] = "9.9.9"
    (tmp_path / "good.json").write_text(json.dumps(good), encoding="utf-8")
    registry = WorkflowRegistry()
    registry.load_dir(tmp_path, source="configured")
    assert [t.key for t in registry.templates()] == [f"{T2I}@9.9.9"]
    assert registry.issues and registry.issues[0]["file"] == "broken.json"


def test_compatibility_reports_missing_nodes_models_and_loras():
    template = get_workflow_registry().get(T2I)
    info = _object_info()
    assert compatibility(template, info)["status"] == "COMPATIBLE"
    assert compatibility(template, None)["status"] == "NOT_CHECKED"
    missing_model = copy.deepcopy(info)
    missing_model["UNETLoader"]["input"]["required"]["unet_name"] = [["other.safetensors"], {}]
    result = compatibility(template, missing_model)
    assert result["status"] == "MISSING_DEPENDENCY" and any(p["code"] in {"MISSING_MODEL", "VALUE_NOT_AVAILABLE"} for p in result["problems"])
    no_node = {k: v for k, v in info.items() if k != "MiniMaxH3ImageConditioning"}
    assert compatibility(template, no_node)["status"] == "MISSING_DEPENDENCY"
    assert set(compatibility(template, info)["available_loras"]) == {PDMD, SWAP}


# ---------------------------------------------------------------- 參數與 LoRA 注入


def test_apply_template_writes_only_declared_anchors_and_keeps_template_intact():
    template = _template()
    before = copy.deepcopy(template)
    applied = apply_template(template, {"prompt": "紅色紙船", "seed": 42, "steps": 4, "size": "1000x1500"})
    assert template == before
    assert applied.prompt["5"]["inputs"]["prompt"] == "紅色紙船"
    assert applied.prompt["7"]["inputs"]["seed"] == 42 and applied.prompt["7"]["inputs"]["steps"] == 4
    assert (applied.prompt["5"]["inputs"]["width"], applied.prompt["5"]["inputs"]["height"]) == (992, 1504)  # 32 的倍數
    assert applied.seed == 42 and validate_prompt_against_object_info(applied.prompt, _object_info()) == []
    random_seed = apply_template(template, {"prompt": "x"}).seed
    assert isinstance(random_seed, int) and random_seed >= 0


@pytest.mark.parametrize("params,code", [
    ({}, "PARAMETER_REQUIRED"),
    ({"prompt": "x", "steps": 0}, "PARAMETER_OUT_OF_RANGE"),
    ({"prompt": "x", "steps": "many"}, "PARAMETER_INVALID"),
    ({"prompt": "x", "seed": -5}, "PARAMETER_OUT_OF_RANGE"),
])
def test_apply_template_rejects_bad_parameters(params, code):
    with pytest.raises(WorkflowError) as exc:
        apply_template(_template(), params)
    assert exc.value.code == code


def test_edit_template_requires_reference_and_sets_load_image():
    template = _template("minimax-h3-image.edit")
    with pytest.raises(WorkflowError) as exc:
        apply_template(template, {"prompt": "加上太陽眼鏡"})
    assert exc.value.code == "REFERENCE_REQUIRED"
    with pytest.raises(WorkflowError) as exc:
        apply_template(template, {"prompt": "x"}, reference_names=["a.png", "b.png"])
    assert exc.value.code == "REFERENCE_TOO_MANY"
    applied = apply_template(template, {"prompt": "加上太陽眼鏡"}, reference_names=["filmprint/pf_abc.png"])
    assert applied.prompt["45"]["inputs"]["image"] == "filmprint/pf_abc.png"
    assert validate_prompt_against_object_info(applied.prompt, _object_info()) == []


def test_lora_chain_injection_order_strength_and_rewiring():
    template = _template()
    loras = parse_lora_selections([
        {"lora": PDMD, "strength_model": 0.8},
        {"id": f"comfyui-lora:{SWAP}", "weight": 0.5},
        {"lora": SWAP, "strength_model": 1.0, "enabled": False},
    ])
    applied = apply_template(template, {"prompt": "x", "seed": 1}, loras=loras)
    chain = [applied.prompt[r["node_id"]] for r in applied.loras]
    assert [r["lora"] for r in applied.loras] == [PDMD, SWAP]  # 停用的不注入，順序保留
    assert all(node["class_type"] == "LoraLoaderModelOnly" for node in chain)
    assert chain[0]["inputs"]["model"] == ["1", 0] and chain[0]["inputs"]["strength_model"] == 0.8
    assert chain[1]["inputs"]["model"] == [applied.loras[0]["node_id"], 0] and chain[1]["inputs"]["strength_model"] == 0.5
    assert applied.prompt["7"]["inputs"]["model"] == [applied.loras[1]["node_id"], 0]  # KSampler 改接鏈尾
    assert validate_prompt_against_object_info(applied.prompt, _object_info()) == []
    # 原 Template 的節點全部保留（不刪除、不虛構其他連線）
    assert set(template["prompt"]) <= set(applied.prompt)


def test_lora_policy_and_anchor_fail_closed():
    template = _template()
    with pytest.raises(WorkflowError) as exc:
        apply_template(template, {"prompt": "x"}, loras=[LoraSelection("unknown_sdxl_style.safetensors")])
    assert exc.value.code == "LORA_COMPATIBILITY_UNVERIFIED"
    no_anchor = _template()
    no_anchor["lora_anchors"] = []
    with pytest.raises(WorkflowError) as exc:
        apply_template(no_anchor, {"prompt": "x"}, loras=[LoraSelection(PDMD)])
    assert exc.value.code == "LORA_NOT_SUPPORTED_BY_WORKFLOW"
    with pytest.raises(WorkflowError):
        inject_loras(_template()["prompt"], {"kind": "model_clip", "model": ["1", 0]}, [LoraSelection(PDMD)])


@pytest.mark.parametrize("raw", [
    [{"lora": "../../evil.safetensors"}], [{"lora": "C:\\x.safetensors"}], [{"lora": PDMD, "strength_model": "nan"}],
    [{"lora": PDMD, "strength_model": 9}], "not-a-list", [{"lora": ""}],
])
def test_lora_selection_validation(raw):
    with pytest.raises(WorkflowError):
        parse_lora_selections(raw)


def test_validator_catches_dangling_links_and_dynamic_inputs():
    prompt = {"1": {"class_type": "VAEDecode", "inputs": {"samples": ["99", 0], "vae": ["2", 5]}},
              "2": {"class_type": "VAELoader", "inputs": {"vae_name": "minimax_h3_image_vae_fp16.safetensors"}}}
    codes = {p["code"] for p in validate_prompt_against_object_info(prompt, _object_info())}
    assert codes == {"DANGLING_LINK"}
    info = {"ResizeImageMaskNode": {"input": {"required": {"input": ["IMAGE", {}], "resize_type": ["COMFY_DYNAMICCOMBO_V3", {}]}}, "output": ["IMAGE"]}}
    dyn = {"1": {"class_type": "ResizeImageMaskNode", "inputs": {"input": ["1", 0]}}}
    assert "DYNAMIC_INPUT_UNSUPPORTED" in {p["code"] for p in validate_prompt_against_object_info(dyn, info)}


# ---------------------------------------------------------------- LoRA 派發閘門


class _Route:
    def __init__(self, protocol: str, upstream: str = "minimax-h3-image"):
        self.protocol, self.upstream_model = protocol, upstream


def test_lora_gate_depends_on_engine_capability_not_global_refusal():
    sel = [{"lora": PDMD, "strength_model": 1}]
    assert lora_dispatch_blocker("image", "x", [], route=_Route("openai")) is None
    assert lora_dispatch_blocker("image", "x", sel, route=_Route("openai")).startswith("LORA_ENGINE_NO_INJECTION")
    # H3 sd.cpp 影片保持原行為：不套用 ComfyUI Graph 注入
    assert lora_dispatch_blocker("video", "x", sel, route=_Route("sdcpp")).startswith("LORA_ENGINE_NO_INJECTION")
    assert lora_dispatch_blocker("image", "x", sel, route=_Route("comfyui")) is None
    assert lora_dispatch_blocker("image", "x", [{"lora": "x.safetensors"}], route=_Route("comfyui")).startswith("LORA_COMPATIBILITY_UNVERIFIED")
    assert lora_dispatch_blocker("video", "x", sel, route=_Route("comfyui")).startswith("WORKFLOW_REQUIRED")
    assert lora_dispatch_blocker("audio", "x", sel, route=_Route("comfyui")).startswith("LORA_UNSUPPORTED_KIND")


def test_generation_options_are_task_scoped():
    assert current_generation_options() == {}
    with generation_options({"seed": 7, "lora_selections": [{"lora": PDMD}], "negative": "ignored", "steps": None}) as opts:
        assert opts == {"seed": 7, "lora_selections": [{"lora": PDMD}]}
        assert current_generation_options()["seed"] == 7
    assert current_generation_options() == {}


# ---------------------------------------------------------------- Runtime Driver 與 Controller 信任邊界


def _comfy_install(tmp_path: Path) -> dict:
    root = tmp_path / "ComfyUI"
    (root / "models" / "unet").mkdir(parents=True)
    python = tmp_path / "py312" / "python.exe"
    python.parent.mkdir(parents=True)
    python.write_bytes(b"MZ fake interpreter")
    entry = root / "main.py"
    entry.write_text("print('comfy')\n", encoding="utf-8")
    out = tmp_path / "out"
    out.mkdir()
    return {"root": root, "python": python, "entry": entry, "out": out,
            "unet": _safetensors(root / "models" / "unet" / "minimax_h3_image_pruned_w4a8.safetensors"),
            "te": _safetensors(root / "models" / "text_encoders" / "te.safetensors"),
            "vae": _safetensors(root / "models" / "vae" / "vae.safetensors")}


def _profile(env: dict, **runtime) -> dict:
    return EngineProfile(id="comfy-h3", name="ComfyUI H3", manifest_id="minimax-h3-image-comfyui", manifest_version="1.1.0",
                         component_paths={"unet": str(env["unet"]), "text_encoder": str(env["te"]), "image_vae": str(env["vae"])},
                         runtime={"port": 8188, **runtime}).model_dump(mode="json")


def _controller(tmp_path: Path, env: dict, trusted: dict | None) -> tuple[LocalEngineController, TestClient]:
    controller = LocalEngineController({}, auth_token=TOKEN, browse_roots=[str(tmp_path)], log_roots=[], trusted_runtimes=trusted)
    return controller, TestClient(create_engine_controller_app(controller))


def test_comfyui_manifest_is_now_runnable_by_registered_driver():
    registry = get_engine_registry()
    manifest = registry.manifest("minimax-h3-image-comfyui", "1.1.0")
    assert registry.compatibility(manifest)["compatible"] is True
    driver = registry.runtime_for(manifest)
    assert driver.kind == "comfyui" and driver.provider_protocol == "comfyui"
    assert driver.allowed_executable_names == ()  # 不靠檔名白名單


def test_trusted_runtime_identity_is_validated_and_pinned(tmp_path):
    env = _comfy_install(tmp_path)
    identity = validate_trusted_runtimes({"comfyui": {"python": str(env["python"]), "entry": str(env["entry"]),
                                                      "args": ["--disable-all-custom-nodes", "--offline"], "output_dir": str(env["out"])}})
    assert identity["comfyui"]["python_sha256"] == hashlib.sha256(env["python"].read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="SHA256"):
        validate_trusted_runtimes({"comfyui": {"python": str(env["python"]), "entry": str(env["entry"]), "python_sha256": "0" * 64}})
    with pytest.raises(ValueError, match="main.py"):
        validate_trusted_runtimes({"comfyui": {"python": str(env["python"]), "entry": str(env["python"])}})
    with pytest.raises(ValueError, match="path-free"):
        validate_trusted_runtimes({"comfyui": {"python": str(env["python"]), "entry": str(env["entry"]), "args": ["--output-directory", "C:\\x"]}})
    with pytest.raises(ValueError, match="not supported"):
        validate_trusted_runtimes({"sdcpp": {"python": str(env["python"]), "entry": str(env["entry"])}})
    with pytest.raises(ValueError, match="absolute"):
        validate_trusted_runtimes({"comfyui": {"python": "\\\\attacker\\share\\python.exe", "entry": str(env["entry"])}})


def test_comfyui_managed_apply_requires_controller_identity_and_rejects_request_python(tmp_path):
    env = _comfy_install(tmp_path)
    _, client = _controller(tmp_path, env, None)
    resp = client.put("/engines/local-comfyui-image", json={"profile": _profile(env)}, headers=AUTH)
    assert resp.status_code == 400 and resp.json()["detail"]["code"] == "TRUSTED_RUNTIME_NOT_CONFIGURED"
    trusted = {"comfyui": {"python": str(env["python"]), "entry": str(env["entry"]), "args": ["--offline"], "output_dir": str(env["out"])}}
    controller, client = _controller(tmp_path, env, trusted)
    other_python = tmp_path / "other" / "python.exe"
    other_python.parent.mkdir()
    other_python.write_bytes(b"MZ")
    bad = client.put("/engines/local-comfyui-image", json={"profile": _profile(env, executable=str(other_python))}, headers=AUTH)
    assert bad.status_code == 400 and bad.json()["detail"]["code"] == "EXECUTABLE_NOT_TRUSTED_RUNTIME"
    ok = client.put("/engines/local-comfyui-image", json={"profile": _profile(env)}, headers=AUTH)
    assert ok.status_code == 200, ok.text
    spec = controller.spec_for("local-comfyui-image")
    assert spec.command[:3] == (str(env["python"]), "-s", str(env["entry"]))
    assert "--offline" in spec.command and "--output-directory" in spec.command and spec.mode == "managed"
    assert spec.cwd == str(env["entry"].parent)
    assert spec.verify_sha256[str(env["python"])] == hashlib.sha256(env["python"].read_bytes()).hexdigest()
    assert spec.free_url.endswith("/free") and spec.health_url.endswith("/system_stats")
    # extra_args 仍受 Manifest 白名單限制
    resp = client.put("/engines/local-comfyui-image", json={"profile": _profile(env, extra_args=["--enable-cors-header"])}, headers=AUTH)
    assert resp.status_code == 400 and resp.json()["detail"]["code"] == "EXTRA_ARG_NOT_ALLOWED"
    # 不影響 sd.cpp：直譯器仍被拒絕
    h3 = {"id": "h3", "name": "H3", "manifest_id": "minimax-h3-fl2va", "manifest_version": "1.0.0",
          "runtime": {"executable": str(env["python"])}}
    resp = client.put("/engines/local-video", json={"profile": h3}, headers=AUTH)
    assert resp.status_code == 400 and resp.json()["detail"]["code"] == "EXECUTABLE_FORBIDDEN"


async def test_managed_spawn_refuses_when_runtime_hash_changes(tmp_path):
    env = _comfy_install(tmp_path)
    trusted = {"comfyui": {"python": str(env["python"]), "entry": str(env["entry"])}}
    controller = LocalEngineController({}, auth_token=TOKEN, browse_roots=[str(tmp_path)], log_roots=[], trusted_runtimes=trusted)
    spec = EngineProcessSpec.from_dict("local-comfyui-image", {
        "command": [str(env["python"]), "-s", str(env["entry"])], "health_url": "http://127.0.0.1:8188/system_stats",
        "verify_sha256": {str(env["entry"]): controller.trusted_runtimes["comfyui"]["entry_sha256"]}})
    controller._specs["local-comfyui-image"] = spec
    env["entry"].write_text("import os  # tampered\n", encoding="utf-8")
    from app.services.engine_controller import HookRequest

    with patch("subprocess.Popen") as popen:
        code, body = await controller.handle_hook(HookRequest(action="load", engine="local-comfyui-image", model_id="", request_id="r1"))
    assert code == 500 and body["error"].startswith("RUNTIME_INTEGRITY_FAILED") and not popen.called


async def test_external_mode_never_spawns_or_kills_and_reports_release_honestly(tmp_path):
    from app.services.engine_controller import HookRequest

    spec = EngineProcessSpec.from_dict("local-comfyui-image", {
        "mode": "external", "health_url": "http://127.0.0.1:8188/system_stats",
        "free_url": "http://127.0.0.1:8188/free", "busy_url": "http://127.0.0.1:8188/queue"})
    with pytest.raises(ValueError):
        EngineProcessSpec.from_dict("x", {"mode": "external", "command": ["a"], "health_url": "http://127.0.0.1:1/"})
    with pytest.raises(ValueError):
        EngineProcessSpec.from_dict("x", {"mode": "external", "health_url": "http://127.0.0.1:1/", "free_url": "http://10.0.0.5/free"})
    controller = LocalEngineController({"local-comfyui-image": spec}, auth_token=TOKEN, log_roots=[])
    calls: list[str] = []
    queue_state = {"queue_running": [[1, "x", {}, {}, []]], "queue_pending": []}

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.method} {request.url.path}")
        if request.url.path == "/queue":
            return httpx.Response(200, json=queue_state)
        return httpx.Response(200, json={})

    real_client = httpx.AsyncClient
    # KNIFE-10 P0-3：external /free 後須以實測 VRAM 回收驗證才可宣告 RELEASED；
    # mock query_nvidia_smi 回有效樣本（基線帶內）模擬已回收，不弱化任何原斷言。
    smi_sample = {"available": True, "name": "Mock GPU", "memory_used_mib": 1024, "memory_total_mib": 32768}
    with patch("app.services.engine_controller.httpx.AsyncClient", lambda **kw: real_client(transport=httpx.MockTransport(handler))), \
            patch("app.services.engine_controller.query_nvidia_smi", return_value=smi_sample), \
            patch("subprocess.Popen") as popen, patch("subprocess.run") as run:
        code, body = await controller.handle_hook(HookRequest(action="load", engine="local-comfyui-image", model_id="m", request_id="l1"))
        assert code == 200 and body["state"] == "LOADED" and body["pid"] is None and body["external"] is True
        busy_code, busy = await controller.handle_hook(HookRequest(action="unload", engine="local-comfyui-image", model_id="m", request_id="u1"))
        assert busy_code == 409 and busy["error"] == "EXTERNAL_RUNTIME_BUSY"
        queue_state["queue_running"] = []
        with patch("app.services.engine_controller.asyncio.sleep"):
            code, body = await controller.handle_hook(HookRequest(action="unload", engine="local-comfyui-image", model_id="m", request_id="u2"))
        assert code == 200 and body["state"] == "RELEASED" and body["process_terminated"] is False
        assert not popen.called  # 從不啟動外部程序
        assert not any("taskkill" in str(call.args[0]) for call in run.call_args_list)  # 也不 taskkill（只允許 nvidia-smi 查詢）
    assert "POST /free" in calls


def test_canvas_node_lora_follows_engine_gate_not_global_refusal():
    """畫布節點：LoRA 依實際路由判斷；非 ComfyUI 路由仍明確拒絕，ComfyUI 路由則帶入 lora_selections（依序）。"""
    from app.printfilm_studio import workflow

    node = {"type": "image", "data": {"modelId": "local-comfyui-image:minimax-h3-image",
                                      "loraSelections": [{"id": f"comfyui-lora:{PDMD}", "weight": 0.7}, {"id": f"comfyui-lora:{SWAP}", "weight": 0.4}]}}
    settings = {"imageRatio": "1:1"}
    with patch("app.services.media_model_presets.current_model_selection", lambda kind, model, *a: model), \
            patch("app.services.comfyui.dispatch.resolve_media_route", return_value=_Route("openai")), \
            pytest.raises(ValueError, match="LORA_ENGINE_NO_INJECTION"):
        workflow.params_for(node, settings)
    # H3 S2：受限的 SWAP 預設被 H3 適配器擋下（整批拒）；只選不受限的 PDMD 才放行
    with patch("app.services.media_model_presets.current_model_selection", lambda kind, model, *a: model), \
            patch("app.services.comfyui.dispatch.resolve_media_route", return_value=_Route("comfyui")), \
            pytest.raises(ValueError, match="LORA_RESTRICTED"):
        workflow.params_for(node, settings)
    node["data"]["loraSelections"] = [{"id": f"comfyui-lora:{PDMD}", "weight": 0.7}]
    with patch("app.services.media_model_presets.current_model_selection", lambda kind, model, *a: model), \
            patch("app.services.comfyui.dispatch.resolve_media_route", return_value=_Route("comfyui")):
        kind, params = workflow.params_for(node, settings)
    assert kind == "image"
    assert [item["lora"] for item in params["lora_selections"]] == [f"comfyui-lora:{PDMD}"]
    assert [item["strength_model"] for item in params["lora_selections"]] == [0.7]
    assert [s.name for s in parse_lora_selections(params["lora_selections"])] == [PDMD]
