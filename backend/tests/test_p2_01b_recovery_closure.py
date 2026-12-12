"""P2-01B tests: Backend Startup Recovery, MANUAL_RECOVERY_REQUIRED Admin flow, and Scheduler cancel forwarding."""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from httpx import ASGITransport

from app.api.admin import router as admin_router
from app.config import Settings
from app.deps import get_current_admin, get_current_user
from app.schemas_routing import ResolvedModelRoute, SystemChannelAdvancedConfig, SystemModelChannel
from app.services import gpu_lease as gpu_lease_mod
from app.services.ark import ArkGateway
from app.services.gpu_lease import (
    MANUAL_RECOVERY_REQUIRED,
    GpuLeaseError,
    GpuLeaseManager,
    GpuLeaseTimeoutError,
)
from app.services.local_video_provider import (
    LOCAL_VIDEO_CHANNEL_ID,
    LOCAL_VIDEO_TASK_PREFIX,
    VideoTaskState,
)
from app.services.model_routing_config import synchronize_logical_models_with_channels
from app.services.tasks import runtime as task_runtime
from app.services.tasks import scheduler as task_scheduler

_ENDPOINT = "http://127.0.0.1:8090/v1"
_MODEL = "wan2.1-t2v"


class _ControlledUpstream:
    def __init__(self) -> None:
        self.tasks: dict[str, dict[str, Any]] = {}
        self.next_id = 1
        self.poll_behavior: Any = None
        self.cancel_behavior: Any = None
        self.requests: list[tuple[str, str]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.requests.append((request.method, url))
        if request.method == "GET" and url.endswith("/outputs/done.mp4"):
            return httpx.Response(200, content=b"mock-video", headers={"Content-Type": "video/mp4"})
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
        return httpx.Response(404, text="unknown")


def _setup_env(
    tmp_path,
    monkeypatch,
    server: _ControlledUpstream,
    *,
    default_ttl_sec: float = 30.0,
) -> tuple[ArkGateway, GpuLeaseManager, ResolvedModelRoute]:
    from app.services.media_models import registry as reg

    monkeypatch.setattr(reg._DEFAULT_REGISTRY, "_strategies", dict(reg._DEFAULT_REGISTRY._strategies))
    monkeypatch.setattr("app.services.local_video_sync_results.default_root", lambda: tmp_path / "results")
    monkeypatch.setattr("app.services.local_video_sync_results._media_root", lambda: tmp_path / "delivery")
    manager = GpuLeaseManager(state_file=tmp_path / "gpu_leases.json", default_ttl_sec=default_ttl_sec)
    monkeypatch.setattr("app.services.ark.get_gpu_lease_manager", lambda: manager)
    monkeypatch.setattr("app.services.gpu_lease.get_gpu_lease_manager", lambda: manager)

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
        lambda **kwargs: (
            original_client(**kwargs)
            if "transport" in kwargs
            else original_client(transport=httpx.MockTransport(server.handler), **kwargs)
        ),
    )
    gateway = ArkGateway(
        settings=Settings(_env_file=None, ark_mock=False, ark_video_poll_timeout=0.1, ark_video_poll_interval=0.02)
    )
    monkeypatch.setattr(gateway, "_resolve_ark_route", lambda cap, model=None: route)
    monkeypatch.setattr(gateway, "_poll_route", lambda: route)
    monkeypatch.setattr("app.services.ark.get_ark", lambda: gateway)
    return gateway, manager, route


async def _submit(gateway: ArkGateway) -> str:
    return await gateway.gen_video_i2v(
        "http://127.0.0.1:8000/static/frame.png",
        "cinematic dolly",
        5,
        resolution="480p",
        ratio="16:9",
        model=_MODEL,
    )


# ==================== 1. Startup Recovery ====================


async def test_startup_recovery_executes_before_scheduler_starts(tmp_path, monkeypatch):
    """Startup runtime must run GPU lease recovery before starting scheduler/poller."""
    events: list[str] = []

    async def fake_recover(*, min_reconcile_interval_sec: float = 5.0):
        events.append("recovery")
        return []

    async def fake_start_scheduler():
        events.append("scheduler")

    async def fake_start_poller():
        events.append("poller")

    async def fake_start_watchdog():
        events.append("watchdog")

    monkeypatch.setattr(task_runtime, "run_startup_gpu_lease_recovery", fake_recover)
    monkeypatch.setattr(task_runtime, "start_scheduler", fake_start_scheduler)
    monkeypatch.setattr(task_runtime, "start_poller", fake_start_poller)
    monkeypatch.setattr(task_runtime, "start_watchdog", fake_start_watchdog)
    monkeypatch.setattr(task_runtime, "get_settings", lambda: SimpleNamespace(task_runtime_enabled=True))

    await asyncio.wait_for(task_runtime.start_task_runtime(), timeout=5.0)
    assert events == ["recovery", "scheduler", "poller", "watchdog"]


async def test_startup_recovery_running_completed_unknown_and_non_blocking(tmp_path, monkeypatch):
    """Startup recovery restores RUNNING, cleans COMPLETED, marks UNKNOWN as MANUAL_RECOVERY_REQUIRED without blocking startup."""
    server = _ControlledUpstream()
    gateway, manager, _ = _setup_env(tmp_path, monkeypatch, server)

    task_id = await asyncio.wait_for(_submit(gateway), timeout=5.0)
    orig_lease = manager.lease_for_task(task_id)
    assert orig_lease is not None

    # Simulate restart with dead submitter PID.
    restarted = GpuLeaseManager(
        state_file=tmp_path / "gpu_leases.json",
        default_ttl_sec=30.0,
        pid_alive_checker=lambda _pid: False,
    )
    monkeypatch.setattr("app.services.ark.get_gpu_lease_manager", lambda: restarted)

    # 1) RUNNING -> retains original lease and blocks new worker.
    out_running = await asyncio.wait_for(
        task_runtime.run_startup_gpu_lease_recovery(
            min_reconcile_interval_sec=0.0, generation_id="restart-gen-1"
        ),
        timeout=5.0,
    )
    assert len(out_running) == 1
    assert out_running[0]["lease_retained"] is True
    assert out_running[0]["status"] == "running"
    assert restarted.lease_for_task(task_id).lease_id == orig_lease.lease_id
    with pytest.raises(GpuLeaseTimeoutError):
        await restarted.acquire_lease(
            task_id="new-video-worker",
            operation_id="new-video-op",
            engine=LOCAL_VIDEO_CHANNEL_ID,
            model_id=_MODEL,
            capability="video",
            wait_timeout_sec=0.05,
        )

    # 2) Upstream unreachable -> UNKNOWN, retains lease, marks MANUAL_RECOVERY_REQUIRED, does not raise.
    server.poll_behavior = lambda raw_id, task: httpx.ConnectError("engine offline")
    out_unknown = await asyncio.wait_for(
        task_runtime.run_startup_gpu_lease_recovery(
            min_reconcile_interval_sec=0.0, generation_id="restart-gen-2"
        ),
        timeout=5.0,
    )
    assert out_unknown[0]["status"] == VideoTaskState.UNKNOWN.value
    assert out_unknown[0]["lease_retained"] is True
    assert out_unknown[0]["recovery_status"] == MANUAL_RECOVERY_REQUIRED
    lease_after_unknown = restarted.lease_for_task(task_id)
    assert lease_after_unknown is not None
    assert lease_after_unknown.requires_manual_recovery() is True

    # 3) Upstream recovers and reports COMPLETED -> cleaned up cleanly.
    server.poll_behavior = None
    server.tasks["job-1"] = {"id": "job-1", "status": "completed", "video_url": "/outputs/done.mp4"}
    out_done = await asyncio.wait_for(
        task_runtime.run_startup_gpu_lease_recovery(
            min_reconcile_interval_sec=0.0, generation_id="restart-gen-3"
        ),
        timeout=5.0,
    )
    assert out_done[0]["status"] == "succeeded"
    cached, = (tmp_path / "delivery").glob("*.media")
    assert cached.read_bytes() == b"mock-video"
    assert out_done[0]["lease_retained"] is False
    assert restarted.lease_for_task(task_id) is None


async def test_startup_recovery_prevents_concurrent_and_duplicate_recovery(tmp_path, monkeypatch):
    """Cross-worker recovery lock and min_reconcile_interval_sec prevent duplicate recovery runs."""
    server = _ControlledUpstream()
    gateway, manager, route = _setup_env(tmp_path, monkeypatch, server)
    await asyncio.wait_for(_submit(gateway), timeout=5.0)

    # Holding recovery_coordinator_lock simulates another worker currently running recovery.
    # Under P2-01B-C-C barrier, Worker B waits up to wait_timeout_sec instead of silently skipping;
    # on timeout it returns ready=False and keeps new GPU video tasks blocked.
    with manager.recovery_coordinator_lock() as held:
        assert held is True
        barrier = await asyncio.wait_for(
            gateway.recover_local_video_leases_barrier(route=route, wait_timeout_sec=0.08),
            timeout=5.0,
        )
        assert barrier["ready"] is False
        assert barrier["state"] == "TIMEOUT"

    # After lock is released, first run reconciles; immediate second run with same generation skips upstream poll.
    before_polls = len([r for r in server.requests if r[0] == "GET"])
    first = await asyncio.wait_for(
        gateway.recover_local_video_leases_barrier(
            route=route, generation_id="gen-dedup-1", min_reconcile_interval_sec=10.0
        ),
        timeout=5.0,
    )
    after_first = len([r for r in server.requests if r[0] == "GET"])
    second = await asyncio.wait_for(
        gateway.recover_local_video_leases_barrier(
            route=route, generation_id="gen-dedup-1", min_reconcile_interval_sec=10.0
        ),
        timeout=5.0,
    )
    after_second = len([r for r in server.requests if r[0] == "GET"])

    assert first["ready"] is True and first["role"] == "leader"
    assert second["ready"] is True and second["role"] == "follower"
    assert after_first == before_polls + 1
    assert after_second == after_first


# ==================== 2. Manual Recovery & Admin API ====================


def _build_admin_test_app() -> FastAPI:
    app = FastAPI()
    app.include_router(admin_router, prefix="/api")
    return app


async def test_manual_recovery_snapshot_admin_auth_validation_and_audit(tmp_path, monkeypatch):
    """Test snapshot diagnostics, Admin auth enforcement, mismatch/evidence rejection, valid release & audit."""
    server = _ControlledUpstream()
    gateway, manager, _ = _setup_env(tmp_path, monkeypatch, server)
    task_id = await asyncio.wait_for(_submit(gateway), timeout=5.0)
    lease = manager.lease_for_task(task_id)
    assert lease is not None

    # Drive lease into UNKNOWN -> MANUAL_RECOVERY_REQUIRED.
    server.poll_behavior = lambda raw_id, task: httpx.ConnectError("upstream dead")
    res = await asyncio.wait_for(gateway.fetch_task_once(task_id), timeout=5.0)
    assert res.status == VideoTaskState.UNKNOWN.value

    snap = manager.snapshot()
    assert len(snap["manual_recovery_leases"]) == 1
    diag = snap["manual_recovery_leases"][0]
    for required_field in (
        "device_id",
        "lease_id",
        "operation_id",
        "provider_task_id",
        "upstream_unknown_since",
        "retention_reason",
        "last_reconciliation_at",
        "recovery_status",
    ):
        assert required_field in diag
    assert diag["recovery_status"] == MANUAL_RECOVERY_REQUIRED
    assert diag["provider_task_id"] == task_id

    app = _build_admin_test_app()
    transport = ASGITransport(app=app)

    # 1) Unauthenticated caller cannot access Admin GPU lease endpoints.
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        unauth = await client.get("/api/admin/gpu-leases")
        assert unauth.status_code in (401, 403)

    # 2) Non-admin user is rejected (403).
    non_admin = SimpleNamespace(id=99, email="user@example.test", role="user", is_active=True)
    app.dependency_overrides[get_current_user] = lambda: non_admin
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        forbidden = await client.post(
            f"/api/admin/gpu-leases/{lease.lease_id}/manual-release",
            json={
                "device_id": lease.device_id,
                "operation_id": lease.operation_id,
                "expected_task_id": task_id,
                "reason": "operator verified",
                "confirm": True,
            },
        )
        assert forbidden.status_code == 403
    app.dependency_overrides.clear()

    # 3) Authorized admin.
    admin_user = SimpleNamespace(id=1, email="admin@example.test", role="admin", is_active=True)
    app.dependency_overrides[get_current_admin] = lambda: admin_user

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        listed = await client.get("/api/admin/gpu-leases")
        assert listed.status_code == 200
        assert len(listed.json()["manual_recovery_leases"]) == 1

        # Mismatched lease_id -> 409, original lease retained.
        bad_id = await client.post(
            "/api/admin/gpu-leases/gpu-lease-wrong/manual-release",
            json={
                "device_id": lease.device_id,
                "operation_id": lease.operation_id,
                "expected_task_id": task_id,
                "reason": "wrong id test",
                "confirm": True,
            },
        )
        assert bad_id.status_code == 409
        assert manager.lease_for_task(task_id) is not None

        # Mismatched operation_id -> 409, cannot release another task.
        bad_op = await client.post(
            f"/api/admin/gpu-leases/{lease.lease_id}/manual-release",
            json={
                "device_id": lease.device_id,
                "operation_id": "different-op-id",
                "expected_task_id": task_id,
                "reason": "wrong op test",
                "confirm": True,
            },
        )
        assert bad_op.status_code == 409
        assert manager.lease_for_task(task_id) is not None

        # Upstream unreachable / HTTP 404 / RUNNING -> system verifier rejects release (409) + audit REJECTED.
        for behavior in (
            lambda raw_id, task: httpx.ConnectError("upstream dead"),
            lambda raw_id, task: httpx.Response(404, text="not found"),
            lambda raw_id, task: httpx.Response(200, json={"id": raw_id, "status": "running"}),
        ):
            server.poll_behavior = behavior
            rejected = await client.post(
                f"/api/admin/gpu-leases/{lease.lease_id}/manual-release",
                json={
                    "device_id": lease.device_id,
                    "operation_id": lease.operation_id,
                    "expected_task_id": task_id,
                    "reason": "attempt while unverified",
                    "confirm": True,
                },
            )
            assert rejected.status_code == 409
            assert manager.lease_for_task(task_id) is not None

        # Once upstream confirms terminal CANCELLED via formal provider poll, system verifier issues
        # VerifiedTerminationEvidence and operator confirmation succeeds with WAL audit record.
        server.poll_behavior = None
        server.tasks["job-1"]["status"] = "cancelled"
        ok = await client.post(
            f"/api/admin/gpu-leases/{lease.lease_id}/manual-release",
            json={
                "device_id": lease.device_id,
                "operation_id": lease.operation_id,
                "expected_task_id": task_id,
                "reason": "engine confirmed cancelled via formal status query",
                "confirm": True,
            },
        )
        assert ok.status_code == 200
        body = ok.json()
        assert body["ok"] is True
        audit = body["audit"]
        assert audit["operator_id"].startswith("admin:1:")
        assert audit["lease_id"] == lease.lease_id
        assert audit["task_id"] == task_id
        assert audit["phase"] == "COMMITTED"
        assert audit["outcome"] == "released"
        assert audit["termination_evidence"]["source"] == "provider_adapter:openai-compatible.video.v1"
        assert audit["termination_evidence"]["upstream_status"] == "cancelled"

    assert manager.lease_for_task(task_id) is None
    persisted_audits = manager.audit_records()
    assert any(rec["outcome"] == "rejected" for rec in persisted_audits)
    assert persisted_audits[-1]["phase"] == "COMMITTED"
    assert persisted_audits[-1]["outcome"] == "released"


async def test_manual_recovery_preserves_lease_when_persist_fails(tmp_path, monkeypatch):
    """Fail-closed: if state persistence fails during manual release, original lease must remain intact."""
    server = _ControlledUpstream()
    gateway, manager, _ = _setup_env(tmp_path, monkeypatch, server)
    task_id = await asyncio.wait_for(_submit(gateway), timeout=5.0)
    lease = manager.lease_for_task(task_id)
    assert lease is not None

    server.tasks["job-1"]["status"] = "cancelled"
    verified = await asyncio.wait_for(gateway.verify_engine_termination(lease), timeout=5.0)

    def fail_write(_path, _payload):
        raise OSError("disk full")

    monkeypatch.setattr(gpu_lease_mod, "_write_json_atomic", fail_write)
    with pytest.raises(OSError, match="disk full"):
        await manager.manual_release_lease(
            lease_id=lease.lease_id,
            operator_id="admin:1",
            reason="verified cancelled",
            termination_evidence=verified,
            device_id=lease.device_id,
            operation_id=lease.operation_id,
            expected_task_id=task_id,
        )
    assert manager.lease_for_task(task_id) is not None
    assert manager.audit_records()[-1]["phase"] == "ABORTED"


# ==================== 3. Scheduler Cancel Forwarding ====================


class _FakeDB:
    def __init__(self, task: Any) -> None:
        self.task = task
        self.commits = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def commit(self):
        self.commits += 1


async def test_scheduler_local_video_cancel_forwarding_failure_pending_and_confirmed(tmp_path, monkeypatch):
    """Scheduler forwards local-video cancel, keeps lease on failure/pending, avoids duplicate POST, releases on confirmed CANCELLED."""
    server = _ControlledUpstream()
    gateway, manager, _ = _setup_env(tmp_path, monkeypatch, server)
    task_id = await asyncio.wait_for(_submit(gateway), timeout=5.0)
    assert manager.lease_for_task(task_id) is not None

    fake_task = SimpleNamespace(
        id=701,
        status="cancel_requested",
        provider_task_id=task_id,
        provider_status="running",
        payload={},
        lease_until=None,
        next_action_at=None,
    )
    fake_db = _FakeDB(fake_task)
    marked_cancelled: list[int] = []

    async def fake_mark_cancelled(db, task):
        task.status = "cancelled"
        marked_cancelled.append(task.id)

    monkeypatch.setattr(task_scheduler, "AsyncSessionLocal", lambda: fake_db)
    monkeypatch.setattr(task_scheduler, "get_task_for_runtime", lambda db, tid: asyncio.sleep(0, result=fake_task))
    monkeypatch.setattr(task_scheduler, "_mark_cancelled", fake_mark_cancelled)
    monkeypatch.setattr(task_scheduler, "task_finalizing_window_open", lambda _t: False)

    # 1) Upstream cancel API fails (HTTP 503) -> must NOT mark cancelled, lease retained, Worker B blocked.
    server.cancel_behavior = lambda raw_id, task: httpx.Response(503, text="busy")
    await asyncio.wait_for(task_scheduler._run_cancel_request(701), timeout=5.0)
    assert fake_task.status == "cancel_requested"
    assert fake_task.provider_status == VideoTaskState.CANCEL_REQUESTED.value
    assert marked_cancelled == []
    assert manager.lease_for_task(task_id) is not None
    with pytest.raises(GpuLeaseTimeoutError):
        await manager.acquire_lease(
            task_id="worker-b",
            operation_id="worker-b-op",
            engine=LOCAL_VIDEO_CHANNEL_ID,
            model_id=_MODEL,
            capability="video",
            wait_timeout_sec=0.05,
        )

    # 2) Upstream accepts cancel but still draining (cancel_pending) -> retains lease & status=cancel_requested.
    def accept_pending(raw_id, task):
        task["status"] = "cancel_pending"
        return httpx.Response(200, json={"id": raw_id, "status": "cancel_pending"})

    server.cancel_behavior = accept_pending
    await asyncio.wait_for(task_scheduler._run_cancel_request(701), timeout=5.0)
    assert fake_task.status == "cancel_requested"
    assert fake_task.provider_status == VideoTaskState.CANCEL_PENDING.value
    assert marked_cancelled == []
    assert manager.lease_for_task(task_id) is not None

    cancel_posts_after_pending = len([r for r in server.requests if r[0] == "POST" and r[1].endswith("/cancel")])

    # 3) Next scheduler tick while cancel_pending: must poll without sending another POST /cancel!
    await asyncio.wait_for(task_scheduler._run_cancel_request(701), timeout=5.0)
    assert len([r for r in server.requests if r[0] == "POST" and r[1].endswith("/cancel")]) == cancel_posts_after_pending
    assert fake_task.status == "cancel_requested"
    assert manager.lease_for_task(task_id) is not None

    # 4) Upstream confirms CANCELLED -> lease released and task marked cancelled.
    server.tasks["job-1"]["status"] = "cancelled"
    await asyncio.wait_for(task_scheduler._run_cancel_request(701), timeout=5.0)
    assert fake_task.status == "cancelled"
    assert marked_cancelled == [701]
    assert manager.lease_for_task(task_id) is None


async def test_scheduler_non_video_task_cancel_unaffected(monkeypatch):
    """Non-local-video tasks preserve existing immediate _mark_cancelled behavior."""
    fake_task = SimpleNamespace(
        id=702,
        status="cancel_requested",
        provider_task_id="seedance-remote-task-999",
        provider_status="running",
        payload={},
        lease_until=None,
        next_action_at=None,
    )
    fake_db = _FakeDB(fake_task)
    marked_cancelled: list[int] = []

    async def fake_mark_cancelled(db, task):
        task.status = "cancelled"
        marked_cancelled.append(task.id)

    monkeypatch.setattr(task_scheduler, "AsyncSessionLocal", lambda: fake_db)
    monkeypatch.setattr(task_scheduler, "get_task_for_runtime", lambda db, tid: asyncio.sleep(0, result=fake_task))
    monkeypatch.setattr(task_scheduler, "_mark_cancelled", fake_mark_cancelled)
    monkeypatch.setattr(task_scheduler, "task_finalizing_window_open", lambda _t: False)

    await asyncio.wait_for(task_scheduler._run_cancel_request(702), timeout=5.0)
    assert fake_task.status == "cancelled"
    assert marked_cancelled == [702]


async def test_startup_delivery_404_does_not_renew_released_lease(tmp_path, monkeypatch, caplog):
    server = _ControlledUpstream()
    gateway, manager, route = _setup_env(tmp_path, monkeypatch, server)
    task_id = await _submit(gateway)
    server.tasks["job-1"] = {"id": "job-1", "status": "completed", "video_url": "/outputs/missing.mp4"}
    restarted = GpuLeaseManager(state_file=tmp_path / "gpu_leases.json", default_ttl_sec=30.0,
                                pid_alive_checker=lambda _pid: False)
    monkeypatch.setattr("app.services.ark.get_gpu_lease_manager", lambda: restarted)
    outcome, = await task_runtime.run_startup_gpu_lease_recovery(
        min_reconcile_interval_sec=0.0, generation_id="delivery-404")
    assert outcome["status"] == "failed"
    assert outcome["recovery_status"] == "RELEASED"
    assert outcome["lease_retained"] is False
    assert restarted.lease_for_task(task_id) is None
    assert "Lost GPU lease ownership" not in caplog.text
    assert not list((tmp_path / "delivery").glob("*.media"))
