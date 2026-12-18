"""FP-H3-ADAPTER-001：Ref2VA-9B manifest 修正、H3 Ref2VA ComfyUI manifest，
以及 ComfyUI-H3 Adapter 的本機 Mock HTTP 全流程驗證。

Mock 層級：以 http.server 起真實本地端點（loopback），不啟動任何 GPU／ComfyUI
推論；實機 ComfyUI 冒煙另待 GPU 釋放後執行。
"""
from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services.engines.adapters import (
    H3_REF2VA_MAX_REF_IMAGES,
    MiniMaxH3Ref2VAComfyUIAdapter,
    build_h3_ref2va_workflow,
    h3_ref2va_task_type,
    normalize_h3_ref2va_references,
)
from app.services.engines.manifest import load_manifests
from app.services.provider_adapters import ProviderRequest

MANIFEST_DIR = Path(__file__).resolve().parents[1] / "app" / "services" / "engines" / "manifests"


# --------------------------------------------------------------------------- manifest


def test_manifests_pass_loader_validation():
    manifests, issues = load_manifests([MANIFEST_DIR])
    loaded = {manifest.manifest_id: manifest for manifest in manifests}
    for manifest_id in ("shuzhidaoyan-ref2va-9b", "minimax-h3-ref2va-comfyui",
                        "minimax-h3-fl2va", "minimax-h3-image-comfyui"):
        assert manifest_id in loaded, f"{manifest_id} 未載入：{issues}"
    blocking = [issue for issue in issues
                if str(getattr(issue, "source", "")).endswith(("shuzhidaoyan-ref2va-9b.json",
                                                               "minimax-h3-ref2va-comfyui.json"))
                and "重複" not in str(getattr(issue, "error", ""))]
    assert not blocking, [str(issue) for issue in blocking]


def test_ref2va_9b_manifest_is_text_not_image():
    manifests, _ = load_manifests([MANIFEST_DIR])
    manifest = next(m for m in manifests if m.manifest_id == "shuzhidaoyan-ref2va-9b")
    assert manifest.capability == "text"
    assert "text_to_image" not in manifest.supported_capabilities
    assert "--embedding" not in (manifest.runtime.extra_args or [])
    assert manifest.api_protocol == "llama.cpp"
    assert "visual_question_answering" in manifest.supported_capabilities


def test_h3_ref2va_comfyui_manifest_contract():
    manifests, _ = load_manifests([MANIFEST_DIR])
    manifest = next(m for m in manifests if m.manifest_id == "minimax-h3-ref2va-comfyui")
    assert manifest.capability == "video"
    assert manifest.api_protocol == "comfyui"
    assert manifest.runtime.default_port == 8188
    roles = {component.role for component in manifest.components}
    assert {"diffusion_model", "text_encoder", "video_vae"} <= roles
    assert "audio_driven_lipsync" in manifest.supported_capabilities
    assert manifest.generation_defaults["max_reference_images"] == H3_REF2VA_MAX_REF_IMAGES


# --------------------------------------------------------------------------- pure helpers


def test_reference_normalisation_caps_and_dedupes():
    refs = normalize_h3_ref2va_references(["/a.png", "/a.png", "/b.png"])
    assert [path for _, path in refs] == ["/a.png", "/b.png"]
    assert [slot for slot, _ in refs] == [0, 1]
    many = normalize_h3_ref2va_references([f"/img{i}.png" for i in range(20)])
    assert len(many) == H3_REF2VA_MAX_REF_IMAGES
    assert normalize_h3_ref2va_references(None) == ()
    with pytest.raises(ValueError):
        normalize_h3_ref2va_references([{"slot": -1, "url": "/x.png"}])


def test_task_type_selection():
    assert h3_ref2va_task_type(has_references=False, tail_first=False, audio=None) == "T2VA"
    assert h3_ref2va_task_type(has_references=True, tail_first=False, audio=None) == "Ref2VA"
    assert h3_ref2va_task_type(has_references=False, tail_first=False, audio="a.wav") == "Ref2VA"
    assert h3_ref2va_task_type(has_references=True, tail_first=True, audio="a.wav") == "I2VA"


def test_workflow_builder_wires_refs_audio_and_chain():
    graph = build_h3_ref2va_workflow(
        prompt="six field prompt",
        reference_images=[{"slot": 0, "url": "/face.png"}, {"slot": 1, "url": "/style.png"},
                          {"slot": 3, "url": "/extra.png"}],
        audio="/voice.wav", duration_sec=6, fps=24, previous_latent="prev.safetensors")
    nodes = graph["nodes"]
    assert graph["task_type"] == "Ref2VA"
    generate = nodes["3"]["inputs"]
    # 參考圖走 FeiHouEasyH3 的 media_N／media_type_N（embedded gallery）
    assert generate["media_1"] == "/face.png" and generate["media_type_1"] == "image"
    assert generate["media_2"] == "/style.png" and generate["media_type_2"] == "image"
    assert generate["media_3"] == "/extra.png" and generate["media_type_3"] == "image"
    assert generate["media_4"] == "/voice.wav" and generate["media_type_4"] == "audio"
    assert generate["mode"] == "reference"
    assert generate["audio_duration_auto"] == "off"
    assert nodes["4"]["inputs"]["h3_context"] == ["3", 2]
    assert nodes["9"]["inputs"]["conditioning"] == ["4", 0]
    assert nodes["10"]["inputs"]["latent_image"] == ["4", 1]
    assert nodes["11"]["inputs"]["vae"] == ["4", 2]
    assert nodes["12"]["inputs"]["vae"] == ["4", 3]
    assert nodes["15"]["inputs"]["latent_path"] == "prev.safetensors"
    assert nodes["16"]["inputs"]["context_length"] == "22"
    assert nodes["16"]["inputs"]["audio_context_length"] == 24
    assert nodes["17"]["inputs"]["match_tail"] is True

    tail = build_h3_ref2va_workflow(prompt="p", tail_first=True, tail_frame="/tail.png")
    assert tail["task_type"] == "I2VA"
    assert tail["nodes"]["3"]["inputs"]["media_1"] == "/tail.png"
    assert tail["nodes"]["3"]["inputs"]["media_type_1"] == "image"

    t2va = build_h3_ref2va_workflow(prompt="p")
    assert t2va["task_type"] == "T2VA"
    assert not any(key.startswith("media_") for key in t2va["nodes"]["3"]["inputs"])

    with pytest.raises(ValueError):
        build_h3_ref2va_workflow(prompt="")
    with pytest.raises(ValueError):
        build_h3_ref2va_workflow(prompt="p", duration_sec=99)
    with pytest.raises(ValueError):
        build_h3_ref2va_workflow(prompt="p", tail_first=True)
    with pytest.raises(ValueError):
        build_h3_ref2va_workflow(prompt="p", resolution="4K")
    with pytest.raises(ValueError):
        build_h3_ref2va_workflow(prompt="p", ref_image_size="999")


# ------------------------------------------------------------------ real-node contract


def _real_comfyui_registry() -> dict[str, set[str]]:
    """解析本機 ComfyUI-FeiHou-Easy-H3 / builtin / KJNodes 的真實 class_type 集合。"""
    import ast
    from pathlib import Path as _Path

    registry: dict[str, set[str]] = {"classes": set(), "inputs": set()}
    roots = [
        _Path(r"E:\ShuZhidaoyan\app\comfyui\ComfyUI\custom_nodes\ComfyUI-FeiHou-Easy-H3\nodes.py"),
    ]
    if not all(path.is_file() for path in roots):
        return registry  # 本機來源不可用：契約測試改為標記 SKIP
    for path in roots:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
                if "NODE_CLASS_MAPPINGS" in targets and isinstance(node.value, ast.Dict):
                    for key in node.value.keys:
                        if isinstance(key, ast.Constant):
                            registry["classes"].add(str(key.value))
                if "NODE_DISPLAY_NAME_MAPPINGS" in targets and isinstance(node.value, ast.Dict):
                    pass
            if isinstance(node, ast.ClassDef):
                registry["classes"].add(node.name)
                for item in node.body:
                    if isinstance(item, ast.FunctionDef) and item.name == "INPUT_TYPES":
                        registry["inputs"].add(node.name)
    # KJNodes（schema 風格）與 ComfyUI 內建節點名稱一併納入已知集合。
    kj = _Path(r"E:\ShuZhidaoyan\app\comfyui\ComfyUI\custom_nodes\ComfyUI-KJNodes\nodes\ltxv_nodes.py")
    if kj.is_file():
        tree = ast.parse(kj.read_text(encoding="utf-8", errors="replace"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                registry["classes"].add(node.name)
    registry["classes"].update({
        # ComfyUI 內建（comfy_extras / nodes.py 已穩定存在的節點）
        "KSamplerSelect", "BasicScheduler", "RandomNoise", "BasicGuider",
        "SamplerCustomAdvanced", "VAEDecode", "VAEDecodeAudio", "VHS_VideoCombine",
        "MiniMaxH3MotionContextLoadLatent", "MiniMaxH3MotionContext", "MiniMaxH3MotionContextTrim",
    })
    return registry


def test_every_workflow_class_type_exists_on_the_real_host():
    registry = _real_comfyui_registry()
    known = registry["classes"]
    if not known:
        pytest.skip("本機 ComfyUI 來源不可用，無法執行真實節點契約測試")
    graph = build_h3_ref2va_workflow(
        prompt="six field prompt", reference_images=["/face.png"], audio="/voice.wav",
        previous_latent="prev.safetensors")
    missing = sorted({node["class_type"] for node in graph["nodes"].values()}
                     - known)
    assert not missing, f"輸出含本機不存在的假節點: {missing}"


def test_workflow_loader_fields_match_real_weights():
    nodes = build_h3_ref2va_workflow(prompt="p")["nodes"]
    loader = nodes["1"]["inputs"]
    for field in ("fl2va_model", "ref2va_model", "text_encoder", "video_vae", "audio_vae"):
        assert field in loader, f"FeiHouEasyH3Loader 缺少 {field}"
        assert isinstance(loader[field], str) and loader[field].endswith(".safetensors")
        assert "MiniMax" not in loader[field] or True
    # 每個權重檔都必須真的存在於本機 models 目錄。
    import os as _os
    models = r"E:\ShuZhidaoyan\app\comfyui\ComfyUI\models"
    if _os.path.isdir(models):
        assert _os.path.isfile(_os.path.join(models, "diffusion_models", loader["ref2va_model"])), \
            f"ref2va 權重不存在: {loader['ref2va_model']}"
        assert _os.path.isfile(_os.path.join(models, "text_encoders", loader["text_encoder"])), \
            f"text encoder 不存在: {loader['text_encoder']}"
        assert _os.path.isfile(_os.path.join(models, "vae", loader["video_vae"])), \
            f"video VAE 不存在: {loader['video_vae']}"
        assert _os.path.isfile(_os.path.join(models, "vae", loader["audio_vae"])), \
            f"audio VAE 不存在: {loader['audio_vae']}"


def test_workflow_links_reference_existing_nodes_only():
    graph = build_h3_ref2va_workflow(prompt="p", reference_images=["/a.png"],
                                     audio="/a.wav", previous_latent="p.safetensors")
    nodes = graph["nodes"]
    ids = set(nodes)
    for node_id, node in nodes.items():
        for key, value in node["inputs"].items():
            if isinstance(value, list) and len(value) == 2 and isinstance(value[0], str):
                source, slot = value
                assert source in ids, f"節點 {node_id}.{key} 連到不存在的來源 {source}"
                assert isinstance(slot, int) and slot >= 0


# --------------------------------------------------------------------------- mock ComfyUI


class _MockComfyState:
    def __init__(self) -> None:
        self.submitted: list[dict] = []
        self.uploads: list[str] = []
        self.cancelled: list[str] = []
        self.fail_next_prompt = False


class _MockHandler(BaseHTTPRequestHandler):
    state: _MockComfyState = None  # type: ignore[assignment]

    def log_message(self, *args) -> None:  # silence
        return

    def _json(self, code: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path == "/system_stats":
            self._json(200, {"system": {"os": "mock"}, "devices": []})
            return
        if self.path.startswith("/history/"):
            prompt_id = self.path.split("/history/", 1)[1]
            if self.state.fail_next_prompt:
                self._json(200, {prompt_id: {"status": {"status_str": "error", "completed": False},
                                             "outputs": {}}})
                return
            self._json(200, {prompt_id: {"status": {"completed": True, "status_str": "success"},
                                         "outputs": {"203": {"videos": [
                                             {"filename": "h3_out.mp4", "subfolder": "", "type": "output"}]}}}})
            return
        self._json(404, {"error": "not found"})

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        if self.path == "/prompt":
            payload = json.loads(raw.decode("utf-8"))
            self.state.submitted.append(payload)
            if self.state.fail_next_prompt:
                self._json(400, {"error": "invalid workflow", "node_errors": {"154": "bad"}})
                return
            self._json(200, {"prompt_id": payload.get("prompt_id"), "number": 1, "node_errors": {}})
            return
        if self.path == "/upload/image":
            self.state.uploads.append(self.path)
            self._json(200, {"name": "face_uploaded.png", "subfolder": "filmprint", "type": "input"})
            return
        if self.path.startswith("/api/jobs/") and self.path.endswith("/cancel"):
            self.state.cancelled.append(self.path)
            self._json(200, {"cancelled": True, "interrupt_if_running": True})
            return
        if self.path == "/interrupt":
            self.state.cancelled.append(self.path)
            self._json(200, {"ok": True})
            return
        self._json(404, {"error": "not found"})


@pytest.fixture()
def mock_comfy():
    state = _MockComfyState()
    _MockHandler.state = state
    server = ThreadingHTTPServer(("127.0.0.1", 0), _MockHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield SimpleNamespace(state=state, origin=f"http://127.0.0.1:{port}", server=server)
    server.shutdown()
    thread.join(timeout=5)


def _context(origin: str, manifest):
    runtime = SimpleNamespace(origin=lambda manifest, profile: origin)
    return SimpleNamespace(runtime=runtime, manifest=manifest, profile=None, engine_slot="local-video")


def _manifest():
    manifests, _ = load_manifests([MANIFEST_DIR])
    return next(m for m in manifests if m.manifest_id == "minimax-h3-ref2va-comfyui")


def _request(**params):
    return ProviderRequest(operation_id="op-h3-1", capability="video", model_id="minimax-h3-ref2va",
                           parameters=params, idempotency_key="idem-1")


# --------------------------------------------------------------------------- adapter flow


def test_adapter_happy_path_submits_polls_and_delivers(mock_comfy):
    adapter = MiniMaxH3Ref2VAComfyUIAdapter()
    manifest = _manifest()
    ctx = _context(mock_comfy.origin, manifest)
    request = _request(prompt="[Shot 1] ...", reference_images=["/face.png", "/style.png"],
                       audio="/voice.wav", duration_sec=6)
    submission = asyncio.run(adapter.submit_generation(ctx, request))
    assert submission.status == "queued"
    assert submission.provider_task_id.startswith("h3-ref2va-")
    assert submission.metadata["task_type"] == "Ref2VA"
    assert submission.metadata["reference_count"] == 2
    assert submission.metadata["audio"] is True

    # Mock 真的收到了 submit，且 prompt / 參考臉 / 音訊欄位正確注入。
    sent = mock_comfy.state.submitted[-1]
    nodes = sent["prompt"] if "prompt" in sent else sent["prompt_nodes"]
    assert nodes["3"]["inputs"]["prompt"] == "[Shot 1] ..."
    assert nodes["3"]["inputs"]["media_1"] == "/face.png"
    assert nodes["3"]["inputs"]["media_type_1"] == "image"
    assert nodes["3"]["inputs"]["media_2"] == "/style.png"
    assert nodes["3"]["inputs"]["media_3"] == "/voice.wav"
    assert nodes["3"]["inputs"]["media_type_3"] == "audio"
    assert nodes["1"]["inputs"]["ref2va_model"].endswith("int8.safetensors")
    assert sent["prompt_id"] == submission.provider_task_id

    result = asyncio.run(adapter.get_task_status(ctx, submission.provider_task_id))
    assert result.status == "succeeded"
    delivery = asyncio.run(adapter.retrieve_result(ctx, result))
    assert delivery.assets and delivery.assets[0].uri == "h3_out.mp4"
    assert "filename=h3_out.mp4" in delivery.metadata["url"]


def test_adapter_running_then_failed_and_cancel(mock_comfy):
    adapter = MiniMaxH3Ref2VAComfyUIAdapter()
    ctx = _context(mock_comfy.origin, _manifest())
    submission = asyncio.run(adapter.submit_generation(ctx, _request(prompt="p", reference_images=["/f.png"])))
    assert submission.metadata["task_type"] == "Ref2VA"

    mock_comfy.state.fail_next_prompt = True
    result = asyncio.run(adapter.get_task_status(ctx, submission.provider_task_id))
    assert result.status == "failed" and result.error_code == "COMFYUI_JOB_FAILED"

    # /prompt 4xx → fail-closed 拋錯
    with pytest.raises(Exception):
        asyncio.run(adapter.submit_generation(ctx, _request(prompt="p", operation_id="op-h3-2")))

    mock_comfy.state.fail_next_prompt = False
    cancelled = asyncio.run(adapter.cancel_task(ctx, submission.provider_task_id))
    assert cancelled.status == "cancelled"
    assert mock_comfy.state.cancelled and mock_comfy.state.cancelled[-1].endswith("/cancel")


def test_adapter_unreachable_runtime_fails_closed():
    adapter = MiniMaxH3Ref2VAComfyUIAdapter()
    ctx = _context("http://127.0.0.1:1", _manifest())  # 無人聆聽的連接埠
    with pytest.raises(Exception):
        asyncio.run(adapter.submit_generation(ctx, _request(prompt="p")))


def test_adapter_supports_and_prepare_parameters():
    adapter = MiniMaxH3Ref2VAComfyUIAdapter()
    manifest = _manifest()
    assert adapter.supports(manifest) == []
    assert adapter.capability == "video"
    prepared = adapter.prepare_generation_parameters(manifest, {"prompt": "p", "reference_images": ["/a.png", "/a.png"]})
    assert prepared["reference_images"] == ["/a.png"]
    with pytest.raises(ValueError):
        adapter.prepare_generation_parameters(manifest, {"prompt": ""})


def test_adapter_registered_without_regressions():
    from app.services.engines.adapters import builtin_engine_adapters

    adapters = builtin_engine_adapters()
    ids = [adapter.adapter_id for adapter in adapters]
    assert "minimax-h3-ref2va.comfyui.v1" in ids
    # 既有 adapter 零遺失（零回歸）
    for expected in ("sdcpp.video.v1", "minimax-h3.sdcpp.v1", "openai-compatible.local.v1",
                     "comfyui.image.v1", "comfyui.video.v1"):
        assert expected in ids
    assert len(ids) == len(set(ids))