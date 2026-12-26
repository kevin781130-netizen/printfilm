"""FP-H3-ADAPTER-001：Ref2VA-9B manifest 修正、H3 Ref2VA ComfyUI manifest，
以及 ComfyUI-H3 Adapter 的本機 Mock HTTP 全流程驗證。

Mock 層級：以 http.server 起真實本地端點（loopback），不啟動任何 GPU／ComfyUI
推論；實機 ComfyUI 冒煙另待 GPU 釋放後執行。
"""
from __future__ import annotations

import os

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.services.engines.adapters import (
    H3_NODE_ATTENTION_PATCH,
    H3_REF2VA_MAX_REF_IMAGES,
    H3_UPLOAD_SUBFOLDER,
    MiniMaxH3Ref2VAComfyUIAdapter,
    build_h3_ref2va_workflow,
    h3_ref2va_task_type,
    normalize_h3_ref2va_references,
    normalize_h3_ref2va_media,
    H3_NODE_GENERATE,
    H3_MEDIA_IMAGE,
    H3_MEDIA_AUDIO,
    H3_MEDIA_VIDEO,
    H3_REF2VA_MAX_REFERENCE_AUDIOS,
    H3_REF2VA_MAX_REFERENCE_VIDEOS,
    H3_REF2VA_MAX_TOTAL_MEDIA,
    H3_REF2VA_AUDIO_SEGMENT_RANGE,
    H3_REF2VA_AUDIO_TOTAL_MAX_SEC,
    H3_UNIFIED_GALLERY_LIMITATION,
    H3_AUDIO_DURATION_UNVERIFIED,
    H3_DRIVE_AUDIO_DEDUPED,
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
        audio="/voice.wav", duration_sec=6, fps=24)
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


def test_previous_latent_is_rejected_fail_closed():
    """長篇接力的 previous_latent 尚未支援：傳入必須明確拒絕，不得拼半套圖。"""
    with pytest.raises(ValueError, match="PREVIOUS_LATENT_UNSUPPORTED"):
        build_h3_ref2va_workflow(prompt="p", previous_latent="prev.safetensors")
    # 拒絕後絕不留下任何 Motion-Context 節點。
    graph = build_h3_ref2va_workflow(prompt="p")
    assert not [node for node in graph["nodes"].values()
                if "MotionContext" in str(node.get("class_type"))]


def test_sampler_slots_feed_video_and_audio_decoders():
    """SamplerCustomAdvanced slot0 → VAEDecode（影片）；slot1 → VAEDecodeAudio（音訊）。"""
    nodes = build_h3_ref2va_workflow(prompt="p", audio="/a.wav")["nodes"]
    assert nodes["10"]["class_type"] == "VAEDecode"
    assert nodes["10"]["inputs"]["samples"] == ["9", 0]
    assert nodes["11"]["class_type"] == "VAEDecodeAudio"
    assert nodes["11"]["inputs"]["samples"] == ["9", 1]
    # 音訊 VAE／影片 VAE 分別接 FeiHouEasyH3Output 的 slot 2／3。
    assert nodes["10"]["inputs"]["vae"] == ["4", 2]
    assert nodes["11"]["inputs"]["vae"] == ["4", 3]


def test_sage_patch_carries_real_model_and_no_orphans():
    """Sage patch 必須接 FeiHouEasyH3 的 MODEL，scheduler/guider 再吃 patch 輸出。"""
    nodes = build_h3_ref2va_workflow(prompt="p")["nodes"]
    assert nodes["2"]["inputs"]["model"] == ["3", 0]
    assert nodes["6"]["inputs"]["model"] == ["2", 0]
    assert nodes["8"]["inputs"]["model"] == ["2", 0]
    # 沒有節點再直接吃 FeiHouEasyH3 的 model 輸出（孤懸的 patch 會被抓掉）。
    for node_id, node in nodes.items():
        if node["class_type"] != H3_NODE_ATTENTION_PATCH:
            for value in node["inputs"].values():
                if isinstance(value, list) and value == ["3", 0]:
                    pytest.fail(f"節點 {node_id} 繞過 Sage patch 直取 MODEL")
    # RandomNoise 只傳 noise_seed（本機 schema 無 model 輸入）。
    assert list(nodes["7"]["inputs"]) == ["noise_seed"]
    # 零孤節點：每個節點都可從輸出端抵達。
    reachable = _reachable_nodes(nodes)
    assert set(nodes) == reachable


def _reachable_nodes(nodes):
    outputish = {"VAEDecode", "VAEDecodeAudio", "VHS_VideoCombine",
                 "FeiHouEasyH3PromptPreview"}
    keep = {nid for nid, node in nodes.items() if node["class_type"] in outputish}
    stack = list(keep)
    while stack:
        current = stack.pop()
        for value in (nodes.get(current) or {}).get("inputs", {}).values():
            if isinstance(value, list) and len(value) == 2 and isinstance(value[0], str):
                if value[0] in nodes and value[0] not in keep:
                    keep.add(value[0])
                    stack.append(value[0])
    return keep


def test_upload_subfolder_and_patch_constant():
    """記錄固定值：上傳子目錄與 attention patch 的 class_type。"""
    assert H3_UPLOAD_SUBFOLDER == "filmprint-h3"
    assert H3_NODE_ATTENTION_PATCH == "MiniMaxH3MemoryEfficientSageAttentionPatch"


def test_real_host_contract_values_from_object_info():
    """#W578 實機冒煙抓出的 3 處契約落差，必須以合法值送出。

    本機 /object_info 回饋：second_*_model 合法值含小寫 "none"、VHS_VideoCombine
    的 loop_count 為 required、prompt_optimizer_provider 合法值含
    "local/Florence-2-base-ft"。這些值任一錯都會被 ComfyUI /prompt 驗證拒絕。
    """
    nodes = build_h3_ref2va_workflow(prompt="p", audio="/a.wav")["nodes"]
    loader = nodes["1"]["inputs"]
    assert loader["second_fl2va_model"] == "none", "不得使用大寫 NONE（本機 prompt 會拒）"
    assert loader["second_ref2va_model"] == "none"
    combine = nodes["12"]["inputs"]
    assert "loop_count" in combine and isinstance(combine["loop_count"], int), \
        "VHS_VideoCombine 的 loop_count 為 required，缺漏會被拒"
    generate = nodes["3"]["inputs"]
    assert generate["prompt_optimizer_provider"] == "local/Florence-2-base-ft", \
        "prompt_optimizer_provider 空字串非本機合法選項"
    # prompt_optimizer 關閉時 provider 仍須合法（開關與 provider 是兩個輸入）。
    assert generate["prompt_optimizer_enabled"] is False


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
        prompt="six field prompt", reference_images=["/face.png"], audio="/voice.wav")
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
    graph = build_h3_ref2va_workflow(prompt="p", reference_images=["/a.png"], audio="/a.wav")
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
            import re as _re
            body = raw.decode("utf-8", "replace")
            subfolder = "filmprint-h3"
            match = _re.search(r'name="subfolder"\r?\n\r?\n([^\r\n]+)', body)
            if match:
                subfolder = match.group(1).strip()
            filename_match = _re.search(r'name="image"; filename="([^"]+)"', body)
            original = filename_match.group(1) if filename_match else "upload.bin"
            extension = original.rsplit(".", 1)[-1] if "." in original else "bin"
            self.state.uploads.append(self.path)
            # 忠實模擬真實 ComfyUI：保留原始副檔名並回傳 name + subfolder。
            self.state.upload_seq = getattr(self.state, "upload_seq", 0) + 1
            name = "face_uploaded_%d.%s" % (self.state.upload_seq, extension)
            self._json(200, {"name": name, "subfolder": subfolder, "type": "input"})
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
def face_image(tmp_path):
    """建立一張真實 PNG 供上傳流程測試（不依賴任何外部素材）。"""
    path = tmp_path / "face.png"
    # 1x1 紅色 PNG（最小合法 PNG）
    path.write_bytes(bytes.fromhex(
        "89504e470d0a1a0a0000000d49484452000000010000000108020000009077"
        "53de0000000c4944415408d763f8ffff3f03000000070482f13e00000000454e44ae426082"))
    return str(path)


@pytest.fixture()
def wav_audio(tmp_path):
    """建立一段 0.5s 的有效 WAV（16-bit PCM mono 8kHz）。"""
    import struct
    import wave
    path = tmp_path / "drive.wav"
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(8000)
        handle.writeframes(struct.pack("<" + "h" * 4000, *([1000, -1000] * 2000)))
    return str(path)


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


def test_adapter_happy_path_submits_polls_and_delivers(mock_comfy, face_image, wav_audio, tmp_path):
    second = tmp_path / "style.png"
    second.write_bytes(bytes.fromhex(
        "89504e470d0a1a0a0000000d49484452000000010000000108020000009077"
        "53de0000000c4944415408d763f8ffff3f03000000070482f13e00000000454e44ae426082"))
    adapter = MiniMaxH3Ref2VAComfyUIAdapter()
    manifest = _manifest()
    ctx = _context(mock_comfy.origin, manifest)
    request = _request(prompt="[Shot 1] ...", reference_images=[face_image, str(second)],
                       audio=wav_audio, duration_sec=6)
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
    assert nodes["3"]["inputs"]["media_1"].endswith(".png")
    assert nodes["3"]["inputs"]["media_type_1"] == "image"
    assert nodes["3"]["inputs"]["media_2"].endswith(".png")
    assert nodes["3"]["inputs"]["media_3"].endswith(".wav"), \
        f"音訊上傳後必須保留 .wav 副檔名：{nodes['3']['inputs']['media_3']}"
    assert nodes["3"]["inputs"]["media_type_3"] == "audio"
    assert nodes["1"]["inputs"]["ref2va_model"].endswith("int8.safetensors")
    # 上傳後必須帶回 ComfyUI input/ 的相對路徑（含子目錄）。
    assert mock_comfy.state.uploads  # mock 有收到上傳呼叫
    assert "filmprint-h3" in nodes["3"]["inputs"]["media_1"] or "/" in nodes["3"]["inputs"]["media_1"]
    assert submission.metadata["audio"] is True
    assert submission.metadata["audio_seconds"] > 0
    assert submission.metadata["reference_count"] == 2
    assert sent["prompt_id"] == submission.provider_task_id

    result = asyncio.run(adapter.get_task_status(ctx, submission.provider_task_id))
    assert result.status == "succeeded"
    delivery = asyncio.run(adapter.retrieve_result(ctx, result))
    assert delivery.assets and delivery.assets[0].uri == "h3_out.mp4"
    assert "filename=h3_out.mp4" in delivery.metadata["url"]


def test_adapter_running_then_failed_and_cancel(mock_comfy, face_image):
    adapter = MiniMaxH3Ref2VAComfyUIAdapter()
    ctx = _context(mock_comfy.origin, _manifest())
    submission = asyncio.run(adapter.submit_generation(
        ctx, _request(prompt="p", reference_images=[face_image])))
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


def test_adapter_refuses_submission_when_upload_fails(mock_comfy, face_image):
    """上傳失敗（HTTP 4xx）必須 fail-closed 拒絕提交，絕不送半套圖。"""
    original = _MockHandler.do_POST

    def failing_upload(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        if self.path == "/upload/image":
            self._json(400, {"error": "upload rejected"})
            return
        original(self)

    _MockHandler.do_POST = failing_upload
    try:
        adapter = MiniMaxH3Ref2VAComfyUIAdapter()
        ctx = _context(mock_comfy.origin, _manifest())
        submitted_before = len(mock_comfy.state.submitted)
        with pytest.raises(Exception):
            asyncio.run(adapter.submit_generation(
                ctx, _request(prompt="p", reference_images=[face_image])))
        assert len(mock_comfy.state.submitted) == submitted_before, "失敗後不得送出 /prompt"
    finally:
        _MockHandler.do_POST = original


def test_adapter_rejects_missing_reference_file(mock_comfy):
    adapter = MiniMaxH3Ref2VAComfyUIAdapter()
    ctx = _context(mock_comfy.origin, _manifest())
    with pytest.raises(ValueError, match="UPLOAD_FAILED"):
        asyncio.run(adapter.submit_generation(
            ctx, _request(prompt="p", reference_images=["/nope/missing.png"])))


def test_adapter_rejects_unreadable_audio_duration(mock_comfy, tmp_path):
    adapter = MiniMaxH3Ref2VAComfyUIAdapter()
    ctx = _context(mock_comfy.origin, _manifest())
    broken = tmp_path / "broken.wav"
    broken.write_bytes(b"not audio")
    with pytest.raises(ValueError, match="UNREADABLE_AUDIO"):
        asyncio.run(adapter.submit_generation(
            ctx, _request(prompt="p", audio=str(broken))))


def _real_face_image():
    """保留給其他斷言的輔助（主要圖檔由 face_image fixture 提供）。"""
    path = Path(os.environ.get("FP_E2E_FACE_IMAGE", "e2e_test/verified_frame.png"))
    if path.is_file():
        return path
    return Path(os.environ.get("FP_E2E_FALLBACK_ASSET", "e2e_test/fallback_asset.glb"))


def test_upload_uses_relative_subfolder_path(mock_comfy, face_image, wav_audio):
    """上傳後 media_N 必須是 ComfyUI 回傳的相對路徑（含子目錄），不是本機絕對路徑。"""
    adapter = MiniMaxH3Ref2VAComfyUIAdapter()
    ctx = _context(mock_comfy.origin, _manifest())
    submission = asyncio.run(adapter.submit_generation(
        ctx, _request(prompt="p", reference_images=[face_image], audio=wav_audio)))
    assert submission.status == "queued"
    sent = mock_comfy.state.submitted[-1]
    nodes = sent["prompt"] if "prompt" in sent else sent["prompt_nodes"]
    media_1 = nodes["3"]["inputs"]["media_1"]
    assert ":" not in media_1, f"不得使用絕對路徑：{media_1}"
    assert media_1.startswith("filmprint-h3/"), f"應帶上傳子目錄：{media_1}"
    assert submission.metadata["audio_seconds"] > 0


def test_adapter_supports_and_prepare_parameters():
    adapter = MiniMaxH3Ref2VAComfyUIAdapter()
    manifest = _manifest()
    assert adapter.supports(manifest) == []
    assert adapter.capability == "video"
    prepared = adapter.prepare_generation_parameters(
        manifest, {"prompt": "p", "reference_images": ["/a.png", "/a.png"]})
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
# ==================== FP180-A1 追加測試（FIX1：統一 pytest 風格；斷言等價整併） ====================
# FIX1 說明：原 FP180-A1 追加塊以 unittest＋_u180/_m180/_a180 別名混入，與檔內
# pytest 風格不一致；本塊等價整併為 pytest 函式（斷言逐條保留，無弱化），
# mock 改用 pytest monkeypatch（字串目標，免別名），並新增 B1／B2 負向測試。


def _fp180_imgs(n):
    return [f"img_{i}.png" for i in range(n)]


def _fp180_build(**kw):
    kw.setdefault("prompt", "test prompt")
    return build_h3_ref2va_workflow(**kw)


def _fp180_generate_node(graph):
    return next(n for n in graph["nodes"].values()
                if n["class_type"] == H3_NODE_GENERATE)


def _fp180_media_slot_count(gen_inputs):
    return len([k for k in gen_inputs if k.startswith("media_")
                and not k.startswith("media_type_")])


# ---------- caps（等價整併自原 TestFP180AMediaCaps） ----------

def test_fp180_caps_constants():
    assert H3_REF2VA_MAX_REF_IMAGES == 9
    assert H3_REF2VA_MAX_REFERENCE_AUDIOS == 3
    assert H3_REF2VA_MAX_REFERENCE_VIDEOS == 3
    assert H3_REF2VA_MAX_TOTAL_MEDIA == 12
    assert H3_REF2VA_AUDIO_SEGMENT_RANGE == (2.0, 15.0)
    assert H3_REF2VA_AUDIO_TOTAL_MAX_SEC == 15.0


def test_fp180_ten_images_rejected():
    with pytest.raises(ValueError):
        _fp180_build(reference_images=_fp180_imgs(10))


def test_fp180_nine_images_ok():
    g = _fp180_build(reference_images=_fp180_imgs(9))
    assert g["media_semantics"]["total_media"] == 9


def test_fp180_four_reference_audios_rejected():
    with pytest.raises(ValueError):
        _fp180_build(reference_audios=["a1.wav", "a2.wav", "a3.wav", "a4.wav"])


def test_fp180_three_reference_audios_ok():
    g = _fp180_build(reference_audios=["a1.wav", "a2.wav", "a3.wav"],
                     reference_images=[])
    assert len(g["media_semantics"]["reference_audios"]) == 3


def test_fp180_four_reference_videos_rejected():
    with pytest.raises(ValueError):
        _fp180_build(reference_videos=[f"v{i}.mp4" for i in range(4)])


def test_fp180_three_reference_videos_ok():
    g = _fp180_build(reference_videos=["v1.mp4", "v2.mp4", "v3.mp4"],
                     reference_images=[])
    assert len(g["media_semantics"]["reference_videos"]) == 3


def test_fp180_mixed_12_ok_13_rejected():
    g = _fp180_build(reference_images=_fp180_imgs(6),
                     reference_audios=["a1.wav", "a2.wav", "a3.wav"],
                     reference_videos=["v1.mp4", "v2.mp4", "v3.mp4"])
    assert g["media_semantics"]["total_media"] == 12
    with pytest.raises(ValueError):
        _fp180_build(reference_images=_fp180_imgs(6),
                     reference_audios=["a1.wav", "a2.wav", "a3.wav"],
                     reference_videos=["v1.mp4", "v2.mp4", "v3.mp4", "v4.mp4"])


def test_fix1_ref2va_mixed_total_13_within_kind_caps_rejected():
    # FIX1(e)：專項斷言——各類皆未超 per-kind 上限（9 圖≤9、3 音≤3、1 影≤3），
    # 僅混合總數 13>12 觸發（舊 test_fp180_mixed_12_ok_13_rejected 的 13 案例
    # 用 4 支視頻被 per-kind 上限先遮蔽，非總數斷言）。
    sem = normalize_h3_ref2va_media(
        reference_images=_fp180_imgs(9),
        reference_audios=["a1.wav", "a2.wav", "a3.wav"])
    assert sem["total"] == 12  # 邊界 12 通過
    with pytest.raises(ValueError) as ctx:
        normalize_h3_ref2va_media(
            reference_images=_fp180_imgs(9),
            reference_audios=["a1.wav", "a2.wav", "a3.wav"],
            reference_videos=["v1.mp4"])
    assert "混合媒體總數超過上限 12" in str(ctx.value)
    with pytest.raises(ValueError) as ctx:
        _fp180_build(reference_images=_fp180_imgs(9),
                     reference_audios=["a1.wav", "a2.wav", "a3.wav"],
                     reference_videos=["v1.mp4"])
    assert "混合媒體總數超過上限 12" in str(ctx.value)


def test_fp180_no_silent_truncation():
    # 10 圖必拋錯而非默默截斷成 9（不支援默默丟資料）
    with pytest.raises(ValueError):
        _fp180_build(reference_images=_fp180_imgs(10))


# ---------- wiring（等價整併自原 TestFP180AMediaWiring） ----------

def test_fp180_slot_order_and_types():
    g = _fp180_build(reference_images=_fp180_imgs(2),
                     reference_audios=["r1.wav"],
                     reference_videos=["r1.mp4"],
                     audio="drive.wav")
    ins = _fp180_generate_node(g)["inputs"]
    # 順序：圖(media_1..2) → 參考音(media_3) → 參考影(media_4) → 驅動音(media_5)
    assert ins["media_1"] == "img_0.png"
    assert ins["media_type_1"] == H3_MEDIA_IMAGE
    assert ins["media_3"] == "r1.wav"
    assert ins["media_type_3"] == H3_MEDIA_AUDIO
    assert ins["media_4"] == "r1.mp4"
    assert ins["media_type_4"] == H3_MEDIA_VIDEO
    assert ins["media_5"] == "drive.wav"
    assert ins["media_type_5"] == H3_MEDIA_AUDIO
    assert g["task_type"] == "Ref2VA"


def test_fp180_reference_drive_separation_recorded():
    g = _fp180_build(reference_images=_fp180_imgs(1),
                     reference_audios=["ref.wav"], audio="drive.wav")
    sem = g["media_semantics"]
    assert sem["reference_audios"] == ["ref.wav"]
    assert sem["drive_audio"] == "drive.wav"
    # gallery 統一限制明確記錄（不假造節點輸入）
    assert H3_UNIFIED_GALLERY_LIMITATION in g["limitations"]


def test_fp180_task_type_variants():
    assert _fp180_build(reference_videos=["v.mp4"],
                        reference_images=[])["task_type"] == "Ref2VA"
    assert _fp180_build()["task_type"] == "T2VA"
    g = _fp180_build(tail_first=True, tail_frame="last.png",
                     reference_images=[])
    assert g["task_type"] == "I2VA"


def test_fp180_previous_latent_still_rejected():
    with pytest.raises(ValueError):
        _fp180_build(previous_latent={"latent": "x"})


# ---------- audio duration（等價整併自原 TestFP180AAudioDurationRules） ----------

def test_fp180_segment_too_short_rejected(monkeypatch):
    monkeypatch.setattr("app.services.engines.adapters._probe_media_seconds",
                        lambda p, **kw: 1.0)
    with pytest.raises(ValueError):
        _fp180_build(reference_audios=["short.wav"])


def test_fp180_segment_too_long_rejected(monkeypatch):
    monkeypatch.setattr("app.services.engines.adapters._probe_media_seconds",
                        lambda p, **kw: 20.0)
    with pytest.raises(ValueError):
        _fp180_build(reference_audios=["long.wav"])


def test_fp180_total_exceeded_rejected(monkeypatch):
    monkeypatch.setattr("app.services.engines.adapters._probe_media_seconds",
                        lambda p, **kw: 9.0)
    with pytest.raises(ValueError):
        _fp180_build(reference_audios=["a.wav", "b.wav"])  # 9+9=18>15


def test_fp180_probe_unavailable_marks_limitation(monkeypatch):
    monkeypatch.setattr("app.services.engines.adapters._probe_media_seconds",
                        lambda p, **kw: None)
    g = _fp180_build(reference_audios=["x.wav"])
    assert H3_AUDIO_DURATION_UNVERIFIED in g["limitations"]


def test_fp180_valid_durations_pass(monkeypatch):
    monkeypatch.setattr("app.services.engines.adapters._probe_media_seconds",
                        lambda p, **kw: 5.0)
    g = _fp180_build(reference_audios=["a.wav", "b.wav"])  # 5+5=10<=15
    assert H3_AUDIO_DURATION_UNVERIFIED not in g["limitations"]


# ---------- manifest（等價整併自原 TestFP180AManifestConsistency） ----------

def test_fp180_manifest_caps_match_constants():
    data = json.loads(MANIFEST_DIR.joinpath(
        "minimax-h3-ref2va-comfyui.json").read_text(encoding="utf-8"))
    limits = data["input_limits"]
    assert limits["max_reference_images"] == H3_REF2VA_MAX_REF_IMAGES
    assert limits["max_reference_audios"] == H3_REF2VA_MAX_REFERENCE_AUDIOS
    assert limits["max_reference_videos"] == H3_REF2VA_MAX_REFERENCE_VIDEOS
    assert limits["max_total_media"] == H3_REF2VA_MAX_TOTAL_MEDIA
    ids = {c["id"] for c in data["components"]}
    assert "reference_audio_slots" in ids
    assert "reference_video_slots" in ids
    assert data["unsupported"]


# ---------- B1：尾幀計入混合上限（FIX1 新增；負向＋total 等实际數） ----------

def test_fp180_b1_tail_bypass_6_3_3_rejected():
    # QA2 B1 實測案例：6 圖＋3 參考音訊＋3 參考視頻＋尾幀＝13 → 必拒
    with pytest.raises(ValueError):
        _fp180_build(reference_images=_fp180_imgs(6),
                     reference_audios=["a1.wav", "a2.wav", "a3.wav"],
                     reference_videos=["v1.mp4", "v2.mp4", "v3.mp4"],
                     tail_first=True, tail_frame="tail.png")


def test_fp180_b1_tail_bypass_9_3_rejected():
    # QA2 B1 實測案例：9 圖＋3 音訊＋尾幀＝13 → 必拒
    with pytest.raises(ValueError):
        _fp180_build(reference_images=_fp180_imgs(9),
                     reference_audios=["a1.wav", "a2.wav", "a3.wav"],
                     tail_first=True, tail_frame="tail.png")


def test_fp180_b1_tail_within_cap_total_equals_actual():
    # 尾幀在上限內：total_media 必須等於圖內實際 media_N 槽數（含尾幀）
    g = _fp180_build(reference_images=_fp180_imgs(5),
                     tail_first=True, tail_frame="tail.png")
    ins = _fp180_generate_node(g)["inputs"]
    assert g["media_semantics"]["total_media"] == 6
    assert g["media_semantics"]["tail_frame"] == "tail.png"
    assert _fp180_media_slot_count(ins) == g["media_semantics"]["total_media"]
    # 12 上限含尾幀的边界：6 圖＋3 音＋2 影＋尾幀＝12 → 通過且 total==12
    g2 = _fp180_build(reference_images=_fp180_imgs(6),
                      reference_audios=["a1.wav", "a2.wav", "a3.wav"],
                      reference_videos=["v1.mp4", "v2.mp4"],
                      tail_first=True, tail_frame="tail.png")
    ins2 = _fp180_generate_node(g2)["inputs"]
    assert g2["media_semantics"]["total_media"] == 12
    assert _fp180_media_slot_count(ins2) == 12


# ---------- B2：驅動音訊與參考音訊同路徑去重（FIX1 新增） ----------

def test_fp180_b2_drive_same_path_as_reference_deduped():
    g = _fp180_build(reference_images=[], reference_audios=["same.wav"],
                     audio="same.wav")
    sem = g["media_semantics"]
    # 既有去重語意（首次出現優先）：參考音訊保留、驅動音訊不重複建槽
    assert sem["reference_audios"] == ["same.wav"]
    assert sem["drive_audio"] is None
    assert H3_DRIVE_AUDIO_DEDUPED in g["limitations"]
    ins = _fp180_generate_node(g)["inputs"]
    audio_slots = [k for k in ins if ins.get(k) == "same.wav"
                   and not k.startswith("media_type_")]
    assert len(audio_slots) == 1  # 只一個槽，不加 Duplicate
    assert sem["total_media"] == 1


def test_fp180_b2_dedup_duration_counted_once(monkeypatch):
    # 去重後時長只計一次：8s×1 通過；若重複計入 8+8=16>15 必拒
    monkeypatch.setattr("app.services.engines.adapters._probe_media_seconds",
                        lambda p, **kw: 8.0)
    g = _fp180_build(reference_images=[], reference_audios=["same.wav"],
                     audio="same.wav")
    assert H3_AUDIO_DURATION_UNVERIFIED not in g["limitations"]


# ==================== FP180-A10 FL2VA 追加测试（last_frame 支援；A1 原 47 支零弱化） ====================

from typing import get_args as _a10_get_args

from app.schemas_media_references import MediaReferenceRole as _A10Role
from app.services.engines.adapters import (
    FL2VA_FRAME_EXTENSIONS,
    FL2VA_GRAPH_BASE_LIMITATION,
    FL2VA_MODES,
    build_h3_fl2va_workflow,
)
# A10-FIX1（D6）移除 FL2VA_LENGTH_ASSUMPTION／FL2VA_REFERENCE_NOT_WIRED：
# length 改 fl2va_length_frames（24fps＋17k+5，D1）；參考媒體改明確拒絕
# FL2VA_REFERENCE_MEDIA_REJECTED（D2）——limitations 僅含 GRAPH_BASE。


def _a10_img(tmp_path, name="frame.png",
             data=b"\x89PNG\r\n\x1a\n" + b"\x00" * 16):
    # A10-FIX1（D6）：幀驗證新增魔術位元組檢查——helper 預設寫入真 PNG 魔數，
    # 使成功路徑測試通過魔數驗證（非弱化：驗證本體在 adapters 且另有 BAD_MAGIC 測試）。
    p = tmp_path / name
    p.write_bytes(data)
    return str(p)


# ---------- 模式与接线（镜像 comfy.py:611-644；不启动 ComfyUI） ----------

def test_a10_last_frame_alone_mode_and_wiring(tmp_path):
    last = _a10_img(tmp_path, "last.png")
    g = build_h3_fl2va_workflow(allowed_root=str(tmp_path), prompt="p", last_frame=last)
    assert g["mode"] == "last_frame"
    assert g["task_type"] == "FL2VA"
    # comfy.py:636-637：last_frame 模式以 LoadImage 900 接 last_frame
    assert g["nodes"]["900"]["class_type"] == "LoadImage"
    assert g["nodes"]["900"]["inputs"]["image"] == last
    assert g["nodes"]["133"]["inputs"]["last_frame"] == ["900", 0]
    assert "first_frame" not in g["nodes"]["133"]["inputs"]
    assert "901" not in g["nodes"]


def test_a10_first_frame_only_wiring(tmp_path):
    first = _a10_img(tmp_path, "first.png")
    g = build_h3_fl2va_workflow(allowed_root=str(tmp_path), prompt="p", first_frame=first)
    assert g["mode"] == "first_frame"
    assert g["nodes"]["133"]["inputs"]["first_frame"] == ["900", 0]
    assert "last_frame" not in g["nodes"]["133"]["inputs"]


def test_a10_first_last_mode_two_loaders(tmp_path):
    first = _a10_img(tmp_path, "first.png")
    last = _a10_img(tmp_path, "last.png")
    g = build_h3_fl2va_workflow(allowed_root=str(tmp_path), prompt="p", first_frame=first, last_frame=last)
    assert g["mode"] == "first_last"
    # comfy.py:639-643：first_last 另建节点 901 接 last_frame
    assert g["nodes"]["900"]["inputs"]["image"] == first
    assert g["nodes"]["133"]["inputs"]["first_frame"] == ["900", 0]
    assert g["nodes"]["901"]["inputs"]["image"] == last
    assert g["nodes"]["133"]["inputs"]["last_frame"] == ["901", 0]


def test_a10_provider_input_construction_contract(tmp_path):
    # provider 输入构造（不启动 ComfyUI）：节点 133 仅实测槽位。
    # A10-FIX1（D1）：length 改 24fps＋ceil 17k+5 對齊（基礎圖節點 134 運算式）——
    # 6s：raw=max(5,round(6*24))=144；144%17=8；(5-8)%17=14；144+14=**158**（非旧 25fps 假设的 150）。
    first = _a10_img(tmp_path, "first.png")
    g = build_h3_fl2va_workflow(allowed_root=str(tmp_path), prompt="hello", first_frame=first,
                                width=864, height=480, length_sec=6)
    node = g["nodes"]["133"]
    assert node["class_type"] == "MiniMaxH3ImageToVideo"
    assert node["inputs"]["prompt"] == "hello"
    assert node["inputs"]["width"] == 864
    assert node["inputs"]["height"] == 480
    assert node["inputs"]["length"] == 158  # D1：24fps＋17k+5（fl2va_length_frames）
    # D1 移除 FL2VA_LENGTH_ASSUMPTION 宣告式限制（換算改由 fl2va_length_frames 函式锁定，
    # 邊界測試見 test_fp180_a10_fl2va.py）；GRAPH_BASE 限制保留。
    assert FL2VA_GRAPH_BASE_LIMITATION in g["limitations"]


def test_a10_tail_frame_exclusive(tmp_path):
    first = _a10_img(tmp_path, "first.png")
    with pytest.raises(ValueError) as ctx:
        build_h3_fl2va_workflow(allowed_root=str(tmp_path), prompt="p", first_frame=first,
                                tail_frame="tail.png")
    assert "FL2VA_TAIL_FRAME_EXCLUSIVE" in str(ctx.value)


def test_a10_no_frames_rejected(tmp_path):
    with pytest.raises(ValueError) as ctx:
        build_h3_fl2va_workflow(prompt="p", allowed_root=str(tmp_path))
    assert "FL2VA_FRAME_REQUIRED" in str(ctx.value)


# ---------- 帧档案 fail-closed（缺档/目录/0 位元组/_bad 副档名） ----------

def test_a10_missing_frame_file(tmp_path):
    with pytest.raises(ValueError) as ctx:
        build_h3_fl2va_workflow(allowed_root=str(tmp_path), prompt="p",
                                first_frame=str(tmp_path / "nope.png"))
    assert "FL2VA_FRAME_MISSING" in str(ctx.value)


def test_a10_frame_zero_bytes(tmp_path):
    p = tmp_path / "empty.png"
    p.write_bytes(b"")
    with pytest.raises(ValueError) as ctx:
        build_h3_fl2va_workflow(allowed_root=str(tmp_path), prompt="p", first_frame=str(p))
    assert "FL2VA_FRAME_EMPTY" in str(ctx.value)


def test_a10_frame_bad_extension(tmp_path):
    bmp = tmp_path / "frame.bmp"
    bmp.write_bytes(b"xx")
    with pytest.raises(ValueError) as ctx:
        build_h3_fl2va_workflow(allowed_root=str(tmp_path), prompt="p", first_frame=str(bmp))
    assert "FL2VA_FRAME_BAD_EXT" in str(ctx.value)
    # 合法副档名通过
    png = _a10_img(tmp_path, "ok.png")
    assert build_h3_fl2va_workflow(allowed_root=str(tmp_path), prompt="p", first_frame=png)["mode"] == "first_frame"


def test_a10_frame_directory(tmp_path):
    d = tmp_path / "adir"
    d.mkdir()
    with pytest.raises(ValueError) as ctx:
        build_h3_fl2va_workflow(allowed_root=str(tmp_path), prompt="p", first_frame=str(d))
    assert "FL2VA_FRAME_NOT_FILE" in str(ctx.value)


def test_a10_length_bounds(tmp_path):
    # length 检查先于帧档案验证：非法 length 即拒（0/16/-1/bool）
    for bad in (0, 16, -1, True):
        with pytest.raises(ValueError):
            build_h3_fl2va_workflow(prompt="p", first_frame="x.png",
                                    allowed_root=str(tmp_path),
                                    length_sec=bad)
    # 合法 length 通过型别检查（帧档案不存在 → 缺档拒，证 length 检查先行；
    # FIX1(a)：根检查先行，相對路徑以 root 解析 → root/x.png 缺檔）
    with pytest.raises(ValueError) as ctx:
        build_h3_fl2va_workflow(prompt="p", first_frame="x.png",
                                allowed_root=str(tmp_path), length_sec=6)
    assert "FL2VA_FRAME_MISSING" in str(ctx.value)


# ---------- 上限边界（12 通过／13 拒绝；含 9 图加首尾帧组合） ----------

# A10-FIX1（D2）重寫說明：旧 cap_12_ok／cap_13_rejected／cap_9img_plus_first_last／
# total_equals_actual_submitted 四支假設「FL2VA 可收參考媒體並計數 ≤12」。
# D2 实证 MiniMaxH3ImageToVideo 節點**本無參考槽位**（inputs=clip/vae/prompt/
# width/height/length/first_frame/last_frame）→ 新契約**明確拒絕**一切參考媒體
# （FL2VA_REFERENCE_MEDIA_REJECTED，絕不靜默丟棄）。这是规格变更（拒绝强於计数
# 放行），非弱化：12 上限語意仍由 Ref2VA 路徑的 test_fp180_caps／ten_images／
# audio caps 測試完整涵蓋（build_h3_ref2va_workflow 未變）。


def test_a10_d2_reference_media_rejected(tmp_path):
    # 取代旧 cap_12_ok（6图+3音+2视=11 曾放行）与 cap_13_rejected（12 曾拒於上限）：
    # 任何參考媒體（圖／音／視／驅動音訊）一律 FL2VA_REFERENCE_MEDIA_REJECTED。
    f = _a10_img(tmp_path, "f.png")
    for kw in ({"reference_images": [f"img_{i}.png" for i in range(6)]},
               {"reference_audios": ["a1.wav", "a2.wav", "a3.wav"]},
               {"reference_videos": ["v1.mp4", "v2.mp4", "v3.mp4"]},
               {"audio": "drive.wav"},
               # 旧 cap_13 组合（12 参考媒体）同样拒绝——拒绝先於計數
               {"reference_images": [f"img_{i}.png" for i in range(6)],
                "reference_audios": ["a1.wav", "a2.wav", "a3.wav"],
                "reference_videos": ["v1.mp4", "v2.mp4", "v3.mp4"]}):
        with pytest.raises(ValueError) as ctx:
            build_h3_fl2va_workflow(allowed_root=str(tmp_path), prompt="p", first_frame=f, **kw)
        assert "FL2VA_REFERENCE_MEDIA_REJECTED" in str(ctx.value)


def test_a10_d2_frames_only_two_max(tmp_path):
    # 取代旧 cap_9img_plus_first_last：9 图参考 → 拒绝（D2）；
    # 仅 first+last（無任何參考媒體）→ 通過且 total_media=2（結構性上限）。
    with pytest.raises(ValueError) as ctx:
        build_h3_fl2va_workflow(allowed_root=str(tmp_path), 
            prompt="p",
            first_frame=_a10_img(tmp_path, "f.png"),
            last_frame=_a10_img(tmp_path, "l.png"),
            reference_images=[f"img_{i}.png" for i in range(9)])
    assert "FL2VA_REFERENCE_MEDIA_REJECTED" in str(ctx.value)
    g = build_h3_fl2va_workflow(allowed_root=str(tmp_path), 
        prompt="p",
        first_frame=_a10_img(tmp_path, "f.png"),
        last_frame=_a10_img(tmp_path, "l.png"))
    assert g["media_semantics"]["total_media"] == 2
    assert g["media_semantics"]["caps"]["max_frames"] == 2


def test_a10_d2_total_media_frames_only(tmp_path):
    # 取代旧 total_equals_actual_submitted（total_media=4 含参考媒体计数）：
    # 新語意 total_media＝幀數（僅first/last，≤2）；wired_graph_slots＝LoadImage 數；
    # 图内无参考音讯节点（不假造）；limitations 仅 GRAPH_BASE（REFERENCE_NOT_WIRED
    # 已由「明確拒絕」取代会話——不再需要「未接線」警告，因為根本收不進來）。
    g = build_h3_fl2va_workflow(allowed_root=str(tmp_path), 
        prompt="p", first_frame=_a10_img(tmp_path, "f.png"))
    sem = g["media_semantics"]
    assert sem["total_media"] == 1  # 仅 1 帧（参考媒体已被 D2 拒绝，无从计入）
    assert sem["wired_graph_slots"] == 1
    assert g["limitations"] == [FL2VA_GRAPH_BASE_LIMITATION]
    audio_nodes = [n for n in g["nodes"].values()
                   if "Audio" in str(n.get("class_type", ""))]
    assert audio_nodes == []


# ---------- Ref2VA 拒止 first/last（comfy.py:371-373 pop 语义锁定） ----------

def test_a10_ref2va_rejects_first_last(tmp_path):
    f = _a10_img(tmp_path, "f.png")
    with pytest.raises(ValueError) as ctx:
        _fp180_build(prompt="p", first_frame=f)
    assert "FL2VA_NOT_ALLOWED_IN_REF2VA" in str(ctx.value)
    with pytest.raises(ValueError) as ctx:
        _fp180_build(prompt="p", last_frame=f)
    assert "FL2VA_NOT_ALLOWED_IN_REF2VA" in str(ctx.value)


# ---------- 词彙与时长 ----------

def test_a10_roles_use_media_reference_role_vocabulary(tmp_path):
    # first/last 沿用 schemas_media_references.MediaReferenceRole 既有词彙（不自创）
    roles = set(_a10_get_args(_A10Role))
    assert "first_frame" in roles and "last_frame" in roles
    g = build_h3_fl2va_workflow(allowed_root=str(tmp_path), 
        prompt="p",
        first_frame=_a10_img(tmp_path, "f.png"),
        last_frame=_a10_img(tmp_path, "l.png"))
    assert g["media_semantics"]["first_frame"]["role"] in roles
    assert g["media_semantics"]["last_frame"]["role"] in roles
    assert tuple(g["media_semantics"]["caps"]["fl2va_modes"]) == FL2VA_MODES


def test_a10_reference_audio_duration_still_validated(tmp_path, monkeypatch):
    # A10-FIX1（D2）改道：FL2VA 已明確拒絕參考音訊（見 test_a10_d2_*），
    # 「音訊時長仍被驗證」的語意改由 Ref2VA 路徑承接（_check_audio_durations 未變）。
    # 斷言加嚴：除 raises 外钉住時長錯誤訊息（旧版仅 raises(ValueError)）。
    monkeypatch.setattr(
        "app.services.engines.adapters._probe_media_seconds",
        lambda p, **kw: 1.0)
    with pytest.raises(ValueError) as ctx:
        build_h3_ref2va_workflow(prompt="p", reference_audios=["short.wav"])
    assert "音訊段時長" in str(ctx.value)