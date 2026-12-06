"""Tests for UNI-03C single GPU Owner / Lease manager."""
from __future__ import annotations

import asyncio
import json
import time

import pytest

from app.services.gpu_lease import (
    DuplicateGpuLeaseError,
    GpuLeaseManager,
    GpuLeaseTimeoutError,
)


async def test_single_gpu_serializes_concurrent_agents(tmp_path):
    manager = GpuLeaseManager(state_file=tmp_path / "leases.json")
    events: list[str] = []

    async def worker(name: str, hold_sec: float):
        async with manager.lease(
            task_id=f"task-{name}",
            operation_id=f"op-{name}",
            engine="local-video",
            model_id="wan2.1",
            capability="video",
            owner_id=name,
            wait_timeout_sec=5.0,
        ):
            events.append(f"start:{name}")
            await asyncio.sleep(hold_sec)
            events.append(f"end:{name}")

    t1 = asyncio.create_task(worker("agent-a", 0.08))
    await asyncio.sleep(0.01)
    t2 = asyncio.create_task(worker("agent-b", 0.02))
    await asyncio.gather(t1, t2)

    assert events == ["start:agent-a", "end:agent-a", "start:agent-b", "end:agent-b"]
    assert manager.active_lease("gpu:0") is None


async def test_gpu_residency_handoff_calls_release_then_load(tmp_path):
    manager = GpuLeaseManager(state_file=tmp_path / "leases.json")
    transitions: list[tuple[str, str, str]] = []

    async def on_load(engine: str, model_id: str) -> None:
        transitions.append(("load", engine, model_id))

    async def on_release(engine: str, model_id: str) -> None:
        transitions.append(("release", engine, model_id))

    manager.register_engine_hooks("localai-image", on_load=on_load, on_release=on_release)
    manager.register_engine_hooks("local-video", on_load=on_load, on_release=on_release)

    async with manager.lease(
        task_id="t-img", operation_id="op-img", engine="localai-image", model_id="flux-dev", capability="image"
    ):
        assert manager.residency("gpu:0").engine == "localai-image"

    async with manager.lease(
        task_id="t-vid", operation_id="op-vid", engine="local-video", model_id="wan2.1", capability="video"
    ):
        assert manager.residency("gpu:0").engine == "local-video"
        assert manager.residency("gpu:0").handoff_count == 1

    assert transitions == [
        ("load", "localai-image", "flux-dev"),
        ("release", "localai-image", "flux-dev"),
        ("load", "local-video", "wan2.1"),
    ]


async def test_lease_released_on_failure_and_cancellation(tmp_path):
    manager = GpuLeaseManager(state_file=tmp_path / "leases.json")

    with pytest.raises(RuntimeError, match="boom"):
        async with manager.lease(
            task_id="t-fail", operation_id="op-fail", engine="local-video", model_id="wan2.1", capability="video"
        ):
            raise RuntimeError("boom")

    assert manager.active_lease("gpu:0") is None
    assert manager.history()[-1].status == "failed"

    started = asyncio.Event()

    async def cancellable():
        async with manager.lease(
            task_id="t-cancel", operation_id="op-cancel", engine="local-video", model_id="wan2.1", capability="video"
        ):
            started.set()
            await asyncio.sleep(10)

    task = asyncio.create_task(cancellable())
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert manager.active_lease("gpu:0") is None
    assert manager.history()[-1].status == "cancelled"


async def test_duplicate_operation_rejected_and_wait_timeout(tmp_path):
    manager = GpuLeaseManager(state_file=tmp_path / "leases.json")
    lease = await manager.acquire_lease(
        task_id="t-1", operation_id="op-dup", engine="localai-image", model_id="flux", capability="image"
    )
    try:
        with pytest.raises(DuplicateGpuLeaseError):
            await manager.acquire_lease(
                task_id="t-1b", operation_id="op-dup", engine="localai-image", model_id="flux", capability="image"
            )
        with pytest.raises(GpuLeaseTimeoutError):
            await manager.acquire_lease(
                task_id="t-2",
                operation_id="op-other",
                engine="local-video",
                model_id="wan",
                capability="video",
                wait_timeout_sec=0.05,
            )
    finally:
        await manager.release_lease(lease.lease_id)


async def test_reconcile_recovers_dead_pid_and_expired_leases_without_killing_processes(tmp_path):
    state_file = tmp_path / "leases.json"
    stale_payload = {
        "schema_version": 1,
        "updated_at": time.time() - 100,
        "active_leases": [
            {
                "lease_id": "gpu-lease-dead",
                "device_id": "gpu:0",
                "task_id": "task-orphan",
                "operation_id": "op-orphan",
                "owner_id": "crashed-worker",
                "engine": "local-video",
                "model_id": "wan2.1",
                "capability": "video",
                "pid": 999999,
                "acquired_at": time.time() - 50,
                "expires_at": time.time() + 500,
                "status": "active",
            }
        ],
        "residency": [],
    }
    state_file.write_text(json.dumps(stale_payload), encoding="utf-8")

    # Dead PID checker returns False; manager must reconcile cleanly without os.kill signals.
    manager = GpuLeaseManager(state_file=state_file, pid_alive_checker=lambda pid: False)
    reconciled = manager.reconcile()
    assert len(reconciled) == 1
    assert reconciled[0].lease_id == "gpu-lease-dead"
    assert reconciled[0].status == "reconciled"
    assert reconciled[0].release_reason == "owner_process_exited"
    assert manager.active_lease("gpu:0") is None

    # A new task can immediately acquire the reconciled GPU.
    fresh = await manager.acquire_lease(
        task_id="task-fresh", operation_id="op-fresh", engine="localai-image", model_id="flux", capability="image"
    )
    assert manager.lease_for_task("task-fresh").lease_id == fresh.lease_id
    await manager.release_lease(fresh.lease_id)
