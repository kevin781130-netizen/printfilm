"""P2-01B-C tests: EngineTerminationVerifier, Crash-Safe WAL Audit Transactions, and Multi-Process Startup Recovery Barrier."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.config import Settings
from app.schemas_routing import ResolvedModelRoute, SystemChannelAdvancedConfig, SystemModelChannel
from app.services import gpu_lease as gpu_lease_mod
from app.services.ark import ArkGateway
from app.services.gpu_lease import (
    MANUAL_RECOVERY_REQUIRED,
    RECOVERY_FAILED,
    RECOVERY_READY,
    GpuLeaseError,
    GpuLeaseManager,
    GpuLeaseTimeoutError,
    VerifiedTerminationEvidence,
)
from app.services.local_video_provider import LOCAL_VIDEO_CHANNEL_ID, LOCAL_VIDEO_TASK_PREFIX
from app.services.model_routing_config import synchronize_logical_models_with_channels

_ENDPOINT = "http://127.0.0.1:8090/v1"
_MODEL = "wan2.1-t2v"
_BACKEND_DIR = Path(__file__).resolve().parents[1]


class _ControlledEngine:
    def __init__(self) -> None:
        self.tasks: dict[str, dict[str, Any]] = {}
        self.next_id = 1
        self.poll_behavior: Any = None

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if request.method == "GET" and url.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": _MODEL}]})
        if request.method == "POST" and url.endswith("/videos/generations"):
            raw_id = f"job-{self.next_id}"
            self.next_id += 1
            self.tasks[raw_id] = {"id": raw_id, "status": "running"}
            return httpx.Response(200, json=dict(self.tasks[raw_id]))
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


def _setup(tmp_path, monkeypatch, engine: _ControlledEngine):
    from app.services.media_models import registry as reg

    monkeypatch.setattr(reg._DEFAULT_REGISTRY, "_strategies", dict(reg._DEFAULT_REGISTRY._strategies))
    manager = GpuLeaseManager(state_file=tmp_path / "gpu_leases.json", default_ttl_sec=60.0)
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
            else original_client(transport=httpx.MockTransport(engine.handler), **kwargs)
        ),
    )
    gateway = ArkGateway(settings=Settings(_env_file=None, ark_mock=False))
    monkeypatch.setattr(gateway, "_resolve_ark_route", lambda cap, model=None: route)
    monkeypatch.setattr(gateway, "_poll_route", lambda: route)
    return gateway, manager, route


async def _submit(gateway: ArkGateway) -> str:
    return await gateway.gen_video_i2v(
        "http://127.0.0.1:8000/static/frame.png",
        "neon city slow pan",
        5,
        resolution="480p",
        ratio="16:9",
        model=_MODEL,
    )


# ==================== C-A: Engine Termination Evidence Independent Verification ====================


async def test_ca_rejects_operator_free_text_and_forged_evidence(tmp_path, monkeypatch):
    """Operator-supplied dict/text or forged evidence without trusted verifier token is always rejected."""
    engine = _ControlledEngine()
    gateway, manager, _ = _setup(tmp_path, monkeypatch, engine)
    task_id = await asyncio.wait_for(_submit(gateway), timeout=5.0)
    lease = manager.lease_for_task(task_id)
    assert lease is not None

    # 1) Plain dict (operator free-text) rejected.
    with pytest.raises(GpuLeaseError, match="MANUAL_RECOVERY_REQUIRED"):
        await manager.manual_release_lease(
            lease_id=lease.lease_id,
            operator_id="admin:1",
            reason="operator claimed stopped",
            termination_evidence={"evidence_type": "engine_process_stopped", "detail": "trust me"},
            device_id=lease.device_id,
            operation_id=lease.operation_id,
            expected_task_id=task_id,
        )
    assert manager.lease_for_task(task_id) is not None

    # 2) Forged VerifiedTerminationEvidence with invalid token rejected.
    forged = VerifiedTerminationEvidence(
        lease_id=lease.lease_id,
        device_id=lease.device_id,
        operation_id=lease.operation_id,
        provider_task_id=task_id,
        upstream_status="cancelled",
        source="provider_adapter:openai-compatible.video.v1",
        endpoint=_ENDPOINT,
        verified_at=time.time(),
        expires_at=time.time() + 60.0,
        detail="forged",
        _issuer_token=object(),
    )
    with pytest.raises(GpuLeaseError, match="trusted system verifier"):
        await manager.manual_release_lease(
            lease_id=lease.lease_id,
            operator_id="admin:1",
            reason="forged token attempt",
            termination_evidence=forged,
            device_id=lease.device_id,
            operation_id=lease.operation_id,
            expected_task_id=task_id,
        )
    assert manager.lease_for_task(task_id) is not None


async def test_ca_verifier_fail_closed_on_404_unavailable_unknown_running_expired_and_renewal_race(
    tmp_path, monkeypatch
):
    """Verifier rejects 404, unavailable, UNKNOWN, RUNNING, expired evidence, identity mismatch, and post-verify renewal."""
    engine = _ControlledEngine()
    gateway, manager, _ = _setup(tmp_path, monkeypatch, engine)
    task_id = await asyncio.wait_for(_submit(gateway), timeout=5.0)
    lease = manager.lease_for_task(task_id)
    assert lease is not None

    # HTTP 404 -> unknown -> MUST fail closed.
    engine.poll_behavior = lambda raw_id, task: httpx.Response(404, text="not found")
    with pytest.raises(GpuLeaseError, match="MANUAL_RECOVERY_REQUIRED"):
        await gateway.verify_engine_termination(lease)

    # Provider unavailable / timeout -> MUST fail closed.
    engine.poll_behavior = lambda raw_id, task: httpx.ConnectError("refused")
    with pytest.raises(GpuLeaseError, match="MANUAL_RECOVERY_REQUIRED"):
        await gateway.verify_engine_termination(lease)

    engine.poll_behavior = lambda raw_id, task: httpx.ReadTimeout("timeout")
    with pytest.raises(GpuLeaseError, match="MANUAL_RECOVERY_REQUIRED"):
        await gateway.verify_engine_termination(lease)

    # Still RUNNING -> MUST fail closed.
    engine.poll_behavior = None
    with pytest.raises(GpuLeaseError, match="MANUAL_RECOVERY_REQUIRED"):
        await gateway.verify_engine_termination(lease)

    # Upstream confirms CANCELLED -> verifier issues valid evidence.
    engine.tasks["job-1"]["status"] = "cancelled"
    short_lived = await gateway.verify_engine_termination(lease, max_age_sec=0.02)
    await asyncio.sleep(0.05)

    # Expired evidence -> MUST be rejected.
    with pytest.raises(GpuLeaseError, match="expired"):
        await manager.manual_release_lease(
            lease_id=lease.lease_id,
            operator_id="admin:1",
            reason="expired evidence test",
            termination_evidence=short_lived,
            device_id=lease.device_id,
            operation_id=lease.operation_id,
            expected_task_id=task_id,
        )
    assert manager.lease_for_task(task_id) is not None

    # Fresh evidence, but lease is renewed as confirmed_alive AFTER verified_at -> MUST be rejected.
    fresh = await gateway.verify_engine_termination(lease, max_age_sec=30.0)
    await asyncio.sleep(0.02)
    await manager.renew_upstream_lease(
        lease.lease_id,
        upstream_state="running",
        retention_reason="upstream_running",
        confirmed_alive=True,
    )
    with pytest.raises(GpuLeaseError, match="renewed as active"):
        await manager.manual_release_lease(
            lease_id=lease.lease_id,
            operator_id="admin:1",
            reason="stale verify vs renewal race",
            termination_evidence=fresh,
            device_id=lease.device_id,
            operation_id=lease.operation_id,
            expected_task_id=task_id,
        )
    assert manager.lease_for_task(task_id) is not None


# ==================== C-B: Crash-Safe Audit Transaction ====================


async def test_cb_audit_prepare_write_and_fsync_failure_leave_lease_untouched(tmp_path, monkeypatch):
    """Audit PREPARE write failure or fsync failure must abort before mutating lease state."""
    engine = _ControlledEngine()
    gateway, manager, _ = _setup(tmp_path, monkeypatch, engine)
    task_id = await asyncio.wait_for(_submit(gateway), timeout=5.0)
    lease = manager.lease_for_task(task_id)
    assert lease is not None

    engine.tasks["job-1"]["status"] = "cancelled"
    evidence = await gateway.verify_engine_termination(lease)

    # 1) PREPARE write fails.
    original_append = manager._append_audit_record_durable

    def fail_prepare(rec):
        if rec.get("phase") == "PREPARED":
            raise OSError("audit prepare write failed")
        return original_append(rec)

    monkeypatch.setattr(manager, "_append_audit_record_durable", fail_prepare)
    with pytest.raises(OSError, match="audit prepare write failed"):
        await manager.manual_release_lease(
            lease_id=lease.lease_id,
            operator_id="admin:1",
            reason="prepare fail test",
            termination_evidence=evidence,
            device_id=lease.device_id,
            operation_id=lease.operation_id,
            expected_task_id=task_id,
        )
    assert manager.lease_for_task(task_id) is not None
    monkeypatch.setattr(manager, "_append_audit_record_durable", original_append)

    # 2) os.fsync fails during PREPARE.
    monkeypatch.setattr(gpu_lease_mod.os, "fsync", lambda _fd: (_ for _ in ()).throw(OSError("fsync I/O error")))
    with pytest.raises(OSError, match="fsync I/O error"):
        await manager.manual_release_lease(
            lease_id=lease.lease_id,
            operator_id="admin:1",
            reason="fsync fail test",
            termination_evidence=evidence,
            device_id=lease.device_id,
            operation_id=lease.operation_id,
            expected_task_id=task_id,
        )
    assert manager.lease_for_task(task_id) is not None


async def test_cb_commit_failure_blocks_device_until_restart_recovers_commit_and_prevents_duplicates(
    tmp_path, monkeypatch
):
    """COMMIT failure never reports success, keeps device fail-closed, recovers COMMIT on restart, prevents duplicate release."""
    engine = _ControlledEngine()
    gateway, manager, _ = _setup(tmp_path, monkeypatch, engine)
    task_id = await asyncio.wait_for(_submit(gateway), timeout=5.0)
    lease = manager.lease_for_task(task_id)
    assert lease is not None

    engine.tasks["job-1"]["status"] = "cancelled"
    evidence = await gateway.verify_engine_termination(lease)

    original_append = manager._append_audit_record_durable

    def fail_commit(rec):
        if rec.get("phase") == "COMMITTED":
            raise OSError("audit commit write failed")
        return original_append(rec)

    monkeypatch.setattr(manager, "_append_audit_record_durable", fail_commit)

    # Phase 3 COMMIT fails -> must raise (never report success).
    with pytest.raises(OSError, match="audit commit write failed"):
        await manager.manual_release_lease(
            lease_id=lease.lease_id,
            operator_id="admin:1",
            reason="commit fail test",
            termination_evidence=evidence,
            device_id=lease.device_id,
            operation_id=lease.operation_id,
            expected_task_id=task_id,
        )

    # WAL has PREPARED, no COMMITTED yet, and state file holds pending_audit_commits blocking the device.
    raw_state = json.loads((tmp_path / "gpu_leases.json").read_text(encoding="utf-8"))
    assert len(raw_state.get("pending_audit_commits", {})) == 1
    assert any(rec["phase"] == "PREPARED" for rec in manager.audit_records())
    assert not any(rec["phase"] == "COMMITTED" for rec in manager.audit_records())

    # While audit disk is still failing, a second worker CANNOT acquire the GPU (fail-closed!).
    with pytest.raises(OSError, match="audit commit write failed"):
        await manager.acquire_lease(
            task_id="worker-b",
            operation_id="worker-b-op",
            engine=LOCAL_VIDEO_CHANNEL_ID,
            model_id=_MODEL,
            capability="video",
            wait_timeout_sec=0.05,
        )

    # Simulate restart after audit disk recovers: new manager recovers pending COMMITTED entry.
    restarted = GpuLeaseManager(state_file=tmp_path / "gpu_leases.json", default_ttl_sec=60.0)
    recovered = restarted.reconcile_audit_transactions()
    assert len(recovered) == 1
    assert recovered[0]["phase"] == "COMMITTED"
    assert recovered[0]["recovered"] is True
    assert recovered[0]["lease_id"] == lease.lease_id

    # Duplicate release on same lease_id MUST be rejected without writing duplicate COMMITTED records.
    with pytest.raises(GpuLeaseError, match="already released"):
        await restarted.manual_release_lease(
            lease_id=lease.lease_id,
            operator_id="admin:1",
            reason="duplicate release attempt",
            termination_evidence=evidence,
            device_id=lease.device_id,
            operation_id=lease.operation_id,
            expected_task_id=task_id,
        )
    committed = [rec for rec in restarted.audit_records() if rec.get("phase") == "COMMITTED"]
    assert len(committed) == 1

    # Now GPU is cleanly available to next worker.
    next_lease = await restarted.acquire_lease(
        task_id="worker-b-after-recovery",
        operation_id="worker-b-op-2",
        engine=LOCAL_VIDEO_CHANNEL_ID,
        model_id=_MODEL,
        capability="video",
        wait_timeout_sec=0.2,
    )
    try:
        assert next_lease.task_id == "worker-b-after-recovery"
    finally:
        await restarted.release_lease(next_lease.lease_id, status="released", reason="cleanup")


async def test_cb_crash_after_prepare_before_state_update_recovers_aborted_and_keeps_lease(
    tmp_path, monkeypatch
):
    """If process crashes after Phase 1 PREPARED before Phase 2 state update, restart marks ABORTED and keeps lease."""
    engine = _ControlledEngine()
    gateway, manager, _ = _setup(tmp_path, monkeypatch, engine)
    task_id = await asyncio.wait_for(_submit(gateway), timeout=5.0)
    lease = manager.lease_for_task(task_id)
    assert lease is not None

    # Simulate an incomplete PREPARED WAL entry left behind by a crash before Phase 2.
    audit_file = tmp_path / "gpu_leases.json.audit.jsonl"
    prep = {
        "tx_id": "audit-tx-crashed01",
        "phase": "PREPARED",
        "operator_id": "admin:1",
        "operated_at": time.time(),
        "lease_id": lease.lease_id,
        "task_id": lease.task_id,
        "operation_id": lease.operation_id,
        "device_id": lease.device_id,
        "reason": "mid-tx crash",
        "termination_evidence": {"upstream_status": "cancelled"},
        "outcome": "prepared",
    }
    audit_file.write_text(json.dumps(prep) + "\n", encoding="utf-8")

    restarted = GpuLeaseManager(state_file=tmp_path / "gpu_leases.json", default_ttl_sec=60.0)
    recovered = restarted.reconcile_audit_transactions()
    assert len(recovered) == 1
    assert recovered[0]["tx_id"] == "audit-tx-crashed01"
    assert recovered[0]["phase"] == "ABORTED"
    assert recovered[0]["recovered"] is True
    # Original lease MUST still be active and protected.
    assert restarted.lease_for_task(task_id) is not None


async def test_cb_concurrent_release_and_renewal_atomic_race(tmp_path, monkeypatch):
    """Concurrent manual release and upstream renewal serialize cleanly under cross-process transaction lock."""
    engine = _ControlledEngine()
    gateway, manager1, _ = _setup(tmp_path, monkeypatch, engine)
    manager2 = GpuLeaseManager(state_file=tmp_path / "gpu_leases.json", default_ttl_sec=60.0)
    task_id = await asyncio.wait_for(_submit(gateway), timeout=5.0)
    lease = manager1.lease_for_task(task_id)
    assert lease is not None

    engine.tasks["job-1"]["status"] = "cancelled"
    evidence = await gateway.verify_engine_termination(lease)

    results = await asyncio.gather(
        manager1.manual_release_lease(
            lease_id=lease.lease_id,
            operator_id="admin:1",
            reason="concurrent race test",
            termination_evidence=evidence,
            device_id=lease.device_id,
            operation_id=lease.operation_id,
            expected_task_id=task_id,
        ),
        manager2.renew_upstream_lease(
            lease.lease_id,
            upstream_state="running",
            retention_reason="upstream_running",
            confirmed_alive=True,
        ),
        return_exceptions=True,
    )
    # Exactly one wins and the other fails cleanly with GpuLeaseError (no corruption, no double-ownership).
    errors = [item for item in results if isinstance(item, Exception)]
    assert len(errors) == 1
    assert isinstance(errors[0], GpuLeaseError)


# ==================== C-C: Multi-Worker Startup Recovery Barrier (Real Subprocesses) ====================


def _run_worker_subprocess(script: str, env_extra: dict[str, str]) -> subprocess.Popen:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(_BACKEND_DIR) + os.pathsep + env.get("PYTHONPATH", "")
    env.update(env_extra)
    return subprocess.Popen(
        [sys.executable, "-c", script],
        cwd=str(_BACKEND_DIR),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def test_cc_real_subprocesses_worker_b_waits_for_worker_a_and_blocks_early_gpu_tasks(tmp_path):
    """Real multi-process test: Worker B waits for Worker A's recovery, rejects early GPU tasks, then becomes READY."""
    state_file = tmp_path / "gpu_leases.json"
    marker_a_started = tmp_path / "a_started.flag"
    gen_id = "subproc-gen-normal-1"

    worker_a_code = f"""
import asyncio, json, time
from pathlib import Path
from app.services.gpu_lease import GpuLeaseManager

async def main():
    mgr = GpuLeaseManager(state_file=Path({str(state_file)!r}))
    async def delayed_recover():
        Path({str(marker_a_started)!r}).write_text("started", encoding="utf-8")
        await asyncio.sleep(1.0)
        return [{{"task_id": "local-video:sub-1", "status": "running"}}]
    res = await mgr.coordinate_startup_recovery(delayed_recover, generation_id={gen_id!r}, wait_timeout_sec=5.0)
    print(json.dumps({{"worker": "A", "result": res, "finished_at": time.time()}}))

asyncio.run(main())
"""

    worker_b_code = f"""
import asyncio, json, time
from pathlib import Path
from app.services.gpu_lease import GpuLeaseManager, GpuLeaseError

async def main():
    mgr = GpuLeaseManager(state_file=Path({str(state_file)!r}))
    # Attempt to acquire a GPU video lease BEFORE recovery finishes: MUST be rejected!
    early_blocked = False
    try:
        await mgr.acquire_lease(
            task_id="local-video:early-b",
            operation_id="op-early-b",
            engine="local-video",
            model_id="wan2.1",
            capability="video",
            wait_timeout_sec=0.1,
        )
    except GpuLeaseError as exc:
        early_blocked = "GPU_RECOVERY_NOT_READY" in str(exc)

    ran_destructive_recovery = False
    async def should_not_run():
        nonlocal ran_destructive_recovery
        ran_destructive_recovery = True
        return []

    t0 = time.monotonic()
    res = await mgr.coordinate_startup_recovery(should_not_run, generation_id={gen_id!r}, wait_timeout_sec=5.0)
    waited = time.monotonic() - t0
    ready_at = time.time()

    # After READY, Worker B can now acquire a GPU video lease cleanly.
    lease = await mgr.acquire_lease(
        task_id="local-video:after-ready-b",
        operation_id="op-after-ready-b",
        engine="local-video",
        model_id="wan2.1",
        capability="video",
        wait_timeout_sec=1.0,
    )
    await mgr.release_lease(lease.lease_id, status="released", reason="cleanup")
    print(json.dumps({{
        "worker": "B",
        "early_blocked": early_blocked,
        "ran_destructive_recovery": ran_destructive_recovery,
        "waited_sec": round(waited, 3),
        "ready_at": ready_at,
        "result": res,
    }}))

asyncio.run(main())
"""

    proc_a = _run_worker_subprocess(worker_a_code, {})
    proc_b = None
    try:
        # Wait until Worker A has entered IN_PROGRESS and holds the OS recovery lock.
        deadline = time.monotonic() + 5.0
        while not marker_a_started.exists():
            assert time.monotonic() < deadline, "Worker A failed to enter recovery"
            time.sleep(0.02)

        proc_b = _run_worker_subprocess(worker_b_code, {})
        out_a, err_a = proc_a.communicate(timeout=10)
        out_b, err_b = proc_b.communicate(timeout=10)
        assert proc_a.returncode == 0, f"Worker A failed: {err_a}"
        assert proc_b.returncode == 0, f"Worker B failed: {err_b}"

        data_a = json.loads(out_a.strip().splitlines()[-1])
        data_b = json.loads(out_b.strip().splitlines()[-1])

        assert data_a["result"]["state"] == RECOVERY_READY
        assert data_a["result"]["role"] == "leader"
        assert data_b["early_blocked"] is True
        assert data_b["ran_destructive_recovery"] is False
        assert data_b["result"]["state"] == RECOVERY_READY
        assert data_b["result"]["role"] == "follower"
        assert data_b["waited_sec"] >= 0.2
        assert data_b["ready_at"] >= data_a["finished_at"] - 0.05
    finally:
        for proc in (proc_a, proc_b):
            if proc is not None and proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)


def test_cc_real_subprocesses_worker_b_takes_over_after_worker_a_crash(tmp_path):
    """Real multi-process crash test: Worker A killed mid-recovery -> OS releases lock -> Worker B safely takes over."""
    state_file = tmp_path / "gpu_leases.json"
    marker_a_locked = tmp_path / "a_locked.flag"
    gen_id = "subproc-gen-crash-1"

    worker_a_code = f"""
import asyncio
from pathlib import Path
from app.services.gpu_lease import GpuLeaseManager

async def main():
    mgr = GpuLeaseManager(state_file=Path({str(state_file)!r}))
    async def hang_until_killed():
        Path({str(marker_a_locked)!r}).write_text("locked", encoding="utf-8")
        await asyncio.sleep(30.0)
        return []
    await mgr.coordinate_startup_recovery(hang_until_killed, generation_id={gen_id!r}, wait_timeout_sec=5.0)

asyncio.run(main())
"""

    worker_b_code = f"""
import asyncio, json
from pathlib import Path
from app.services.gpu_lease import GpuLeaseManager

async def main():
    mgr = GpuLeaseManager(state_file=Path({str(state_file)!r}))
    took_over = False
    async def takeover_recover():
        nonlocal took_over
        took_over = True
        return [{{"task_id": "local-video:recovered-by-b", "status": "succeeded"}}]
    res = await mgr.coordinate_startup_recovery(takeover_recover, generation_id={gen_id!r}, wait_timeout_sec=5.0)
    print(json.dumps({{"took_over": took_over, "result": res}}))

asyncio.run(main())
"""

    proc_a = _run_worker_subprocess(worker_a_code, {})
    proc_b = None
    try:
        deadline = time.monotonic() + 5.0
        while not marker_a_locked.exists():
            assert time.monotonic() < deadline, "Worker A failed to acquire recovery lock"
            time.sleep(0.02)

        proc_b = _run_worker_subprocess(worker_b_code, {})
        time.sleep(0.15)
        # Abruptly kill Worker A while holding recovery lock.
        proc_a.kill()
        proc_a.wait(timeout=5)

        out_b, err_b = proc_b.communicate(timeout=10)
        assert proc_b.returncode == 0, f"Worker B failed after Worker A crash: {err_b}"
        data_b = json.loads(out_b.strip().splitlines()[-1])
        assert data_b["took_over"] is True
        assert data_b["result"]["state"] == RECOVERY_READY
        assert data_b["result"]["role"] == "leader"
    finally:
        for proc in (proc_a, proc_b):
            if proc is not None and proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)


def test_cc_real_subprocesses_recovery_failure_blocks_gpu_video_on_all_workers_only(tmp_path):
    """Real multi-process failure test: recovery failure blocks GPU video on all workers while allowing non-GPU work."""
    state_file = tmp_path / "gpu_leases.json"
    gen_id = "subproc-gen-fail-1"

    worker_a_code = f"""
import asyncio, json
from pathlib import Path
from app.services.gpu_lease import GpuLeaseManager, GpuLeaseError

async def main():
    mgr = GpuLeaseManager(state_file=Path({str(state_file)!r}))
    async def failing_recover():
        raise RuntimeError("corrupt upstream recovery state")
    res = await mgr.coordinate_startup_recovery(failing_recover, generation_id={gen_id!r}, wait_timeout_sec=5.0)
    video_blocked = False
    try:
        await mgr.acquire_lease(
            task_id="local-video:fail-a",
            operation_id="op-fail-a",
            engine="local-video",
            model_id="wan2.1",
            capability="video",
            wait_timeout_sec=0.1,
        )
    except GpuLeaseError as exc:
        video_blocked = "GPU_RECOVERY_NOT_READY" in str(exc)
    print(json.dumps({{"result": res, "video_blocked": video_blocked}}))

asyncio.run(main())
"""

    worker_b_code = f"""
import asyncio, json
from pathlib import Path
from app.services.gpu_lease import GpuLeaseManager, GpuLeaseError

async def main():
    mgr = GpuLeaseManager(state_file=Path({str(state_file)!r}))
    async def should_not_override():
        return []
    res = await mgr.coordinate_startup_recovery(should_not_override, generation_id={gen_id!r}, wait_timeout_sec=5.0)
    video_blocked = False
    try:
        await mgr.acquire_lease(
            task_id="local-video:fail-b",
            operation_id="op-fail-b",
            engine="local-video",
            model_id="wan2.1",
            capability="video",
            wait_timeout_sec=0.1,
        )
    except GpuLeaseError as exc:
        video_blocked = "GPU_RECOVERY_NOT_READY" in str(exc)

    # Non-GPU-video operations are NOT blocked by video recovery failure.
    mgr.assert_recovery_ready(capability="text", engine="openai-text")
    print(json.dumps({{"result": res, "video_blocked": video_blocked, "non_gpu_ok": True}}))

asyncio.run(main())
"""

    proc_a = _run_worker_subprocess(worker_a_code, {})
    proc_b = None
    try:
        out_a, err_a = proc_a.communicate(timeout=10)
        assert proc_a.returncode == 0, f"Worker A failed: {err_a}"
        data_a = json.loads(out_a.strip().splitlines()[-1])
        assert data_a["result"]["state"] == RECOVERY_FAILED
        assert data_a["result"]["ready"] is False
        assert data_a["video_blocked"] is True

        proc_b = _run_worker_subprocess(worker_b_code, {})
        out_b, err_b = proc_b.communicate(timeout=10)
        assert proc_b.returncode == 0, f"Worker B failed: {err_b}"
        data_b = json.loads(out_b.strip().splitlines()[-1])
        assert data_b["result"]["state"] == RECOVERY_FAILED
        assert data_b["result"]["ready"] is False
        assert data_b["video_blocked"] is True
        assert data_b["non_gpu_ok"] is True
    finally:
        for proc in (proc_a, proc_b):
            if proc is not None and proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)


# ---------------------------------------------------------------------------
# P2-01B-C Security Audit Blocker Regression Tests
# ---------------------------------------------------------------------------


async def test_wal_corrupt_line_fails_closed_and_blocks_release(tmp_path, monkeypatch):
    """[Audit HIGH #1] Corrupt JSON line in .audit.jsonl must raise GpuLeaseError (fail-closed),
    not silently skip — preventing duplicate COMMITTED writes or missed dedup checks."""
    engine = _ControlledEngine()
    gateway, manager, _ = _setup(tmp_path, monkeypatch, engine)
    task_id = await asyncio.wait_for(_submit(gateway), timeout=5.0)
    lease = manager.lease_for_task(task_id)
    assert lease is not None

    # Write a valid PREPARED record then corrupt the WAL with a truncated JSON line.
    audit_file = tmp_path / "gpu_leases.json.audit.jsonl"
    audit_file.write_text(
        json.dumps({"tx_id": "audit-tx-test001", "phase": "PREPARED", "lease_id": lease.lease_id}) + "\n"
        + '{"tx_id": "audit-tx-corrupt", "phase": "COMMIT',  # truncated / invalid JSON
        encoding="utf-8",
    )

    # _load_all_audit_records_unlocked must now raise GpuLeaseError on corrupt line.
    with pytest.raises(GpuLeaseError, match="Corrupt GPU audit WAL"):
        manager.reconcile_audit_transactions()

    # manual_release_lease also fails closed (reconcile runs first inside the transaction).
    engine.tasks["job-1"]["status"] = "cancelled"
    evidence = await gateway.verify_engine_termination(lease)
    with pytest.raises(GpuLeaseError, match="Corrupt GPU audit WAL"):
        await manager.manual_release_lease(
            lease_id=lease.lease_id,
            operator_id="admin:1",
            reason="corrupt wal test",
            termination_evidence=evidence,
            device_id=lease.device_id,
            operation_id=lease.operation_id,
            expected_task_id=task_id,
        )
    # Lease is still intact — no silent release.
    assert manager.lease_for_task(task_id) is not None

    # Repair the WAL and verify recovery works.
    audit_file.write_text(
        json.dumps({"tx_id": "audit-tx-test001", "phase": "PREPARED", "lease_id": lease.lease_id}) + "\n",
        encoding="utf-8",
    )
    recovered = manager.reconcile_audit_transactions()
    assert any(r.get("tx_id") == "audit-tx-test001" and r.get("phase") == "ABORTED" for r in recovered)


async def test_wal_non_dict_line_fails_closed(tmp_path, monkeypatch):
    """[Audit HIGH #1] A valid JSON line that is not a dict (e.g. a bare array) must also fail-closed."""
    engine = _ControlledEngine()
    gateway, manager, _ = _setup(tmp_path, monkeypatch, engine)

    audit_file = tmp_path / "gpu_leases.json.audit.jsonl"
    audit_file.write_text('[1, 2, 3]\n', encoding="utf-8")

    with pytest.raises(GpuLeaseError, match="expected JSON object"):
        manager.reconcile_audit_transactions()


async def test_multi_worker_generation_convergence_without_env_var(tmp_path, monkeypatch):
    """[Audit HIGH #2] When FILMPRINT_RECOVERY_GENERATION_ID is unset, workers adopt the existing
    recovery state's generation_id instead of generating per-PID IDs."""
    from app.services.tasks import runtime as task_runtime

    manager = GpuLeaseManager(state_file=tmp_path / "gpu_leases.json", default_ttl_sec=60.0)
    monkeypatch.setattr("app.services.gpu_lease.get_gpu_lease_manager", lambda: manager)

    # Ensure env var is NOT set.
    monkeypatch.delenv("FILMPRINT_RECOVERY_GENERATION_ID", raising=False)
    # Reset the module-level cache.
    monkeypatch.setattr(task_runtime, "_STARTUP_RECOVERY_GENERATION_ID", None)

    # Worker A writes recovery state with a known generation.
    gen_a = "rec-gen-shared-boot-001"
    manager.mark_startup_recovery_pending(generation_id=gen_a)
    state = manager.read_recovery_state()
    assert state is not None and state["generation_id"] == gen_a

    # Worker B (simulated: same process, fresh call) must adopt the existing generation.
    gen_b = task_runtime._current_startup_generation_id()
    assert gen_b == gen_a, f"Worker B should adopt '{gen_a}' but got '{gen_b}'"


async def test_multi_worker_generation_fallback_when_no_state_exists(tmp_path, monkeypatch):
    """[Audit HIGH #2] When no recovery state exists yet and env var is unset, the fallback
    generates a process-local ID (single-worker or first-boot scenario)."""
    from app.services.tasks import runtime as task_runtime

    manager = GpuLeaseManager(state_file=tmp_path / "gpu_leases.json", default_ttl_sec=60.0)
    monkeypatch.setattr("app.services.gpu_lease.get_gpu_lease_manager", lambda: manager)
    monkeypatch.delenv("FILMPRINT_RECOVERY_GENERATION_ID", raising=False)
    monkeypatch.setattr(task_runtime, "_STARTUP_RECOVERY_GENERATION_ID", None)

    # No recovery state file exists yet.
    assert manager.read_recovery_state() is None

    gen = task_runtime._current_startup_generation_id()
    assert gen.startswith("boot-")
    assert str(os.getpid()) in gen


async def test_wal_schema_invalid_missing_tx_id_or_phase_fails_closed(tmp_path, monkeypatch):
    """WAL record missing required tx_id or containing an unknown phase must fail-closed."""
    engine = _ControlledEngine()
    gateway, manager, _ = _setup(tmp_path, monkeypatch, engine)
    audit_file = tmp_path / "gpu_leases.json.audit.jsonl"

    audit_file.write_text(json.dumps({"phase": "COMMITTED"}) + "\n", encoding="utf-8")
    with pytest.raises(GpuLeaseError, match="missing non-empty tx_id"):
        manager.reconcile_audit_transactions()

    audit_file.write_text(
        json.dumps({"tx_id": "audit-tx-badphase", "phase": "BOGUS"}) + "\n",
        encoding="utf-8",
    )
    with pytest.raises(GpuLeaseError, match="invalid phase"):
        manager.reconcile_audit_transactions()


async def test_cb_phase4_pending_clear_failure_recovers_without_duplicate_committed(
    tmp_path, monkeypatch
):
    """If Phase 4 fails while clearing pending_audit_commits after COMMITTED, restart clears pending without writing a second COMMITTED."""
    engine = _ControlledEngine()
    gateway, manager, _ = _setup(tmp_path, monkeypatch, engine)
    task_id = await asyncio.wait_for(_submit(gateway), timeout=5.0)
    lease = manager.lease_for_task(task_id)
    assert lease is not None

    engine.tasks["job-1"]["status"] = "cancelled"
    evidence = await gateway.verify_engine_termination(lease)

    original_persist = manager._persist_state_unlocked
    persist_calls = {"count": 0}

    def fail_on_phase4_clear():
        persist_calls["count"] += 1
        # Call 1 = Phase 2 (remove lease + add pending_audit_commits); Call 2 = Phase 4 (clear pending)
        if persist_calls["count"] == 2:
            raise OSError("disk full during phase4 clear")
        return original_persist()

    monkeypatch.setattr(manager, "_persist_state_unlocked", fail_on_phase4_clear)
    with pytest.raises(OSError, match="disk full during phase4 clear"):
        await manager.manual_release_lease(
            lease_id=lease.lease_id,
            operator_id="admin:1",
            reason="phase4 clear failure test",
            termination_evidence=evidence,
            device_id=lease.device_id,
            operation_id=lease.operation_id,
            expected_task_id=task_id,
        )

    # COMMITTED is already on disk, and pending_audit_commits still guards the device.
    raw_state = json.loads((tmp_path / "gpu_leases.json").read_text(encoding="utf-8"))
    assert len(raw_state.get("pending_audit_commits", {})) == 1
    committed_before = [r for r in manager.audit_records() if r.get("phase") == "COMMITTED"]
    assert len(committed_before) == 1

    # Restarted manager reconciles pending_audit_commits WITHOUT appending a duplicate COMMITTED.
    restarted = GpuLeaseManager(state_file=tmp_path / "gpu_leases.json", default_ttl_sec=60.0)
    recovered = restarted.reconcile_audit_transactions()
    assert recovered == []
    raw_after = json.loads((tmp_path / "gpu_leases.json").read_text(encoding="utf-8"))
    assert raw_after.get("pending_audit_commits", {}) == {}
    committed_after = [r for r in restarted.audit_records() if r.get("phase") == "COMMITTED"]
    assert len(committed_after) == 1


async def test_ca_same_tick_renewal_blocked_by_state_revision(tmp_path, monkeypatch):
    """Even when wall-clock time.time() returns the exact same timestamp (Windows 15.6ms tick), state_revision blocks post-verify renewal race."""
    engine = _ControlledEngine()
    gateway, manager, _ = _setup(tmp_path, monkeypatch, engine)
    task_id = await asyncio.wait_for(_submit(gateway), timeout=5.0)
    lease = manager.lease_for_task(task_id)
    assert lease is not None

    frozen_now = 1_765_000_000.0
    monkeypatch.setattr(gpu_lease_mod.time, "time", lambda: frozen_now)

    engine.tasks["job-1"]["status"] = "cancelled"
    evidence = await gateway.verify_engine_termination(lease, max_age_sec=30.0)
    assert evidence.lease_revision == lease.state_revision

    # Renewal occurs on the exact same wall-clock timestamp.
    await manager.renew_upstream_lease(
        lease.lease_id,
        upstream_state="running",
        retention_reason="same_tick_renewal",
        confirmed_alive=True,
        now=frozen_now,
    )
    with pytest.raises(GpuLeaseError, match="revision mismatch"):
        await manager.manual_release_lease(
            lease_id=lease.lease_id,
            operator_id="admin:1",
            reason="same-tick renewal race",
            termination_evidence=evidence,
            device_id=lease.device_id,
            operation_id=lease.operation_id,
            expected_task_id=task_id,
        )
    assert manager.lease_for_task(task_id) is not None


def test_cb_real_subprocesses_concurrent_manual_release_no_duplicate_commit(tmp_path):
    """Two independent OS processes racing manual_release_lease on the same lease produce exactly 1 COMMITTED audit entry."""
    state_file = tmp_path / "gpu_leases.json"
    ready_file = tmp_path / "go.flag"

    async def _seed():
        mgr = GpuLeaseManager(state_file=state_file, default_ttl_sec=60.0)
        lease = await mgr.acquire_lease(
            task_id="local-video:race-job-1",
            operation_id="op-race-1",
            engine=LOCAL_VIDEO_CHANNEL_ID,
            model_id=_MODEL,
            capability="video",
        )
        bound = await mgr.bind_upstream_task(
            lease,
            "local-video:race-job-1",
            _ENDPOINT,
            upstream_state="unknown",
            retention_reason="test_race",
        )
        return bound

    bound = asyncio.run(_seed())

    worker_script = f"""
import asyncio, json, time
from pathlib import Path
from app.services.gpu_lease import GpuLeaseManager, GpuLeaseError, VerifiedTerminationEvidence

async def main():
    mgr = GpuLeaseManager(state_file=Path({str(state_file)!r}))
    ev = VerifiedTerminationEvidence.issue(
        lease_id={bound.lease_id!r},
        device_id={bound.device_id!r},
        operation_id={bound.operation_id!r},
        provider_task_id={bound.task_id!r},
        upstream_status="cancelled",
        source="provider_adapter:openai-compatible.video.v1",
        endpoint={_ENDPOINT!r},
        detail="concurrent multiprocess test",
        lease_revision={bound.state_revision!r},
    )
    while not Path({str(ready_file)!r}).exists():
        time.sleep(0.005)
    try:
        rec = await mgr.manual_release_lease(
            lease_id={bound.lease_id!r},
            operator_id="admin:race",
            reason="multiprocess race release",
            termination_evidence=ev,
            device_id={bound.device_id!r},
            operation_id={bound.operation_id!r},
            expected_task_id={bound.task_id!r},
        )
        print(json.dumps({{"ok": True, "tx_id": rec["tx_id"]}}))
    except GpuLeaseError as exc:
        print(json.dumps({{"ok": False, "error": str(exc)}}))

asyncio.run(main())
"""
    proc1 = _run_worker_subprocess(worker_script, {})
    proc2 = _run_worker_subprocess(worker_script, {})
    try:
        time.sleep(0.15)
        ready_file.write_text("go", encoding="utf-8")
        out1, err1 = proc1.communicate(timeout=10)
        out2, err2 = proc2.communicate(timeout=10)
        assert proc1.returncode == 0, f"proc1 failed: {err1}"
        assert proc2.returncode == 0, f"proc2 failed: {err2}"
        r1 = json.loads(out1.strip().splitlines()[-1])
        r2 = json.loads(out2.strip().splitlines()[-1])
        successes = [r for r in (r1, r2) if r["ok"]]
        failures = [r for r in (r1, r2) if not r["ok"]]
        assert len(successes) == 1
        assert len(failures) == 1
        mgr_check = GpuLeaseManager(state_file=state_file)
        committed = [r for r in mgr_check.audit_records() if r.get("phase") == "COMMITTED"]
        assert len(committed) == 1
    finally:
        for proc in (proc1, proc2):
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)


def test_cc_real_subprocesses_restart_after_exited_ready_does_not_skip_recovery(tmp_path):
    """After Boot #1 exits with READY on disk, Boot #2 (without env var) MUST NOT adopt stale READY and MUST re-run recovery."""
    state_file = tmp_path / "gpu_leases.json"

    boot_script = f"""
import asyncio, json, os
from pathlib import Path
from app.services.gpu_lease import GpuLeaseManager

async def main():
    os.environ.pop("FILMPRINT_RECOVERY_GENERATION_ID", None)
    mgr = GpuLeaseManager(state_file=Path({str(state_file)!r}))
    mgr.mark_startup_recovery_pending()
    ran = False
    async def recover():
        nonlocal ran
        ran = True
        return [{{"pid": os.getpid()}}]
    res = await mgr.coordinate_startup_recovery(recover, generation_id=None, wait_timeout_sec=5.0)
    print(json.dumps({{"pid": os.getpid(), "ran": ran, "result": res}}))

asyncio.run(main())
"""
    proc1 = _run_worker_subprocess(boot_script, {})
    try:
        out1, err1 = proc1.communicate(timeout=10)
        assert proc1.returncode == 0, f"Boot 1 failed: {err1}"
        d1 = json.loads(out1.strip().splitlines()[-1])
        assert d1["ran"] is True
        assert d1["result"]["state"] == RECOVERY_READY
        assert d1["result"]["role"] == "leader"
    finally:
        if proc1.poll() is None:
            proc1.kill()
            proc1.wait(timeout=5)

    # Boot #1 process has now exited. Boot #2 starts fresh without env var.
    proc2 = _run_worker_subprocess(boot_script, {})
    try:
        out2, err2 = proc2.communicate(timeout=10)
        assert proc2.returncode == 0, f"Boot 2 failed: {err2}"
        d2 = json.loads(out2.strip().splitlines()[-1])
        assert d2["ran"] is True, "Boot #2 MUST NOT skip startup recovery by adopting exited Boot #1's READY state!"
        assert d2["result"]["state"] == RECOVERY_READY
        assert d2["result"]["role"] == "leader"
        assert d2["result"]["generation_id"] != d1["result"]["generation_id"]
    finally:
        if proc2.poll() is None:
            proc2.kill()
            proc2.wait(timeout=5)


def test_cc_real_subprocesses_concurrent_boot_without_env_var_converges(tmp_path):
    """Two peer workers under the same supervisor starting without FILMPRINT_RECOVERY_GENERATION_ID converge on one generation."""
    state_file = tmp_path / "gpu_leases.json"
    marker_a = tmp_path / "a_started.flag"
    release_a = tmp_path / "a_release.flag"

    worker_a_code = f"""
import asyncio, json, os, time
from pathlib import Path
from app.services.gpu_lease import GpuLeaseManager

async def main():
    os.environ.pop("FILMPRINT_RECOVERY_GENERATION_ID", None)
    mgr = GpuLeaseManager(state_file=Path({str(state_file)!r}))
    mgr.mark_startup_recovery_pending()
    async def slow_recover():
        Path({str(marker_a)!r}).write_text("started", encoding="utf-8")
        await asyncio.sleep(0.5)
        return [{{"task_id": "local-video:boot-1", "status": "running"}}]
    res = await mgr.coordinate_startup_recovery(slow_recover, generation_id=None, wait_timeout_sec=5.0)
    # Keep Worker A alive until Worker B finishes checking live peer convergence.
    deadline = time.monotonic() + 5.0
    while not Path({str(release_a)!r}).exists() and time.monotonic() < deadline:
        await asyncio.sleep(0.02)
    print(json.dumps({{"result": res}}))

asyncio.run(main())
"""
    worker_b_code = f"""
import asyncio, json, os
from pathlib import Path
from app.services.gpu_lease import GpuLeaseManager

async def main():
    os.environ.pop("FILMPRINT_RECOVERY_GENERATION_ID", None)
    mgr = GpuLeaseManager(state_file=Path({str(state_file)!r}))
    mgr.mark_startup_recovery_pending()
    ran = False
    async def should_not_run():
        nonlocal ran
        ran = True
        return []
    res = await mgr.coordinate_startup_recovery(should_not_run, generation_id=None, wait_timeout_sec=5.0)
    Path({str(release_a)!r}).write_text("done", encoding="utf-8")
    print(json.dumps({{"ran": ran, "result": res}}))

asyncio.run(main())
"""
    proc_a = _run_worker_subprocess(worker_a_code, {})
    proc_b = None
    try:
        deadline = time.monotonic() + 5.0
        while not marker_a.exists():
            assert time.monotonic() < deadline, "Worker A did not enter recovery"
            time.sleep(0.02)
        proc_b = _run_worker_subprocess(worker_b_code, {})
        out_b, err_b = proc_b.communicate(timeout=10)
        out_a, err_a = proc_a.communicate(timeout=10)
        assert proc_a.returncode == 0, f"Worker A failed: {err_a}"
        assert proc_b.returncode == 0, f"Worker B failed: {err_b}"
        da = json.loads(out_a.strip().splitlines()[-1])
        db = json.loads(out_b.strip().splitlines()[-1])
        assert da["result"]["role"] == "leader"
        assert db["result"]["role"] == "follower"
        assert db["ran"] is False
        assert db["result"]["generation_id"] == da["result"]["generation_id"]
    finally:
        release_a.write_text("cleanup", encoding="utf-8")
        for proc in (proc_a, proc_b):
            if proc is not None and proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)


def test_cc_recovery_timeout_blocks_gpu_video_fail_closed(tmp_path):
    """When Follower times out waiting for Leader recovery, it returns TIMEOUT/ready=False and keeps GPU video blocked."""
    state_file = tmp_path / "gpu_leases.json"
    marker_a = tmp_path / "a_locked.flag"
    gen_id = "subproc-gen-timeout-1"

    worker_a_code = f"""
import asyncio
from pathlib import Path
from app.services.gpu_lease import GpuLeaseManager

async def main():
    mgr = GpuLeaseManager(state_file=Path({str(state_file)!r}))
    async def slow():
        Path({str(marker_a)!r}).write_text("locked", encoding="utf-8")
        await asyncio.sleep(10.0)
        return []
    await mgr.coordinate_startup_recovery(slow, generation_id={gen_id!r}, wait_timeout_sec=5.0)

asyncio.run(main())
"""
    worker_b_code = f"""
import asyncio, json
from pathlib import Path
from app.services.gpu_lease import GpuLeaseManager, GpuLeaseError

async def main():
    mgr = GpuLeaseManager(state_file=Path({str(state_file)!r}))
    res = await mgr.coordinate_startup_recovery(lambda: asyncio.sleep(0, result=[]), generation_id={gen_id!r}, wait_timeout_sec=0.15)
    blocked = False
    try:
        await mgr.acquire_lease(
            task_id="local-video:after-timeout",
            operation_id="op-after-timeout",
            engine="local-video",
            model_id="wan2.1",
            capability="video",
            wait_timeout_sec=0.05,
        )
    except GpuLeaseError as exc:
        blocked = "GPU_RECOVERY_NOT_READY" in str(exc)
    print(json.dumps({{"result": res, "blocked": blocked}}))

asyncio.run(main())
"""
    proc_a = _run_worker_subprocess(worker_a_code, {})
    proc_b = None
    try:
        deadline = time.monotonic() + 5.0
        while not marker_a.exists():
            assert time.monotonic() < deadline
            time.sleep(0.02)
        proc_b = _run_worker_subprocess(worker_b_code, {})
        out_b, err_b = proc_b.communicate(timeout=10)
        assert proc_b.returncode == 0, f"Worker B failed: {err_b}"
        db = json.loads(out_b.strip().splitlines()[-1])
        assert db["result"]["state"] == "TIMEOUT"
        assert db["result"]["ready"] is False
        assert db["blocked"] is True
    finally:
        for proc in (proc_a, proc_b):
            if proc is not None and proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
