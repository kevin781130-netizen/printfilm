"""Tests for UNI-03B local video adapter, strategy, model-pack adapter, and ArkGateway dispatch."""
from __future__ import annotations

import json

import httpx
import pytest

from app.config import Settings
from app.schemas_routing import ResolvedModelRoute, SystemChannelAdvancedConfig, SystemModelChannel
from app.services.ark import ArkGateway
from app.services.gpu_lease import GpuLeaseManager
from app.services.local_video_provider import (
    LOCAL_VIDEO_CHANNEL_ID,
    LOCAL_VIDEO_TASK_PREFIX,
    OpenAICompatibleVideoAdapter,
    register_openai_video_adapter,
)
from app.services.media_models import (
    MediaAdapterRequiredError,
    create_strategy_for_pack,
    get_strategy,
)
from app.services.model_routing_config import synchronize_logical_models_with_channels
from app.services.provider_adapters import ProviderConnection, ProviderRequest


def _video_connection() -> ProviderConnection:
    return ProviderConnection(
        provider_id=LOCAL_VIDEO_CHANNEL_ID,
        protocol="openai",
        api_format="openai",
        base_url="http://127.0.0.1:8090/v1",
        upstream_model="wan2.1-t2v",
        api_key="",
    )


def test_local_video_model_pack_adapter_and_fail_closed_unknown_architecture():
    manifest = {
        "schema_version": 1,
        "id": "wan2.1-i2v-local",
        "architecture": "local.video.diffusers",
        "capabilities": ["video"],
    }
    strategy = create_strategy_for_pack(manifest, capability="video")
    desc = strategy.describe()
    assert desc["capability"] == "video"
    assert desc["supports_audio"] is False
    assert desc["reference_limits"]["videos"] == 0
    assert desc["reference_limits"]["audios"] == 0

    unknown_manifest = {
        "schema_version": 1,
        "id": "mystery-video",
        "architecture": "unknown.untrusted.video",
        "capabilities": ["video"],
    }
    with pytest.raises(MediaAdapterRequiredError, match="ADAPTER_REQUIRED"):
        create_strategy_for_pack(unknown_manifest, capability="video")


def test_channel_sync_registers_local_video_strategy(monkeypatch):
    from app.services.media_models import registry as reg

    monkeypatch.setattr(reg._DEFAULT_REGISTRY, "_strategies", dict(reg._DEFAULT_REGISTRY._strategies))
    channel = SystemModelChannel(
        id=LOCAL_VIDEO_CHANNEL_ID,
        name="Local Video",
        base_url="http://127.0.0.1:8090/v1",
        protocol="openai",
        models=["wan2.1-t2v"],
        enabled=True,
        advanced_config=SystemChannelAdvancedConfig(supported_capabilities=["video"]),
    )
    logical = synchronize_logical_models_with_channels([], [channel])
    assert len(logical) == 1
    assert logical[0].id == "local-video:wan2.1-t2v"
    assert logical[0].capability == "video"
    assert logical[0].strategy_id == "wan2.1-t2v"
    strategy = get_strategy("wan2.1-t2v")
    assert strategy.capability == "video"


async def test_local_video_adapter_submit_poll_cancel_and_deliver(monkeypatch):
    adapter = register_openai_video_adapter()
    conn = _video_connection()
    calls: list[tuple[str, str, dict]] = []
    original_client = httpx.AsyncClient

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode()) if request.content else {}
        calls.append((request.method, str(request.url), body))
        if request.method == "POST" and str(request.url).endswith("/videos/generations"):
            return httpx.Response(200, json={"id": "vid-job-001", "status": "queued"})
        if request.method == "GET" and str(request.url).endswith("/videos/generations/vid-job-001"):
            return httpx.Response(
                200,
                json={
                    "id": "vid-job-001",
                    "status": "succeeded",
                    "video_url": "/outputs/vid-job-001.mp4",
                    "last_frame_url": "/outputs/vid-job-001-last.jpg",
                },
            )
        if request.method == "POST" and str(request.url).endswith("/videos/generations/vid-job-001/cancel"):
            return httpx.Response(200, json={"id": "vid-job-001", "status": "cancelled"})
        return httpx.Response(404, text="not found")

    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kwargs: original_client(transport=httpx.MockTransport(handler), **kwargs)
    )

    req = ProviderRequest(
        operation_id="op-vid-1",
        capability="video",
        model_id="wan2.1-t2v",
        idempotency_key="idem-vid-1",
        parameters={"prompt": "cinematic neon rain", "duration": 5, "resolution": "480p", "aspect_ratio": "16:9"},
    )
    sub = await adapter.submit(conn, req)
    assert sub.status == "queued"
    assert sub.provider_task_id == "vid-job-001"

    polled = await adapter.poll(conn, "vid-job-001")
    assert polled.status == "succeeded"
    delivery = await adapter.deliver(conn, polled)
    assert delivery.assets[0].uri == "http://127.0.0.1:8090/outputs/vid-job-001.mp4"
    assert delivery.assets[0].media_type == "video/mp4"
    assert delivery.assets[1].role == "last_frame"

    cancelled = await adapter.cancel(conn, "vid-job-001")
    assert cancelled.status == "cancelled"


async def test_ark_gateway_local_video_dispatch_holds_and_releases_gpu_lease(tmp_path, monkeypatch):
    from app.services.media_models import registry as reg

    monkeypatch.setattr(reg._DEFAULT_REGISTRY, "_strategies", dict(reg._DEFAULT_REGISTRY._strategies))
    manager = GpuLeaseManager(state_file=tmp_path / "gpu.json")
    monkeypatch.setattr("app.services.ark.get_gpu_lease_manager", lambda: manager)

    route = ResolvedModelRoute(
        capability="video",
        logical_model_id="local-video:wan2.1-t2v",
        channel_id=LOCAL_VIDEO_CHANNEL_ID,
        channel_name="Local Video",
        base_url="http://127.0.0.1:8090/v1",
        api_key="",
        protocol="openai",
        api_format="openai",
        upstream_model="wan2.1-t2v",
        binding_id="local-video:wan2.1-t2v",
    )
    channel = SystemModelChannel(
        id=LOCAL_VIDEO_CHANNEL_ID,
        name="Local Video",
        base_url="http://127.0.0.1:8090/v1",
        protocol="openai",
        models=["wan2.1-t2v"],
        enabled=True,
        advanced_config=SystemChannelAdvancedConfig(supported_capabilities=["video"]),
    )
    synchronize_logical_models_with_channels([], [channel])

    original_client = httpx.AsyncClient
    monkeypatch.setattr("app.services.local_video_sync_results.default_root", lambda: tmp_path / "results")
    monkeypatch.setattr("app.services.local_video_sync_results._media_root", lambda: tmp_path / "assets")
    poll_count = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and str(request.url).endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "wan2.1-t2v"}]})
        if request.method == "POST" and str(request.url).endswith("/videos/generations"):
            return httpx.Response(200, json={"id": "local-job-42", "status": "running"})
        if request.method == "GET" and str(request.url).endswith("/out.mp4"):
            assert manager.lease_for_task(task_id) is not None
            return httpx.Response(200, content=b"local-video")
        if request.method == "GET" and str(request.url).endswith("/videos/generations/local-job-42"):
            poll_count["n"] += 1
            if poll_count["n"] == 1:
                return httpx.Response(200, json={"id": "local-job-42", "status": "running"})
            return httpx.Response(
                200,
                json={"id": "local-job-42", "status": "succeeded", "video_url": "http://127.0.0.1:8090/out.mp4"},
            )
        return httpx.Response(404)

    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kwargs: original_client(transport=httpx.MockTransport(handler), **kwargs)
    )

    gateway = ArkGateway(settings=Settings(_env_file=None, ark_mock=False))
    monkeypatch.setattr(gateway, "_resolve_ark_route", lambda cap, model=None: route)
    monkeypatch.setattr(gateway, "_poll_route", lambda: route)

    task_id = await gateway.gen_video_i2v(
        "http://127.0.0.1:8000/static/frame.png",
        "slow dolly in",
        5,
        resolution="480p",
        ratio="16:9",
        model="wan2.1-t2v",
    )
    assert task_id == f"{LOCAL_VIDEO_TASK_PREFIX}local-job-42"
    assert manager.lease_for_task(task_id) is not None

    # First poll: still running, lease remains held
    first = await gateway.fetch_task_once(task_id)
    assert first.status == "running"
    assert manager.lease_for_task(task_id) is not None

    # Second poll: succeeded, lease automatically released and zero cloud cost
    second = await gateway.fetch_task_once(task_id)
    assert second.status == "succeeded"
    assert second.url == "http://127.0.0.1:8090/out.mp4"
    assert second.upstream_cost_fen == 0
    assert manager.lease_for_task(task_id) is None
    assert manager.active_lease("gpu:0") is None


async def test_local_video_probe_distinguishes_available_unavailable_and_external_blocked(monkeypatch):
    adapter = OpenAICompatibleVideoAdapter()
    conn = _video_connection()
    original = httpx.AsyncClient

    # 1) Model missing from /v1/models -> UNAVAILABLE, effective_capabilities empty.
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: original(
            transport=httpx.MockTransport(
                lambda req: httpx.Response(200, json={"data": [{"id": "some-other-model"}]})
            ),
            **kwargs,
        ),
    )
    res_missing = await adapter.probe(conn)
    assert res_missing.reachable is True
    assert res_missing.model_found is False
    assert res_missing.readiness_state == "UNAVAILABLE"
    assert res_missing.error_code == "MODEL_NOT_FOUND"
    assert adapter.effective_capabilities(conn, conn.upstream_model, res_missing).supported_capabilities == frozenset()

    # 2) Model listed -> AVAILABLE (not READY until smoke test).
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: original(
            transport=httpx.MockTransport(
                lambda req: httpx.Response(200, json={"data": [{"id": "wan2.1-t2v"}]})
            ),
            **kwargs,
        ),
    )
    res_ok = await adapter.probe(conn)
    assert res_ok.model_found is True
    assert res_ok.readiness_state == "AVAILABLE"
    assert "video" in adapter.effective_capabilities(conn, conn.upstream_model, res_ok).supported_capabilities

    # 3) Connection refused -> EXTERNAL_BLOCKED.
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: original(
            transport=httpx.MockTransport(
                lambda req: (_ for _ in ()).throw(httpx.ConnectError("refused"))
            ),
            **kwargs,
        ),
    )
    res_down = await adapter.probe(conn)
    assert res_down.reachable is False
    assert res_down.readiness_state == "EXTERNAL_BLOCKED"


async def test_sdcpp_video_adapter_contract_submit_poll_cancel_deliver_and_fail_closed(monkeypatch):
    """Verify sd-server (/sdcpp/v1/vid_gen, /sdcpp/v1/jobs/{id}) contract translation & fail-closed semantics."""
    from app.services.local_video_provider import SdCppVideoAdapter, register_sdcpp_video_adapter
    from app.services.provider_adapters import resolve_provider_adapter

    adapter = register_sdcpp_video_adapter()
    assert isinstance(adapter, SdCppVideoAdapter)
    assert resolve_provider_adapter("sdcpp", "sdcpp", "video") is adapter

    conn = ProviderConnection(
        provider_id="local-video",
        protocol="sdcpp",
        api_format="sdcpp",
        base_url="http://127.0.0.1:8090/sdcpp/v1",
        upstream_model="sd-cpp-local",
        api_key="",
    )
    calls: list[tuple[str, str, dict]] = []
    original = httpx.AsyncClient

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode()) if request.content else {}
        calls.append((request.method, str(request.url), body))
        if request.method == "GET" and str(request.url) == "http://127.0.0.1:8090/v1/models":
            return httpx.Response(200, json={"data": [{"id": "sd-cpp-local"}]})
        if request.method == "POST" and str(request.url) == "http://127.0.0.1:8090/sdcpp/v1/vid_gen":
            assert body["width"] == 832 and body["height"] == 480
            assert body["video_frames"] == 80 and body["fps"] == 16
            assert body["init_image"] == "http://127.0.0.1:8000/static/frame.png"
            return httpx.Response(200, json={"job_id": "sdcpp-job-9", "status": "queued"})
        if request.method == "GET" and str(request.url) == "http://127.0.0.1:8090/sdcpp/v1/jobs/sdcpp-job-9":
            return httpx.Response(
                200,
                json={
                    "job_id": "sdcpp-job-9",
                    "status": "completed",
                    "result": {"video_url": "/outputs/sdcpp-job-9.mp4"},
                },
            )
        if request.method == "POST" and str(request.url) == "http://127.0.0.1:8090/sdcpp/v1/jobs/sdcpp-job-9/cancel":
            # Simulate sd-server not implementing cancel -> MUST fail-closed as unknown!
            return httpx.Response(404, text="cancel unsupported")
        return httpx.Response(404, text="not found")

    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs)
    )

    probe = await adapter.probe(conn)
    assert probe.reachable is True
    assert probe.model_found is True
    assert probe.readiness_state == "AVAILABLE"

    # Negative model identity check: requesting arbitrary model against sd-cpp-local must fail probe.
    wrong_conn = ProviderConnection(
        provider_id="local-video",
        protocol="sdcpp",
        api_format="sdcpp",
        base_url="http://127.0.0.1:8090/sdcpp/v1",
        upstream_model="minimax-h3-unverified",
        api_key="",
    )
    wrong_probe = await adapter.probe(wrong_conn)
    assert wrong_probe.model_found is False
    assert wrong_probe.readiness_state == "UNAVAILABLE"

    req = ProviderRequest(
        operation_id="op-sdcpp-1",
        capability="video",
        model_id="sd-cpp-local",
        parameters={
            "prompt": "ocean waves at dusk",
            "duration": 5,
            "resolution": "480p",
            "aspect_ratio": "16:9",
            "first_frame": "http://127.0.0.1:8000/static/frame.png",
        },
    )
    sub = await adapter.submit(conn, req)
    assert sub.status == "queued"
    assert sub.provider_task_id == "sdcpp-job-9"

    polled = await adapter.poll(conn, "sdcpp-job-9")
    assert polled.status == "succeeded"
    delivery = await adapter.deliver(conn, polled)
    assert delivery.assets[0].uri == "http://127.0.0.1:8090/outputs/sdcpp-job-9.mp4"

    cancel_res = await adapter.cancel(conn, "sdcpp-job-9")
    assert cancel_res.status == "unknown"


async def test_f2_formal_local_video_dispatch_blocks_missing_model_and_unreachable(tmp_path, monkeypatch):
    """F-2: Formal gen_video_i2v local video dispatch enforces model readiness before submit and never leaks GPU lease."""
    from app.services.media_models import registry as reg

    monkeypatch.setattr(reg._DEFAULT_REGISTRY, "_strategies", dict(reg._DEFAULT_REGISTRY._strategies))
    manager = GpuLeaseManager(state_file=tmp_path / "gpu_f2.json")
    monkeypatch.setattr("app.services.ark.get_gpu_lease_manager", lambda: manager)

    route = ResolvedModelRoute(
        capability="video",
        logical_model_id="local-video:wan2.1-t2v",
        channel_id=LOCAL_VIDEO_CHANNEL_ID,
        channel_name="Local Video",
        base_url="http://127.0.0.1:8090/v1",
        api_key="",
        protocol="openai",
        api_format="openai",
        upstream_model="wan2.1-t2v",
        binding_id="local-video:wan2.1-t2v",
    )
    synchronize_logical_models_with_channels(
        [],
        [
            SystemModelChannel(
                id=LOCAL_VIDEO_CHANNEL_ID,
                name="Local Video",
                base_url="http://127.0.0.1:8090/v1",
                protocol="openai",
                models=["wan2.1-t2v"],
                enabled=True,
                advanced_config=SystemChannelAdvancedConfig(supported_capabilities=["video"]),
            )
        ],
    )
    gateway = ArkGateway(settings=Settings(_env_file=None, ark_mock=False))
    monkeypatch.setattr(gateway, "_resolve_ark_route", lambda cap, model=None: route)
    monkeypatch.setattr(gateway, "_poll_route", lambda: route)

    called_urls: list[str] = []
    original = httpx.AsyncClient

    def missing_handler(req: httpx.Request) -> httpx.Response:
        called_urls.append(str(req.url))
        if str(req.url).endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "different-model"}]})
        return httpx.Response(200, json={"id": "should-not-run", "status": "running"})

    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **kwargs: original(transport=httpx.MockTransport(missing_handler), **kwargs)
    )
    with pytest.raises(RuntimeError, match="MODEL_NOT_READY"):
        await gateway.gen_video_i2v(
            "http://127.0.0.1:8000/static/frame.png",
            "slow zoom",
            5,
            resolution="480p",
            ratio="16:9",
            model="wan2.1-t2v",
        )
    assert called_urls == ["http://127.0.0.1:8090/v1/models"]
    assert manager.active_lease("gpu:0") is None

    # Unreachable video engine also fails closed with MODEL_NOT_READY and zero leaked lease.
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: original(
            transport=httpx.MockTransport(lambda _r: (_ for _ in ()).throw(httpx.ConnectError("offline"))),
            **kwargs,
        ),
    )
    with pytest.raises(RuntimeError, match="MODEL_NOT_READY"):
        await gateway.gen_video_i2v(
            "http://127.0.0.1:8000/static/frame.png",
            "slow zoom",
            5,
            resolution="480p",
            ratio="16:9",
            model="wan2.1-t2v",
        )
    assert manager.active_lease("gpu:0") is None
