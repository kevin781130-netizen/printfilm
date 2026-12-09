"""H3 影片實機封版驗收發現的三個缺陷的回歸測試。

1. 影片 operation_id 與圖片相同，只是計價快照的「video:0」→ 不同 TaskRun 撞 DuplicateGpuLeaseError。
2. sd-server 明確回 4xx（請求被拒、沒有工作啟動）時租約被保留成 MANUAL_RECOVERY_REQUIRED，整張 GPU 被鎖死。
3. 首幀／尾幀以 /static URL 傳給 sd-server → 400 invalid init_image（引擎只解碼記憶體中的 base64）。
"""
from __future__ import annotations

import base64
import json

import httpx
import pytest

from app.config import Settings
from app.schemas_routing import ResolvedModelRoute
from app.services import ark, local_video_provider, storage
from app.services.local_video_provider import (
    LOCAL_VIDEO_CHANNEL_ID,
    SdCppVideoAdapter,
    UpstreamRequestRejected,
    _inline_local_frame,
)
from app.services.provider_adapters import ProviderConnection, ProviderRequest


class _StopAfterRequest(Exception):
    pass


def _video_route() -> ResolvedModelRoute:
    return ResolvedModelRoute(
        capability="video", logical_model_id="local-video:sd-cpp-local", channel_id=LOCAL_VIDEO_CHANNEL_ID,
        channel_name="Local Video", base_url="http://127.0.0.1:18090/v1", api_key="", protocol="sdcpp",
        api_format="sdcpp", upstream_model="sd-cpp-local", binding_id="local-video:sd-cpp-local",
    )


@pytest.mark.asyncio
async def test_local_video_operation_id_is_scoped_per_task_run(monkeypatch):
    from app.services import provider_adapters
    from app.services.billing import context as billing_context
    from app.services.media_models import runtime as media_runtime

    seen: list[str] = []

    def capture(_connection, request):
        seen.append(request.operation_id)
        raise _StopAfterRequest

    monkeypatch.setattr(provider_adapters, "resolve_provider_request", capture)
    gateway = ark.ArkGateway(Settings(_env_file=None, local_media_mock=False, ark_api_key=""))
    for task_run_id in (21, 22, 21):
        async with billing_context.billing_scope(task_run_id):
            media_runtime.current_operation.set({"operation_id": "video:0"})
            with pytest.raises(_StopAfterRequest):
                await gateway._local_video_submit(
                    _video_route(), prompt="x", duration=3, resolution="480p", aspect_ratio="16:9",
                )
    assert seen[0] != seen[1], "不同 TaskRun 不得共用同一個 operation_id"
    assert seen[0] == seen[2], "同一 TaskRun 的重試必須維持相同 operation_id（冪等）"
    assert seen[0].endswith(":task-21")


class _FakeLease:
    lease_id = "gpu-lease-test"


class _FakeManager:
    def __init__(self):
        self.released: list[tuple[str, str]] = []

    async def acquire_lease(self, **_kwargs):
        return _FakeLease()

    async def bind_upstream_task(self, *_a, **_k):
        return None

    async def release_lease(self, lease_id, *, status, reason, **_k):
        self.released.append((status, reason))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error, released",
    [
        (UpstreamRequestRejected(400, "sd-server video provider HTTP 400: invalid"), True),
        (RuntimeError("sd-server video provider HTTP 500: boom"), False),
        (httpx.ReadTimeout("lost reply"), False),
    ],
)
async def test_submit_rejected_by_upstream_releases_lease_but_ambiguous_errors_keep_it(monkeypatch, error, released):
    """只有「上游明確拒絕」才能釋放；逾時、5xx 等無法確認工作是否已啟動的錯誤仍 fail closed 保留租約。"""
    from app.services import provider_adapters

    class _Adapter:
        async def submit(self, *_a, **_k):
            raise error

    manager = _FakeManager()
    renewed: list[str] = []

    async def fake_renew(_manager, _lease, **kwargs):
        renewed.append(kwargs["retention_reason"])

    monkeypatch.setattr(provider_adapters, "resolve_provider_request", lambda *_a, **_k: (_Adapter(), None))
    monkeypatch.setattr(ark, "get_gpu_lease_manager", lambda: manager)
    gateway = ark.ArkGateway(Settings(_env_file=None, local_media_mock=False, ark_api_key=""))
    monkeypatch.setattr(gateway, "_safe_renew_upstream_lease", fake_renew)
    with pytest.raises(type(error)):
        await gateway._local_video_submit(
            _video_route(), prompt="x", duration=3, resolution="480p", aspect_ratio="16:9", verify_readiness=False,
        )
    if released:
        assert manager.released == [("failed", "submit_rejected:HTTP400")]
        assert not renewed
    else:
        assert not manager.released
        assert renewed and renewed[0].startswith("submit_unconfirmed:")


def test_inline_local_frame_sends_base64_for_static_files_only(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "STATIC_ROOT", tmp_path)
    png = b"\x89PNG\r\n\x1a\nfake-bytes"
    (tmp_path / "frame.png").write_bytes(png)
    assert _inline_local_frame("/static/frame.png") == base64.b64encode(png).decode()
    # 不存在的檔案、路徑逃逸、非本機 URL 一律原樣傳遞，不讀取 STATIC_ROOT 之外的任何檔案
    assert _inline_local_frame("/static/missing.png") == "/static/missing.png"
    assert _inline_local_frame("/static/../secret.png") == "/static/../secret.png"
    assert _inline_local_frame("https://cdn.example.com/a.png") == "https://cdn.example.com/a.png"


def test_inline_local_frame_rejects_oversized_file(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "STATIC_ROOT", tmp_path)
    monkeypatch.setattr(local_video_provider, "_MAX_INLINE_FRAME_BYTES", 4)
    (tmp_path / "big.png").write_bytes(b"12345")
    with pytest.raises(ValueError):
        _inline_local_frame("/static/big.png")


@pytest.mark.asyncio
async def test_sdcpp_submit_inlines_first_frame_and_classifies_4xx(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "STATIC_ROOT", tmp_path)
    (tmp_path / "first.png").write_bytes(b"png-bytes")
    status = {"code": 200}
    bodies: list[dict] = []
    original = httpx.AsyncClient

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content.decode()))
        if status["code"] != 200:
            return httpx.Response(status["code"], text='{"error":"invalid generation parameters"}')
        return httpx.Response(200, json={"job_id": "j1", "status": "queued"})

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(handler), **kw))
    adapter = SdCppVideoAdapter()
    conn = ProviderConnection(provider_id="local-video", protocol="sdcpp", api_format="sdcpp",
                              base_url="http://127.0.0.1:18090/sdcpp/v1", upstream_model="sd-cpp-local", api_key="")
    req = ProviderRequest(operation_id="op", capability="video", model_id="sd-cpp-local",
                          parameters={"prompt": "p", "duration": 1, "first_frame": "/static/first.png"})
    await adapter.submit(conn, req)
    assert bodies[-1]["init_image"] == base64.b64encode(b"png-bytes").decode()

    status["code"] = 400
    with pytest.raises(UpstreamRequestRejected) as rejected:
        await adapter.submit(conn, req)
    assert rejected.value.status_code == 400 and "HTTP 400" in str(rejected.value)
    status["code"] = 408
    with pytest.raises(RuntimeError) as timeout:
        await adapter.submit(conn, req)
    assert not isinstance(timeout.value, UpstreamRequestRejected)
    status["code"] = 503
    with pytest.raises(RuntimeError) as unavailable:
        await adapter.submit(conn, req)
    assert not isinstance(unavailable.value, UpstreamRequestRejected)


def _video_lease(**over):
    from app.services.gpu_lease import GpuLease

    base = dict(lease_id="gpu-lease-v", device_id="gpu:0", task_id="video:0:task-9", operation_id="video:0:task-9",
                owner_id="agent", engine="local-video", model_id="sd-cpp-local", capability="video", pid=1,
                acquired_at=1.0, expires_at=9e9, upstream_endpoint="http://127.0.0.1:18090", state_revision=1)
    base.update(over)
    return GpuLease(**base)


def _patch_controller(monkeypatch, result):
    from app.services import engine_hooks

    async def fake(_url, **_kw):
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setenv("FILMPRINT_ENGINE_HOOK_URL", "http://127.0.0.1:9100")
    monkeypatch.setattr(engine_hooks, "query_controller_residency", fake)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "residency, released",
    [
        ({"verified": True, "status": "UNLOADED", "engine": "", "model_id": ""}, True),
        ({"verified": True, "status": "LOADED", "engine": "localai-image", "model_id": "x"}, True),
        # H3 仍常駐：不能當成終止證據，交還原本的上游輪詢
        ({"verified": True, "status": "LOADED", "engine": "local-video", "model_id": "sd-cpp-local"}, False),
        ({"verified": False, "status": "UNKNOWN", "error": "ConnectError"}, False),
        (RuntimeError("controller down"), False),
    ],
)
async def test_startup_reconcile_releases_orphan_video_lease_only_with_controller_evidence(monkeypatch, residency, released):
    class FakeManager:
        def __init__(self):
            self.released = []

        async def manual_release_lease(self, **kw):
            self.released.append(kw)

    _patch_controller(monkeypatch, residency)
    gateway = ark.ArkGateway(Settings(_env_file=None))
    manager = FakeManager()
    outcome = await gateway._reconcile_local_video_lease_by_controller(manager, _video_lease())
    if released:
        assert outcome["lease_retained"] is False and outcome["recovery_status"] == "RELEASED_VERIFIED"
        assert manager.released[0]["operator_id"] == "system:startup-recovery"
        assert manager.released[0]["termination_evidence"] is not None
    else:
        assert outcome is None and not manager.released


@pytest.mark.asyncio
async def test_video_reconcile_without_controller_configured_keeps_lease(monkeypatch):
    monkeypatch.delenv("FILMPRINT_ENGINE_HOOK_URL", raising=False)
    gateway = ark.ArkGateway(Settings(_env_file=None))
    assert await gateway._reconcile_local_video_lease_by_controller(object(), _video_lease()) is None
