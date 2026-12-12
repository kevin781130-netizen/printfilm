"""P2-01 controlled upstream tests for video task lifecycle and GPU lease safety (Tests A-H)."""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import httpx
import pytest

from app.config import Settings
from app.schemas_routing import ResolvedModelRoute, SystemChannelAdvancedConfig, SystemModelChannel
from app.services.ark import ArkGateway
from app.services.local_video_sync_results import transfer
from app.services.gpu_lease import GpuLeaseManager, GpuLeaseTimeoutError
from app.services.local_video_provider import (
    LOCAL_VIDEO_CHANNEL_ID,
    LOCAL_VIDEO_TASK_PREFIX,
    VideoTaskState,
)
from app.services.model_routing_config import synchronize_logical_models_with_channels

_ENDPOINT = "http://127.0.0.1:8090/v1"
_MODEL = "wan2.1-t2v"


class ControlledUpstreamVideoServer:
    """Deterministic HTTP handler simulating an OpenAI-compatible local video engine."""

    def __init__(self) -> None:
        self.tasks: dict[str, dict[str, Any]] = {}
        self.next_id = 1
        self.poll_behavior: Any = None
        self.cancel_behavior: Any = None
        self.requests: list[tuple[str, str]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.requests.append((request.method, url))
        if request.method == "GET" and url.endswith((".mp4", ".jpg")):
            return httpx.Response(200, content=url.encode())
        if request.method == "GET" and url.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": _MODEL}]})
        if request.method == "POST" and url.endswith("/videos/generations"):
            raw_id = f"job-{self.next_id}"
            self.next_id += 1
            self.tasks[raw_id] = {"id": raw_id, "status": "running"}
            return httpx.Response(200, json=dict(self.tasks[raw_id]))

        if request.method == "POST" and url.endswith("/cancel"):
            raw_id = url.rsplit("/", 2)[1]
            if callable(self.cancel_behavior):
                outcome = self.cancel_behavior(raw_id, self.tasks.get(raw_id))
                if isinstance(outcome, Exception):
                    raise outcome
                return outcome
            task = self.tasks.get(raw_id)
            if task is None:
                return httpx.Response(404, text="not found")
            task["status"] = "cancelled"
            return httpx.Response(200, json=dict(task))

        if request.method == "GET" and "/videos/generations/" in url:
            raw_id = url.rsplit("/", 1)[1]
            if callable(self.poll_behavior):
                outcome = self.poll_behavior(raw_id, self.tasks.get(raw_id))
                if isinstance(outcome, Exception):
                    raise outcome
                return outcome
            task = self.tasks.get(raw_id)
            if task is None:
                return httpx.Response(404, text="not found")
            return httpx.Response(200, json=dict(task))

        return httpx.Response(404, text="unknown route")


def _setup_gateway(
    tmp_path,
    monkeypatch,
    server: ControlledUpstreamVideoServer,
    *,
    poll_timeout: float = 0.15,
    poll_interval: float = 0.02,
    default_ttl_sec: float = 60.0,
) -> tuple[ArkGateway, GpuLeaseManager, ResolvedModelRoute]:
    from app.services.media_models import registry as reg

    monkeypatch.setattr(reg._DEFAULT_REGISTRY, "_strategies", dict(reg._DEFAULT_REGISTRY._strategies))
    monkeypatch.setattr("app.services.local_video_sync_results.default_root", lambda: tmp_path / "sync")
    monkeypatch.setattr("app.services.local_video_sync_results._media_root", lambda: tmp_path / "assets")
    state_file = tmp_path / "gpu_leases.json"
    manager = GpuLeaseManager(state_file=state_file, default_ttl_sec=default_ttl_sec)
    monkeypatch.setattr("app.services.ark.get_gpu_lease_manager", lambda: manager)

    route = ResolvedModelRoute(
        capability="video",
        logical_model_id=f"{LOCAL_VIDEO_CHANNEL_ID}:{_MODEL}",
        channel_id=LOCAL_VIDEO_CHANNEL_ID,
        channel_name="Local Video",
        base_url=_ENDPOINT,
        api_key="",
        protocol="openai",
        api_format="openai",
        upstream_model=_MODEL,
        binding_id=f"{LOCAL_VIDEO_CHANNEL_ID}:{_MODEL}",
    )
    channel = SystemModelChannel(
        id=LOCAL_VIDEO_CHANNEL_ID,
        name="Local Video",
        base_url=_ENDPOINT,
        protocol="openai",
        models=[_MODEL],
        enabled=True,
        advanced_config=SystemChannelAdvancedConfig(supported_capabilities=["video"]),
    )
    synchronize_logical_models_with_channels([], [channel])

    original_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: original_client(transport=httpx.MockTransport(server.handler), **kwargs),
    )

    gateway = ArkGateway(
        settings=Settings(
            _env_file=None,
            ark_mock=False,
            ark_video_poll_timeout=poll_timeout,
            ark_video_poll_interval=poll_interval,
        )
    )
    monkeypatch.setattr(gateway, "_resolve_ark_route", lambda cap, model=None: route)
    monkeypatch.setattr(gateway, "_poll_route", lambda: route)
    return gateway, manager, route


async def _submit_video(gateway: ArkGateway, prompt: str = "cinematic slow dolly") -> str:
    return await gateway.gen_video_i2v(
        "http://127.0.0.1:8000/static/frame.png",
        prompt,
        5,
        resolution="480p",
        ratio="16:9",
        model=_MODEL,
    )


async def test_a_cancel_success_releases_lease_only_after_upstream_confirmation(tmp_path, monkeypatch):
    """Test A: Cancel accepted -> CANCEL_PENDING retains lease -> upstream CANCELLED releases lease."""
    server = ControlledUpstreamVideoServer()
    gateway, manager, _ = _setup_gateway(tmp_path, monkeypatch, server)

    # First cancel call: upstream acknowledges cancel (200) but job is still draining.
    def accept_but_still_draining(raw_id: str, task: dict[str, Any] | None) -> httpx.Response:
        assert task is not None
        task["status"] = "cancel_pending"
        return httpx.Response(200, json={"id": raw_id, "status": "cancel_pending"})

    server.cancel_behavior = accept_but_still_draining

    task_id = await asyncio.wait_for(_submit_video(gateway), timeout=5.0)
    assert task_id == f"{LOCAL_VIDEO_TASK_PREFIX}job-1"
    assert manager.lease_for_task(task_id) is not None

    pending = await asyncio.wait_for(gateway.cancel_video_task(task_id), timeout=5.0)
    assert pending.status == VideoTaskState.CANCEL_PENDING.value
    assert pending.lifecycle_state == VideoTaskState.CANCEL_PENDING.value
    assert manager.lease_for_task(task_id) is not None

    # Now upstream confirms terminal CANCELLED state.
    server.tasks["job-1"]["status"] = "cancelled"
    confirmed = await asyncio.wait_for(gateway.fetch_task_once(task_id), timeout=5.0)
    assert confirmed.status == "cancelled"
    assert confirmed.lifecycle_state == VideoTaskState.CANCELLED.value
    assert manager.lease_for_task(task_id) is None
    assert manager.active_lease("gpu:0") is None


async def test_b_cancel_failure_retains_lease_and_blocks_second_worker(tmp_path, monkeypatch):
    """Test B: Upstream cancel API fails -> lease retained, not marked cancelled, Worker B blocked."""
    server = ControlledUpstreamVideoServer()
    server.cancel_behavior = lambda raw_id, task: httpx.Response(503, text="engine busy")
    gateway, manager, _ = _setup_gateway(tmp_path, monkeypatch, server)

    task_id = await asyncio.wait_for(_submit_video(gateway), timeout=5.0)
    lease_before = manager.lease_for_task(task_id)
    assert lease_before is not None

    res = await asyncio.wait_for(gateway.cancel_video_task(task_id), timeout=5.0)
    assert res.status == VideoTaskState.CANCEL_REQUESTED.value
    assert res.lifecycle_state == VideoTaskState.CANCEL_REQUESTED.value
    assert res.status != "cancelled"

    lease_after = manager.lease_for_task(task_id)
    assert lease_after is not None
    assert lease_after.lease_id == lease_before.lease_id
    assert lease_after.task_id == task_id

    with pytest.raises(GpuLeaseTimeoutError):
        await asyncio.wait_for(
            manager.acquire_lease(
                task_id="worker-b-task",
                operation_id="worker-b-op",
                engine=LOCAL_VIDEO_CHANNEL_ID,
                model_id=_MODEL,
                capability="video",
                wait_timeout_sec=0.05,
            ),
            timeout=5.0,
        )


async def test_c_cancel_timeout_retains_lease_and_upstream_identity(tmp_path, monkeypatch):
    """Test C: Cancel HTTP timeout -> lease and upstream task identity retained."""
    server = ControlledUpstreamVideoServer()

    def raise_timeout(raw_id: str, task: dict[str, Any] | None) -> httpx.Response:
        raise httpx.ReadTimeout("cancel read timeout")

    server.cancel_behavior = raise_timeout
    gateway, manager, _ = _setup_gateway(tmp_path, monkeypatch, server)

    task_id = await asyncio.wait_for(_submit_video(gateway), timeout=5.0)
    lease_before = manager.lease_for_task(task_id)
    assert lease_before is not None

    res = await asyncio.wait_for(gateway.cancel_video_task(task_id), timeout=5.0)
    assert res.status == VideoTaskState.CANCEL_REQUESTED.value
    assert res.lifecycle_state == VideoTaskState.CANCEL_REQUESTED.value
    assert res.timeout_kind == "local_http_timeout"
    assert res.provider_task_id == task_id

    lease_after = manager.lease_for_task(task_id)
    assert lease_after is not None
    assert lease_after.lease_id == lease_before.lease_id
    assert lease_after.task_id == task_id
    assert lease_after.upstream_endpoint == _ENDPOINT


async def test_d_poll_timeout_retains_lease_and_distinguishes_upstream_timeout(tmp_path, monkeypatch):
    """Test D: Local poll timeout -> LOCAL_TIMEOUT, lease retained, Worker B blocked; upstream timeout releases."""
    server = ControlledUpstreamVideoServer()
    gateway, manager, _ = _setup_gateway(tmp_path, monkeypatch, server, poll_timeout=0.08, poll_interval=0.02)

    task_id = await asyncio.wait_for(_submit_video(gateway), timeout=5.0)
    lease_before = manager.lease_for_task(task_id)
    assert lease_before is not None

    timed_out = await asyncio.wait_for(gateway.poll_task(task_id), timeout=5.0)
    assert timed_out.status == VideoTaskState.LOCAL_TIMEOUT.value
    assert timed_out.lifecycle_state == VideoTaskState.LOCAL_TIMEOUT.value
    assert timed_out.timeout_kind == "poll_wait_timeout"
    assert timed_out.provider_task_id == task_id

    lease_after = manager.lease_for_task(task_id)
    assert lease_after is not None
    assert lease_after.lease_id == lease_before.lease_id
    assert lease_after.upstream_state == VideoTaskState.LOCAL_TIMEOUT.value
    assert lease_after.retention_reason == "local_poll_timeout"

    # Worker B must not preempt while upstream is still running.
    with pytest.raises(GpuLeaseTimeoutError):
        await asyncio.wait_for(
            manager.acquire_lease(
                task_id="worker-b-task",
                operation_id="worker-b-op",
                engine=LOCAL_VIDEO_CHANNEL_ID,
                model_id=_MODEL,
                capability="video",
                wait_timeout_sec=0.05,
            ),
            timeout=5.0,
        )

    # Distinct from local timeout: upstream explicitly confirms generation timeout -> terminal FAILED -> release.
    server.tasks["job-1"] = {
        "id": "job-1",
        "status": "failed",
        "error": {"code": "UPSTREAM_GENERATION_TIMEOUT", "message": "Generation timed out on engine"},
    }
    upstream_failed = await asyncio.wait_for(gateway.fetch_task_once(task_id), timeout=5.0)
    assert upstream_failed.status == "failed"
    assert upstream_failed.lifecycle_state == VideoTaskState.FAILED.value
    assert upstream_failed.timeout_kind == "upstream_generation_timeout"
    assert manager.lease_for_task(task_id) is None


async def test_e_upstream_completion_delivers_and_releases_for_next_worker(tmp_path, monkeypatch):
    """Test E: Upstream RUNNING -> COMPLETED renews TTL while active, then delivers and releases lease."""
    server = ControlledUpstreamVideoServer()
    gateway, manager, _ = _setup_gateway(tmp_path, monkeypatch, server, default_ttl_sec=15.0)

    task_id = await asyncio.wait_for(_submit_video(gateway), timeout=5.0)
    initial_lease = manager.lease_for_task(task_id)
    assert initial_lease is not None
    initial_expiry = initial_lease.expires_at

    await asyncio.sleep(0.03)
    running = await asyncio.wait_for(gateway.fetch_task_once(task_id), timeout=5.0)
    assert running.status == "running"
    assert running.lifecycle_state == VideoTaskState.RUNNING.value
    renewed_lease = manager.lease_for_task(task_id)
    assert renewed_lease is not None
    assert renewed_lease.expires_at >= initial_expiry

    server.tasks["job-1"] = {
        "id": "job-1",
        "status": "completed",
        "video_url": "/outputs/job-1.mp4",
        "last_frame_url": "/outputs/job-1-last.jpg",
    }
    done = await asyncio.wait_for(gateway.fetch_task_once(task_id), timeout=5.0)
    assert done.status == "succeeded"
    assert done.lifecycle_state == VideoTaskState.COMPLETED.value
    assert done.url == "http://127.0.0.1:8090/outputs/job-1.mp4"
    assert done.last_frame_url == "http://127.0.0.1:8090/outputs/job-1-last.jpg"
    assert manager.lease_for_task(task_id) is None

    # Worker B can now acquire GPU cleanly.
    worker_b = await asyncio.wait_for(
        manager.acquire_lease(
            task_id="worker-b-task",
            operation_id="worker-b-op",
            engine=LOCAL_VIDEO_CHANNEL_ID,
            model_id=_MODEL,
            capability="video",
            wait_timeout_sec=0.2,
        ),
        timeout=5.0,
    )
    try:
        assert worker_b.task_id == "worker-b-task"
    finally:
        await manager.release_lease(worker_b.lease_id, status="released", reason="cleanup")


async def test_f_upstream_unknown_fails_closed_without_infinite_ttl_extension(tmp_path, monkeypatch):
    """Test F: Unreachable upstream -> UNKNOWN, lease retained fail-closed, TTL not blindly extended."""
    server = ControlledUpstreamVideoServer()
    gateway, manager, _ = _setup_gateway(tmp_path, monkeypatch, server, default_ttl_sec=20.0)

    task_id = await asyncio.wait_for(_submit_video(gateway), timeout=5.0)
    lease_before = manager.lease_for_task(task_id)
    assert lease_before is not None
    expiry_before = lease_before.expires_at

    def unreachable(raw_id: str, task: dict[str, Any] | None) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    server.poll_behavior = unreachable
    await asyncio.sleep(0.03)
    res = await asyncio.wait_for(gateway.fetch_task_once(task_id), timeout=5.0)
    assert res.status == VideoTaskState.UNKNOWN.value
    assert res.lifecycle_state == VideoTaskState.UNKNOWN.value
    assert res.status not in {"succeeded", "cancelled", "failed"}

    lease_after = manager.lease_for_task(task_id)
    assert lease_after is not None
    assert lease_after.lease_id == lease_before.lease_id
    assert lease_after.upstream_state == VideoTaskState.UNKNOWN.value
    assert lease_after.upstream_unknown_since is not None
    assert "upstream_unreachable" in lease_after.retention_reason
    # Must NOT unconditionally extend TTL when upstream tracking is lost.
    assert lease_after.expires_at == expiry_before

    with pytest.raises(GpuLeaseTimeoutError):
        await asyncio.wait_for(
            manager.acquire_lease(
                task_id="worker-b-task",
                operation_id="worker-b-op",
                engine=LOCAL_VIDEO_CHANNEL_ID,
                model_id=_MODEL,
                capability="video",
                wait_timeout_sec=0.05,
            ),
            timeout=5.0,
        )


async def test_g_restart_recovery_preserves_running_ownership_and_releases_on_terminal(tmp_path, monkeypatch):
    """Test G: Manager restart recovers persisted task ID, ignores dead submitter PID, checks upstream."""
    server = ControlledUpstreamVideoServer()
    gateway, manager1, route = _setup_gateway(tmp_path, monkeypatch, server, default_ttl_sec=30.0)

    task_id = await asyncio.wait_for(_submit_video(gateway), timeout=5.0)
    original_lease = manager1.lease_for_task(task_id)
    assert original_lease is not None
    state_file = tmp_path / "gpu_leases.json"

    # Simulate backend process restart: old PID is dead, new GpuLeaseManager loads disk state.
    restarted_manager = GpuLeaseManager(
        state_file=state_file,
        default_ttl_sec=30.0,
        pid_alive_checker=lambda _pid: False,
    )
    monkeypatch.setattr("app.services.ark.get_gpu_lease_manager", lambda: restarted_manager)

    # Local PID reconciliation must NOT reap an upstream-tracked video lease.
    reaped = restarted_manager.reconcile(now=time.time() + 100.0)
    assert reaped == []
    recovered_lease = restarted_manager.lease_for_task(task_id)
    assert recovered_lease is not None
    assert recovered_lease.lease_id == original_lease.lease_id

    # Restart recovery queries upstream: still running -> retains ownership.
    report_running = await asyncio.wait_for(gateway.recover_local_video_leases(route=route), timeout=5.0)
    assert len(report_running) == 1
    assert report_running[0]["task_id"] == task_id
    assert report_running[0]["status"] == "running"
    assert report_running[0]["lease_retained"] is True

    with pytest.raises(GpuLeaseTimeoutError):
        await asyncio.wait_for(
            restarted_manager.acquire_lease(
                task_id="worker-b-after-restart",
                operation_id="worker-b-restart-op",
                engine=LOCAL_VIDEO_CHANNEL_ID,
                model_id=_MODEL,
                capability="video",
                wait_timeout_sec=0.05,
            ),
            timeout=5.0,
        )

    # Upstream unreachable during recovery -> fail-closed, retains ownership.
    server.poll_behavior = lambda raw_id, task: httpx.ConnectError("upstream down")
    report_unknown = await asyncio.wait_for(gateway.recover_local_video_leases(route=route), timeout=5.0)
    assert report_unknown[0]["status"] == VideoTaskState.UNKNOWN.value
    assert report_unknown[0]["lease_retained"] is True
    assert restarted_manager.lease_for_task(task_id) is not None

    # Upstream transitions to completed -> recovery safely releases lease.
    server.poll_behavior = None
    server.tasks["job-1"] = {
        "id": "job-1",
        "status": "succeeded",
        "video_url": "/outputs/recovered.mp4",
    }
    report_done = await asyncio.wait_for(gateway.recover_local_video_leases(route=route), timeout=5.0)
    assert report_done[0]["status"] == "succeeded"
    assert report_done[0]["lease_retained"] is False
    assert restarted_manager.lease_for_task(task_id) is None
    assert restarted_manager.active_lease("gpu:0") is None


async def test_h_concurrent_worker_waits_until_upstream_terminates(tmp_path, monkeypatch):
    """Test H: Worker B cannot acquire GPU while Worker A's upstream task is running; succeeds after termination."""
    server = ControlledUpstreamVideoServer()
    gateway, manager, _ = _setup_gateway(tmp_path, monkeypatch, server)

    task_a = await asyncio.wait_for(_submit_video(gateway, prompt="worker A shot"), timeout=5.0)
    assert manager.lease_for_task(task_a) is not None

    worker_b_acquired = asyncio.Event()
    worker_b_lease_holder: list[Any] = []

    async def worker_b() -> None:
        lease = await manager.acquire_lease(
            task_id="worker-b-video",
            operation_id="worker-b-op",
            engine=LOCAL_VIDEO_CHANNEL_ID,
            model_id=_MODEL,
            capability="video",
            wait_timeout_sec=3.0,
        )
        worker_b_lease_holder.append(lease)
        worker_b_acquired.set()

    b_task = asyncio.create_task(worker_b())
    try:
        # While Worker A is still running upstream, Worker B must wait.
        poll_running = await asyncio.wait_for(gateway.fetch_task_once(task_a), timeout=5.0)
        assert poll_running.status == "running"
        await asyncio.sleep(0.08)
        assert not worker_b_acquired.is_set()

        # Once Worker A's upstream completes, lease releases and Worker B acquires GPU.
        server.tasks["job-1"] = {
            "id": "job-1",
            "status": "succeeded",
            "video_url": "/outputs/worker-a.mp4",
        }
        poll_done = await asyncio.wait_for(gateway.fetch_task_once(task_a), timeout=5.0)
        assert poll_done.status == "succeeded"

        await asyncio.wait_for(worker_b_acquired.wait(), timeout=2.0)
        assert len(worker_b_lease_holder) == 1
        assert worker_b_lease_holder[0].task_id == "worker-b-video"
    finally:
        if not b_task.done():
            b_task.cancel()
            try:
                await b_task
            except asyncio.CancelledError:
                pass
        for lease in worker_b_lease_holder:
            await manager.release_lease(lease.lease_id, status="released", reason="cleanup")


# ---------------- 同步完成（提交即回傳成品）必須保留結果，不得讓後續 poll 變成 404 ----------------

def _sync_server(body: dict[str, Any]) -> ControlledUpstreamVideoServer:
    server = ControlledUpstreamVideoServer()
    original = server.handler

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and str(request.url).endswith("/videos/generations"):
            server.requests.append((request.method, str(request.url)))
            return httpx.Response(200, json=body)
        return original(request)

    server.handler = handler  # type: ignore[method-assign]
    return server


@pytest.mark.parametrize("with_provider_id", [True, False])
async def test_sync_completed_video_result_is_preserved_for_poll_and_survives_restart(
    tmp_path, monkeypatch, with_provider_id
):
    monkeypatch.setattr("app.services.local_video_sync_results.default_root", lambda: tmp_path / "sync")
    body: dict[str, Any] = {"video_url": f"{_ENDPOINT}/files/sync.mp4", "usage": {"total_tokens": 7}}
    if with_provider_id:
        body["id"] = "sync-job-9"
    server = _sync_server(body)
    gateway, manager, _ = _setup_gateway(tmp_path, monkeypatch, server)

    task_id = await asyncio.wait_for(_submit_video(gateway), timeout=5.0)
    assert task_id.startswith(LOCAL_VIDEO_TASK_PREFIX)
    if with_provider_id:
        assert task_id == f"{LOCAL_VIDEO_TASK_PREFIX}sync-job-9"
    # 同步成功：GPU 租約已釋放，且後續 poll 不得再打上游任務資源（上游並沒有該任務）
    assert manager.active_lease("gpu:0") is None
    server.requests.clear()

    for _ in range(2):  # poll 冪等；fetch_task_once 與 poll_task 皆走同一路徑
        result = await asyncio.wait_for(gateway.fetch_task_once(task_id), timeout=5.0)
        assert result.status == "succeeded"
        assert result.url == f"{_ENDPOINT}/files/sync.mp4"
        assert result.lifecycle_state == VideoTaskState.COMPLETED.value
    polled = await asyncio.wait_for(gateway.poll_task(task_id), timeout=5.0)
    assert polled.status == "succeeded" and polled.url == f"{_ENDPOINT}/files/sync.mp4"
    assert not any("/videos/generations/" in url for _, url in server.requests)

    # 重啟後（全新 gateway 與 manager）仍可交付同一份結果
    gateway2, manager2, _ = _setup_gateway(tmp_path, monkeypatch, _sync_server(body))
    again = await asyncio.wait_for(gateway2.fetch_task_once(task_id), timeout=5.0)
    assert again.status == "succeeded" and again.url == f"{_ENDPOINT}/files/sync.mp4"
    assert manager2.active_lease("gpu:0") is None
    monkeypatch.setattr(gateway2, "download_result_media", lambda *_: pytest.fail("engine already stopped"))
    await transfer(gateway2, again, again.url, tmp_path / "restarted.mp4")
    assert (tmp_path / "restarted.mp4").read_bytes() == again.url.encode()


async def test_sync_failed_video_result_is_preserved_as_terminal_failure(tmp_path, monkeypatch):
    monkeypatch.setattr("app.services.local_video_sync_results.default_root", lambda: tmp_path / "sync")
    server = _sync_server({"id": "sync-bad", "status": "failed", "fail_reason": "out of memory"})
    gateway, manager, _ = _setup_gateway(tmp_path, monkeypatch, server)

    task_id = await asyncio.wait_for(_submit_video(gateway), timeout=5.0)
    assert manager.active_lease("gpu:0") is None
    result = await asyncio.wait_for(gateway.fetch_task_once(task_id), timeout=5.0)
    assert result.status == "failed"
    assert "out of memory" in (result.error or "")


async def test_sync_result_persist_failure_releases_lease_and_raises(tmp_path, monkeypatch):
    def boom(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr("app.services.local_video_sync_results.save_terminal_result", boom)
    server = _sync_server({"id": "sync-x", "video_url": f"{_ENDPOINT}/files/x.mp4"})
    gateway, manager, _ = _setup_gateway(tmp_path, monkeypatch, server)
    with pytest.raises(RuntimeError, match="持久化"):
        await asyncio.wait_for(_submit_video(gateway), timeout=5.0)
    assert manager.active_lease("gpu:0") is None
    assert manager.history()[-1].status == "failed"


async def test_video_and_frame_survive_switch_to_image_and_back(tmp_path, monkeypatch):
    server = ControlledUpstreamVideoServer()
    gateway, manager, _ = _setup_gateway(tmp_path, monkeypatch, server)
    gateway.settings.gpu_unload_on_success = True
    events = []

    async def load(engine, model):
        events.append(("load", engine))

    async def unload(engine, model):
        events.append(("unload", engine))

    for engine in (LOCAL_VIDEO_CHANNEL_ID, "localai-image"):
        manager.register_engine_hooks(engine, on_load=load, on_release=unload)
    task = await _submit_video(gateway)
    server.tasks["job-1"].update(status="succeeded", video_url="/outputs/result.mp4",
                                 last_frame_url="/outputs/last.jpg")

    async def download(url, dest):
        assert manager.lease_for_task(task) is not None
        events.append(("download", url.split(".")[-1]))
        dest.write_bytes(url.encode())

    monkeypatch.setattr(gateway, "download_result_media", download)
    result = await gateway.fetch_task_once(task)
    image = await manager.acquire_lease(task_id="img", operation_id="img", engine="localai-image",
                                        model_id="still", capability="image")
    for uri in (result.url, result.last_frame_url):
        dest = tmp_path / uri.split("/")[-1]
        await transfer(gateway, result, uri, dest)
        assert dest.read_bytes() == uri.encode()
    await manager.release_lease(image.lease_id, unload_engine=True)
    server.next_id = 1
    reused = await _submit_video(gateway)
    assert reused == task
    assert (await gateway.fetch_task_once(reused)).status == "running"
    assert events == [("load", LOCAL_VIDEO_CHANNEL_ID), ("download", "mp4"), ("download", "jpg"),
                      ("unload", LOCAL_VIDEO_CHANNEL_ID), ("load", "localai-image"),
                      ("unload", "localai-image"), ("load", LOCAL_VIDEO_CHANNEL_ID)]
    await manager.release_lease(manager.lease_for_task(reused).lease_id, unload_engine=True)


async def test_failed_video_download_never_publishes_success(tmp_path, monkeypatch):
    server = ControlledUpstreamVideoServer()
    gateway, manager, _ = _setup_gateway(tmp_path, monkeypatch, server)
    task = await _submit_video(gateway)
    server.tasks["job-1"].update(status="succeeded", video_url="/outputs/broken.mp4")

    async def interrupted(url, dest):
        dest.write_bytes(b"partial")
        raise OSError("interrupted")

    monkeypatch.setattr(gateway, "download_result_media", interrupted)
    with pytest.raises(OSError, match="interrupted"):
        await gateway.fetch_task_once(task)
    assert not list((tmp_path / "assets").glob("*.media"))
    assert not list((tmp_path / "sync").glob("*.json"))
    assert manager.active_lease("gpu:0") is None


async def test_optional_frame_failure_preserves_video_after_unload(tmp_path, monkeypatch):
    server = ControlledUpstreamVideoServer()
    gateway, manager, _ = _setup_gateway(tmp_path, monkeypatch, server)
    task = await _submit_video(gateway)
    server.tasks["job-1"].update(status="succeeded", video_url="/outputs/main.mp4",
                                 last_frame_url="/outputs/missing.png")
    for _ in range(2):
        result = await gateway.fetch_task_once(task)
        assert result.status == "succeeded" and result.last_frame_url is None
        assert manager.active_lease("gpu:0") is None
        await transfer(gateway, result, result.url, tmp_path / "main.mp4")
        assert (tmp_path / "main.mp4").read_bytes() == result.url.encode()
