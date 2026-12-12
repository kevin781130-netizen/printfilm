from __future__ import annotations

import httpx
import pytest

from app.config import Settings
from app.schemas_routing import ResolvedModelRoute
from app.services import ark, localai_image_provider, storage
from app.services.media_models import LocalAIImageStrategy


_ORIGINAL_ASYNC_CLIENT = httpx.AsyncClient


def _mock_client(monkeypatch, handler):
    def client(**kwargs):
        return _ORIGINAL_ASYNC_CLIENT(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(localai_image_provider.httpx, "AsyncClient", client)


@pytest.mark.asyncio
async def test_ark_gateway_dispatches_localai_image_route_and_delivers_file(tmp_path, monkeypatch):
    calls = []
    events = []
    from app.services.gpu_lease import GpuLeaseManager
    manager = GpuLeaseManager(state_file=tmp_path / "lease.json")
    tmp_path = tmp_path / "artifacts"
    tmp_path.mkdir()

    async def load(engine, model):
        events.append("load")

    async def unload(engine, model):
        events.append("unload")

    manager.register_engine_hooks("localai-image", on_load=load, on_release=unload)
    monkeypatch.setattr(ark, "get_gpu_lease_manager", lambda: manager)

    def respond(request):
        calls.append(str(request.url))
        if str(request.url).endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "flux.1-dev-ggml-test"}]})
        return httpx.Response(200, json={
            "data": [{"url": "http://127.0.0.1:8080/generated-images/local.png"}]
        })

    _mock_client(monkeypatch, respond)
    route = ResolvedModelRoute(
        capability="image",
        logical_model_id="localai-image:flux.1-dev-ggml-test",
        upstream_model="flux.1-dev-ggml-test",
        channel_id="localai-image",
        channel_name="LocalAI image",
        base_url="http://127.0.0.1:8080/v1",
        api_key="",
        protocol="openai",
        api_format="openai",
    )
    strategy = LocalAIImageStrategy("flux.1-dev-ggml-test")
    normalized = strategy.normalize_and_validate({
        "prompt": "a cinematic character portrait",
        "size": "1024x1024",
        "aspect_ratio": "1:1",
    })
    monkeypatch.setattr(
        ark,
        "execution_params",
        lambda *_args, **_kwargs: (strategy, normalized, route),
    )
    monkeypatch.setattr(storage, "project_dir", lambda _project_id: tmp_path)

    import io
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (4, 4), "#112233").save(buf, format="PNG")
    valid_png = buf.getvalue()

    async def download(url, dest, headers=None):
        assert url == "http://127.0.0.1:8080/generated-images/local.png"
        assert headers is None
        events.append("download")
        dest.write_bytes(valid_png)

    monkeypatch.setattr(storage, "download_to", download)
    monkeypatch.setattr(storage, "publish_local", lambda _path, sync=True: "/media/localai-image.png")

    gateway = ark.ArkGateway(Settings(_env_file=None, local_media_mock=False, gpu_unload_on_success=True, ark_api_key="must-not-leak"))
    result = await gateway._seedream_once(
        "a cinematic character portrait",
        [],
        project_id=7,
        shot_no=1,
        size="1K",
        model="localai-image:flux.1-dev-ggml-test",
        aspect_ratio="1:1",
    )

    assert events == ["load", "download", "unload"]
    assert calls == [
        "http://127.0.0.1:8080/v1/models",
        "http://127.0.0.1:8080/v1/images/generations",
    ]
    assert result.local_url == "/media/localai-image.png"
    assert result.remote_url == "http://127.0.0.1:8080/generated-images/local.png"
    assert result.upstream_cost_fen == 0
    assert result.raw_usage["artifact_width"] == 4
    assert result.raw_usage["artifact_height"] == 4
    assert len(result.raw_usage["artifact_sha256"]) == 64
    assert len(list(tmp_path.iterdir())) == 1
    assert next(tmp_path.iterdir()).read_bytes() == valid_png

    async def broken_download(*args, **kwargs):
        events.append("failed download")
        raise OSError("interrupted download")

    monkeypatch.setattr(storage, "download_to", broken_download)
    with pytest.raises(OSError, match="interrupted download"):
        await gateway._localai_image_once(route, {"prompt": "test", "size": "512x512"}, project_id=7, shot_no=2)
    assert events[-3:] == ["load", "failed download", "unload"]
    assert manager.active_lease("gpu:0") is None


@pytest.mark.asyncio
async def test_p2_03_image_pipeline_rejects_corrupt_artifact_missing_model_and_unreachable(
    tmp_path, monkeypatch
):
    """P2-03: missing model blocks dispatch, unreachable fails clearly, corrupt artifact is rejected & deleted."""
    from app.services.gpu_lease import GpuLeaseManager

    manager = GpuLeaseManager(state_file=tmp_path / "gpu.json")
    monkeypatch.setattr("app.services.ark.get_gpu_lease_manager", lambda: manager)
    monkeypatch.setattr(storage, "project_dir", lambda _project_id: tmp_path)

    route = ResolvedModelRoute(
        capability="image",
        logical_model_id="localai-image:flux-dev",
        upstream_model="flux-dev",
        channel_id="localai-image",
        channel_name="LocalAI image",
        base_url="http://127.0.0.1:8080/v1",
        api_key="",
        protocol="openai",
        api_format="openai",
    )
    gateway = ark.ArkGateway(Settings(_env_file=None, local_media_mock=False))

    # 1) Missing model in /v1/models -> blocks dispatch before POST /images/generations and never holds lease.
    dispatched = []

    def missing_model_handler(request):
        dispatched.append(str(request.url))
        if str(request.url).endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "text-only-llm"}]})
        return httpx.Response(200, json={"data": []})

    _mock_client(monkeypatch, missing_model_handler)
    # Default verify_readiness=True blocks formal dispatch without explicit flag!
    with pytest.raises(RuntimeError, match="MODEL_NOT_READY"):
        await gateway._localai_image_once(
            route, {"prompt": "test", "size": "512x512"}, project_id=7, shot_no=1
        )
    assert dispatched == ["http://127.0.0.1:8080/v1/models"]
    assert manager.active_lease("gpu:0") is None

    # 2) Unreachable provider -> reports MODEL_NOT_READY / LOCAL_PROVIDER_UNREACHABLE and produces no artifact.
    _mock_client(monkeypatch, lambda _req: (_ for _ in ()).throw(httpx.ConnectError("down")))
    with pytest.raises(RuntimeError, match="LOCAL_PROVIDER_UNREACHABLE"):
        await gateway._localai_image_once(
            route, {"prompt": "test", "size": "512x512"}, project_id=7, shot_no=1
        )
    assert manager.active_lease("gpu:0") is None

    # 3) Corrupt artifact bytes (HTML error page disguised as PNG) -> rejected and file cleaned up!
    import base64

    corrupt_b64 = base64.b64encode(b"<html>502 Bad Gateway</html>").decode("ascii")

    def corrupt_handler(req):
        if str(req.url).endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "flux-dev"}]})
        return httpx.Response(200, json={"data": [{"b64_json": corrupt_b64}]})

    _mock_client(monkeypatch, corrupt_handler)
    with pytest.raises(RuntimeError, match="CORRUPT_IMAGE_ARTIFACT"):
        await gateway._localai_image_once(
            route, {"prompt": "test", "size": "512x512"}, project_id=7, shot_no=2
        )
    assert list(tmp_path.glob("shot_002_*")) == []
    assert manager.active_lease("gpu:0") is None


def _localai_route():
    return ResolvedModelRoute(
        capability="image", logical_model_id="localai-image:minimax-h3-image",
        upstream_model="minimax-h3-image", channel_id="localai-image", channel_name="LocalAI image",
        base_url="http://127.0.0.1:8188", api_key="", protocol="comfyui", api_format="comfyui",
    )


@pytest.mark.asyncio
async def test_gen_image_without_cloud_key_still_dispatches_local_route_not_mock(monkeypatch):
    """沒有雲端 Key 時 ark.mock 為真；已選的本機圖片路由仍須走真實引擎，不可被 mock 攔截（S7 實機發現）。"""
    gateway = ark.ArkGateway(Settings(_env_file=None, local_media_mock=False, ark_mock=False, ark_api_key=""))
    assert gateway.mock is True
    sentinel = object()
    seen = {}

    async def fake_once(prompt, *args, **kwargs):
        seen["prompt"] = prompt
        return sentinel

    monkeypatch.setattr(gateway, "_resolve_ark_route", lambda _cap, _model: _localai_route())
    monkeypatch.setattr(gateway, "_seedream_once", fake_once)
    monkeypatch.setattr(gateway, "_write_mock_image", lambda *_a, **_k: pytest.fail("本機路由不得寫 mock 圖"))
    result = await gateway.gen_image("雨夜的老城區巷弄", model="localai-image:minimax-h3-image")
    assert result is sentinel and "雨夜" in seen["prompt"]


@pytest.mark.asyncio
async def test_gen_image_without_cloud_key_keeps_mock_for_cloud_route(monkeypatch):
    """沒有雲端 Key 且路由不是本機時，仍維持原本 mock 行為。"""
    gateway = ark.ArkGateway(Settings(_env_file=None, local_media_mock=False, ark_mock=False, ark_api_key=""))
    cloud = _localai_route().model_copy(update={"channel_id": "tokenfree"})
    monkeypatch.setattr(gateway, "_resolve_ark_route", lambda _cap, _model: cloud)
    monkeypatch.setattr(gateway, "_write_mock_image", lambda *_a, **_k: "/static/mock/image_x.svg")
    monkeypatch.setattr(storage, "publish_local", lambda path, sync=True: str(path))

    async def no_cloud(*_a, **_k):
        pytest.fail("mock 模式不得呼叫雲端")

    monkeypatch.setattr(gateway, "_seedream_once", no_cloud)
    result = await gateway.gen_image("a prompt", model="seedream-5.0")
    assert result.local_url.endswith("image_x.svg")


class _StopAfterRequest(Exception):
    pass


@pytest.mark.asyncio
async def test_localai_operation_id_is_scoped_per_task_run(monkeypatch):
    """計價快照的 operation_id 固定為 image:0；ComfyUI 冪等鍵必須再以 TaskRun 範圍化（S7 實機：第二個任務 IDEMPOTENCY_CONFLICT）。"""
    from app.services import provider_adapters
    from app.services.billing import context as billing_context
    from app.services.media_models import runtime as media_runtime

    seen: list[str] = []

    def capture(_connection, request):
        seen.append(request.operation_id)
        assert request.idempotency_key == request.operation_id
        raise _StopAfterRequest

    monkeypatch.setattr(provider_adapters, "resolve_provider_request", capture)
    gateway = ark.ArkGateway(Settings(_env_file=None, local_media_mock=False, ark_api_key=""))
    for task_run_id in (11, 12, 11):
        async with billing_context.billing_scope(task_run_id):
            media_runtime.current_operation.set({"operation_id": "image:0"})
            with pytest.raises(_StopAfterRequest):
                await gateway._localai_image_once(_localai_route(), {"prompt": "x", "size": "1024x1024"}, project_id=None, shot_no=None)
    assert seen[0] != seen[1], "不同 TaskRun 不得共用同一個 operation_id"
    assert seen[0] == seen[2], "同一 TaskRun 的重試必須維持相同 operation_id（冪等）"
    assert seen[0].endswith(":task-11")


@pytest.mark.asyncio
async def test_localai_image_waits_for_gpu_lease_per_setting_not_hardcoded_30s(monkeypatch):
    """單 GPU 上連續送出多個本機圖片任務：租約等待必須採設定值，不得被預設 30 秒逼到 GPU_LEASE_TIMEOUT（S7 實機）。"""
    from app.services import provider_adapters

    captured: dict = {}

    class FakeManager:
        async def acquire_lease(self, **kwargs):
            captured.update(kwargs)
            raise _StopAfterRequest

    monkeypatch.setattr(provider_adapters, "resolve_provider_request", lambda *_a, **_k: (object(), None))
    monkeypatch.setattr(ark, "get_gpu_lease_manager", lambda: FakeManager())
    gateway = ark.ArkGateway(Settings(_env_file=None, local_media_mock=False, ark_api_key="", local_gpu_lease_wait_sec=123.0))
    with pytest.raises(_StopAfterRequest):
        await gateway._localai_image_once(_localai_route(), {"prompt": "x", "size": "1024x1024"}, project_id=None, shot_no=None)
    assert captured["wait_timeout_sec"] == 123.0
    assert Settings(_env_file=None).local_gpu_lease_wait_sec == 240.0


def _text_route(base_url: str, api_key: str = ""):
    return ResolvedModelRoute(
        capability="text", logical_model_id="lmstudio-local:qwen9b", upstream_model="qwen9b",
        channel_id="lmstudio-local", channel_name="LM Studio", base_url=base_url, api_key=api_key,
        protocol="openai", api_format="openai",
    )


@pytest.mark.parametrize("route,ark_mock,expected", [
    (_text_route("http://127.0.0.1:1234/v1"), False, False),            # 本機 LM Studio：沒有雲端 Key 也走真實文字
    (_text_route("https://cloud.example/v1", "sk-x"), False, False),     # 渠道自帶 Key
    (_text_route("https://cloud.example/v1"), False, True),              # 遠端且無 Key：維持 mock
    (None, False, True),                                                 # 沒有文字路由：維持 mock
    (_text_route("http://127.0.0.1:1234/v1"), True, True),               # ARK_MOCK 一律優先
])
def test_text_mock_follows_routed_text_channel(monkeypatch, route, ark_mock, expected):
    gateway = ark.ArkGateway(Settings(_env_file=None, local_media_mock=False, ark_mock=ark_mock, ark_api_key=""))
    monkeypatch.setattr(ark, "resolve_logical_model_id", lambda *_a, **_k: "lmstudio-local:qwen9b")
    monkeypatch.setattr(ark, "resolve_logical_model", lambda *_a, **_k: route)
    assert gateway.text_mock is expected


# ---- 重啟後孤兒 ComfyUI 圖片租約恢復（S7 實機：重啟後租約卡住 GPU，後續任務 240 秒逾時失敗）----

def _image_lease(**over):
    """使用真實 GpuLease（測試替身曾漏掉真實物件沒有的屬性，S7 實機才暴露）。"""
    from app.services.gpu_lease import GpuLease
    base = dict(lease_id="gpu-lease-x", device_id="gpu:0", task_id="image:0:task-9", operation_id="image:0:task-9", owner_id="agent",
                engine="localai-image", model_id="minimax-h3-image", capability="image", pid=1, acquired_at=1.0, expires_at=9e9,
                upstream_endpoint="http://127.0.0.1:8188", upstream_protocol="comfyui", upstream_api_format="comfyui", state_revision=1)
    base.update(over)
    return GpuLease(**base)


def _patch_controller(monkeypatch, result):
    from app.services import engine_hooks

    async def fake(_url, **_kw):
        return result

    monkeypatch.setenv("FILMPRINT_ENGINE_HOOK_URL", "http://127.0.0.1:9100")
    monkeypatch.setattr(engine_hooks, "query_controller_residency", fake)


@pytest.mark.asyncio
@pytest.mark.parametrize("residency", [
    {"verified": True, "status": "UNLOADED", "engine": "", "model_id": ""},
    {"verified": True, "status": "LOADED", "engine": "local-video", "model_id": "sd-cpp-local"},
])
async def test_image_lease_termination_is_verified_by_controller_when_comfyui_not_resident(monkeypatch, residency):
    _patch_controller(monkeypatch, residency)
    gateway = ark.ArkGateway(Settings(_env_file=None))
    evidence = await gateway.verify_engine_termination(_image_lease())
    assert evidence.upstream_status == "cancelled" and evidence.source == "engine_verifier:controller_status"


@pytest.mark.asyncio
async def test_image_lease_termination_fails_closed_without_independent_evidence(monkeypatch):
    from app.services.gpu_lease import GpuLeaseError
    gateway = ark.ArkGateway(Settings(_env_file=None))
    monkeypatch.delenv("FILMPRINT_ENGINE_HOOK_URL", raising=False)
    with pytest.raises(GpuLeaseError, match="not configured"):
        await gateway.verify_engine_termination(_image_lease())
    _patch_controller(monkeypatch, {"verified": False, "status": "UNKNOWN", "error": "ConnectError"})
    with pytest.raises(GpuLeaseError, match="residency is unavailable"):
        await gateway.verify_engine_termination(_image_lease())


@pytest.mark.asyncio
@pytest.mark.parametrize("observed,ok", [("running", False), ("unknown", False), ("succeeded", True), ("failed", True)])
async def test_image_lease_with_resident_comfyui_requires_terminal_provider_status(monkeypatch, observed, ok):
    from app.services import provider_adapters
    from app.services.gpu_lease import GpuLeaseError
    _patch_controller(monkeypatch, {"verified": True, "status": "LOADED", "engine": "localai-image", "model_id": "minimax-h3-image"})

    class FakeAdapter:
        adapter_id = "fake.comfyui"

        async def poll(self, _connection, _task_id):
            from types import SimpleNamespace
            return SimpleNamespace(status=observed)

    monkeypatch.setattr(provider_adapters, "resolve_provider_adapter", lambda *_a, **_k: FakeAdapter())
    gateway = ark.ArkGateway(Settings(_env_file=None))
    if ok:
        assert (await gateway.verify_engine_termination(_image_lease())).upstream_status == observed
    else:
        with pytest.raises(GpuLeaseError, match="did not confirm terminal"):
            await gateway.verify_engine_termination(_image_lease())


@pytest.mark.asyncio
async def test_startup_reconcile_releases_verified_orphan_image_lease_and_keeps_unverified(monkeypatch):
    class FakeManager:
        def __init__(self):
            self.released = []

        async def manual_release_lease(self, **kw):
            self.released.append(kw)
            return {"ok": True}

    gateway = ark.ArkGateway(Settings(_env_file=None))
    manager = FakeManager()
    _patch_controller(monkeypatch, {"verified": True, "status": "UNLOADED", "engine": "", "model_id": ""})
    outcome = await gateway._reconcile_local_image_lease(manager, _image_lease())
    assert outcome["lease_retained"] is False and outcome["recovery_status"] == "RELEASED_VERIFIED"
    assert manager.released[0]["operator_id"] == "system:startup-recovery" and manager.released[0]["termination_evidence"] is not None
    _patch_controller(monkeypatch, {"verified": False, "status": "UNKNOWN", "error": "ConnectError"})
    manager2 = FakeManager()
    outcome = await gateway._reconcile_local_image_lease(manager2, _image_lease())
    assert outcome["lease_retained"] is True and not manager2.released
