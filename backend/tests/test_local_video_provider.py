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
    poll_count = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and str(request.url).endswith("/videos/generations"):
            return httpx.Response(200, json={"id": "local-job-42", "status": "running"})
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
