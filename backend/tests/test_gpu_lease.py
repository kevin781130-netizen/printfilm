"""Tests for UNI-03C single GPU Owner / Lease manager."""
from __future__ import annotations

import asyncio
import ctypes
import errno
import json
import os
import subprocess
import sys
import time

import pytest

from app.services.gpu_lease import (
    DuplicateGpuLeaseError,
    GpuLeaseManager,
    GpuLeaseTimeoutError,
    _WIN_ERROR_ACCESS_DENIED,
    _WIN_ERROR_INVALID_PARAMETER,
    _WIN_PROCESS_QUERY_LIMITED_INFORMATION,
    _WIN_SYNCHRONIZE,
    _WIN_WAIT_FAILED,
    _WIN_WAIT_OBJECT_0,
    _WIN_WAIT_TIMEOUT,
    _pid_alive,
    _pid_alive_posix,
    _pid_alive_windows,
    _LockBusy,
    _os_file_lock,
    GpuLeaseError,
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


def _write_active_lease(state_file, *, lease_id: str, pid: int) -> None:
    payload = {
        "schema_version": 1,
        "updated_at": time.time(),
        "active_leases": [
            {
                "lease_id": lease_id,
                "device_id": "gpu:0",
                "task_id": f"task-{lease_id}",
                "operation_id": f"op-{lease_id}",
                "owner_id": "real-subprocess-owner",
                "engine": "local-video",
                "model_id": "wan2.1",
                "capability": "video",
                "pid": pid,
                "acquired_at": time.time() - 5,
                "expires_at": time.time() + 600,
                "status": "active",
            }
        ],
        "residency": [],
    }
    state_file.write_text(json.dumps(payload), encoding="utf-8")


def test_real_subprocess_live_process_survives_reconcile_and_keeps_lease(tmp_path):
    """Test A: Real subprocess must NOT be terminated by liveness probe and its lease stays active."""
    state_file = tmp_path / "live_lease.json"
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        assert proc.poll() is None
        _write_active_lease(state_file, lease_id="gpu-lease-live", pid=proc.pid)

        # Use the real OS _pid_alive implementation (no mock).
        manager = GpuLeaseManager(state_file=state_file)
        for _ in range(3):
            assert _pid_alive(proc.pid) is True
            reconciled = manager.reconcile()
            assert reconciled == []

        # Subprocess must still be alive after repeated reconciliation probes.
        assert proc.poll() is None
        active = manager.active_lease("gpu:0")
        assert active is not None
        assert active.lease_id == "gpu-lease-live"
        assert active.pid == proc.pid
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)


def test_real_subprocess_exited_process_lease_is_reconciled(tmp_path):
    """Test B: Real subprocess that exits cleanly must have its stale GPU lease reconciled."""
    state_file = tmp_path / "dead_lease.json"
    proc = subprocess.Popen(
        [sys.executable, "-c", "import sys; sys.exit(0)"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        exit_code = proc.wait(timeout=10)
        assert exit_code == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)

    _write_active_lease(state_file, lease_id="gpu-lease-exited", pid=proc.pid)

    # Use the real OS _pid_alive implementation (no mock).
    manager = GpuLeaseManager(state_file=state_file)
    assert _pid_alive(proc.pid) is False
    reconciled = manager.reconcile()
    assert len(reconciled) == 1
    assert reconciled[0].lease_id == "gpu-lease-exited"
    assert reconciled[0].status == "reconciled"
    assert reconciled[0].release_reason == "owner_process_exited"
    assert manager.active_lease("gpu:0") is None


def test_real_subprocess_exited_with_259_still_active_code_is_reconciled(tmp_path):
    """Real subprocess exiting with 259 (STILL_ACTIVE) must be detected as dead and reconciled."""
    state_file = tmp_path / "dead_259_lease.json"
    proc = subprocess.Popen(
        [sys.executable, "-c", "import sys; sys.exit(259)"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        exit_code = proc.wait(timeout=10)
        # Windows preserves the full 32-bit exit code (259); Linux masks to 8 bits (259 & 0xFF = 3).
        if os.name == "nt":
            assert exit_code == 259
        else:
            assert exit_code == 259 & 0xFF
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)

    _write_active_lease(state_file, lease_id="gpu-lease-exit-259", pid=proc.pid)

    # Use the real OS _pid_alive implementation (no mock).
    manager = GpuLeaseManager(state_file=state_file)
    assert _pid_alive(proc.pid) is False
    reconciled = manager.reconcile()
    assert len(reconciled) == 1
    assert reconciled[0].lease_id == "gpu-lease-exit-259"
    assert reconciled[0].status == "reconciled"
    assert reconciled[0].release_reason == "owner_process_exited"
    assert manager.active_lease("gpu:0") is None


def test_pid_alive_invalid_and_self_pids():
    """Test C (part 1): Invalid PIDs return False; current PID returns True."""
    assert _pid_alive(0) is False
    assert _pid_alive(-1) is False
    assert _pid_alive(-99999) is False
    assert _pid_alive(True) is False
    assert _pid_alive(False) is False
    assert _pid_alive(0x1_0000_0000) is False
    assert _pid_alive(os.getpid()) is True


@pytest.mark.skipif(os.name != "nt", reason="Windows kernel32 API semantics test")
def test_pid_alive_windows_error_and_permission_handling(monkeypatch):
    """Test C (part 2): Windows OpenProcess/WaitForSingleObject handling is fail-safe and closes handles."""
    closed_handles: list[int] = []
    seen_access: list[int] = []

    class _FakeKernel32:
        def __init__(self, open_ret, last_err, wait_ret=_WIN_WAIT_TIMEOUT):
            self._open_ret = open_ret
            self._last_err = last_err
            self._wait_ret = wait_ret

        def OpenProcess(self, access, inherit, pid):
            seen_access.append(access)
            ctypes.set_last_error(self._last_err)
            return self._open_ret

        def WaitForSingleObject(self, handle, timeout_ms):
            assert timeout_ms == 0
            return self._wait_ret

        def CloseHandle(self, handle):
            closed_handles.append(handle)
            return 1

    # 1. Explicit nonexistent PID (ERROR_INVALID_PARAMETER = 87) -> False
    monkeypatch.setattr(
        "app.services.gpu_lease._windows_kernel32",
        lambda: _FakeKernel32(open_ret=0, last_err=_WIN_ERROR_INVALID_PARAMETER),
    )
    assert _pid_alive_windows(123456) is False
    assert seen_access[-1] == (_WIN_SYNCHRONIZE | _WIN_PROCESS_QUERY_LIMITED_INFORMATION)

    # 2. Access denied (ERROR_ACCESS_DENIED = 5) -> fail-safe True (never treat protected live PID as dead)
    monkeypatch.setattr(
        "app.services.gpu_lease._windows_kernel32",
        lambda: _FakeKernel32(open_ret=0, last_err=_WIN_ERROR_ACCESS_DENIED),
    )
    assert _pid_alive_windows(123456) is True

    # 3. Unknown OpenProcess error -> fail-safe True
    monkeypatch.setattr(
        "app.services.gpu_lease._windows_kernel32",
        lambda: _FakeKernel32(open_ret=0, last_err=6),
    )
    assert _pid_alive_windows(123456) is True

    # 4. WAIT_TIMEOUT -> process alive (True) AND CloseHandle called
    closed_handles.clear()
    monkeypatch.setattr(
        "app.services.gpu_lease._windows_kernel32",
        lambda: _FakeKernel32(open_ret=41, last_err=0, wait_ret=_WIN_WAIT_TIMEOUT),
    )
    assert _pid_alive_windows(123456) is True
    assert closed_handles == [41]

    # 5. WAIT_FAILED -> fail-safe True AND CloseHandle still called
    closed_handles.clear()
    monkeypatch.setattr(
        "app.services.gpu_lease._windows_kernel32",
        lambda: _FakeKernel32(open_ret=42, last_err=0, wait_ret=_WIN_WAIT_FAILED),
    )
    assert _pid_alive_windows(123456) is True
    assert closed_handles == [42]

    # 6. WAIT_OBJECT_0 -> process exited (False) AND CloseHandle called
    closed_handles.clear()
    monkeypatch.setattr(
        "app.services.gpu_lease._windows_kernel32",
        lambda: _FakeKernel32(open_ret=99, last_err=0, wait_ret=_WIN_WAIT_OBJECT_0),
    )
    assert _pid_alive_windows(123456) is False
    assert closed_handles == [99]


def test_pid_alive_posix_semantics(monkeypatch):
    """Test C (part 3): POSIX os.kill(pid, 0) semantics preserved without regression."""
    def _raise(exc):
        def _inner(pid, sig):
            assert sig == 0
            raise exc
        return _inner

    monkeypatch.setattr(os, "kill", _raise(ProcessLookupError()))
    assert _pid_alive_posix(54321) is False

    monkeypatch.setattr(os, "kill", _raise(PermissionError()))
    assert _pid_alive_posix(54321) is True

    monkeypatch.setattr(os, "kill", _raise(OSError(errno.ESRCH, "no such process")))
    assert _pid_alive_posix(54321) is False

    monkeypatch.setattr(os, "kill", _raise(OSError(errno.EPERM, "operation not permitted")))
    assert _pid_alive_posix(54321) is True

    monkeypatch.setattr(os, "kill", _raise(OSError(errno.EINVAL, "unknown error")))
    assert _pid_alive_posix(54321) is True

    called = []
    monkeypatch.setattr(os, "kill", lambda pid, sig: called.append((pid, sig)))
    assert _pid_alive_posix(54321) is True
    assert called == [(54321, 0)]


def _backend_root() -> str:
    return str(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))


def _cleanup_proc(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.kill()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass


def test_multiprocess_two_independent_workers_exclusive_ownership(tmp_path):
    """P1-B Test A: Two independent OS worker processes competing for gpu:0 cannot both own it."""
    state_file = tmp_path / "mp_leases.json"
    go_file = tmp_path / "go.flag"
    worker_script = """
import asyncio, json, os, sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from app.services.gpu_lease import GpuLeaseManager, GpuLeaseTimeoutError

state_file = Path(sys.argv[2])
go_file = Path(sys.argv[3])
op_id = sys.argv[4]
out_file = Path(sys.argv[5])

async def main():
    manager = GpuLeaseManager(state_file=state_file)
    deadline = time.monotonic() + 10.0
    while not go_file.exists() and time.monotonic() < deadline:
        await asyncio.sleep(0.01)
    try:
        lease = await manager.acquire_lease(
            task_id=f"task-{op_id}",
            operation_id=op_id,
            engine="local-video",
            model_id="wan2.1",
            capability="video",
            owner_id=f"worker-{os.getpid()}",
            device_id="gpu:0",
            wait_timeout_sec=0.35,
        )
        out_file.write_text(json.dumps({"result": "acquired", "pid": os.getpid(), "lease_id": lease.lease_id}), encoding="utf-8")
        await asyncio.sleep(0.85)
        await manager.release_lease(lease.lease_id)
    except GpuLeaseTimeoutError:
        out_file.write_text(json.dumps({"result": "timeout", "pid": os.getpid()}), encoding="utf-8")

asyncio.run(main())
"""
    out1 = tmp_path / "w1.json"
    out2 = tmp_path / "w2.json"
    p1 = subprocess.Popen(
        [sys.executable, "-c", worker_script, _backend_root(), str(state_file), str(go_file), "op-worker-1", str(out1)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    p2 = subprocess.Popen(
        [sys.executable, "-c", worker_script, _backend_root(), str(state_file), str(go_file), "op-worker-2", str(out2)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert p1.pid != p2.pid
        time.sleep(0.15)
        go_file.write_text("go", encoding="utf-8")

        # Observe persisted state while one worker holds gpu:0
        observed_active_pids: list[int] = []
        poll_deadline = time.monotonic() + 5.0
        while time.monotonic() < poll_deadline:
            if state_file.exists():
                try:
                    data = json.loads(state_file.read_text(encoding="utf-8"))
                    actives = data.get("active_leases", [])
                    assert len(actives) <= 1
                    if len(actives) == 1:
                        observed_active_pids.append(int(actives[0]["pid"]))
                        break
                except (OSError, ValueError):
                    pass
            time.sleep(0.02)

        rc1 = p1.wait(timeout=15)
        rc2 = p2.wait(timeout=15)
        assert rc1 == 0, f"worker 1 failed: {p1.stderr.read()}"
        assert rc2 == 0, f"worker 2 failed: {p2.stderr.read()}"

        r1 = json.loads(out1.read_text(encoding="utf-8"))
        r2 = json.loads(out2.read_text(encoding="utf-8"))
        assert r1["pid"] != r2["pid"]
        assert r1["pid"] != os.getpid() and r2["pid"] != os.getpid()
        assert observed_active_pids and observed_active_pids[0] in {r1["pid"], r2["pid"]}
        results = sorted([r1["result"], r2["result"]])
        assert results == ["acquired", "timeout"]

        # Final persisted state must be cleanly released with zero active leases.
        final_data = json.loads(state_file.read_text(encoding="utf-8"))
        assert final_data["active_leases"] == []
    finally:
        _cleanup_proc(p1)
        _cleanup_proc(p2)


async def test_multiple_managers_same_process_exclusive_ownership(tmp_path):
    """P1-B Test B: Independent GpuLeaseManager instances in one process enforce exclusive ownership."""
    state_file = tmp_path / "multi_mgr.json"
    mgr1 = GpuLeaseManager(state_file=state_file)
    mgr2 = GpuLeaseManager(state_file=state_file)
    events: list[str] = []

    lease1 = await mgr1.acquire_lease(
        task_id="t-m1", operation_id="op-m1", engine="local-video", model_id="wan2.1", capability="video"
    )
    try:
        # Second manager must see active lease and fail when timeout is shorter than hold.
        assert mgr2.active_lease("gpu:0").lease_id == lease1.lease_id
        with pytest.raises(GpuLeaseTimeoutError):
            await mgr2.acquire_lease(
                task_id="t-m2-fast",
                operation_id="op-m2-fast",
                engine="localai-image",
                model_id="flux",
                capability="image",
                wait_timeout_sec=0.06,
            )

        # Second manager waiting longer acquires immediately after mgr1 releases.
        async def waiter():
            async with mgr2.lease(
                task_id="t-m2-wait",
                operation_id="op-m2-wait",
                engine="localai-image",
                model_id="flux",
                capability="image",
                wait_timeout_sec=3.0,
            ):
                events.append("mgr2:acquired")

        wait_task = asyncio.create_task(waiter())
        await asyncio.sleep(0.05)
        assert events == []
        events.append("mgr1:releasing")
        await mgr1.release_lease(lease1.lease_id)
        await wait_task
        assert events == ["mgr1:releasing", "mgr2:acquired"]
        assert mgr1.active_lease("gpu:0") is None
        assert mgr2.active_lease("gpu:0") is None
    finally:
        await mgr1.release_lease(lease1.lease_id)


async def test_restart_recovery_preserves_active_owner_and_blocks_competitor(tmp_path):
    """P1-B Test C: Restarted manager restores active ownership and blocks competing operations."""
    state_file = tmp_path / "restart.json"
    mgr1 = GpuLeaseManager(state_file=state_file)
    lease1 = await mgr1.acquire_lease(
        task_id="t-orig", operation_id="op-orig", engine="local-video", model_id="wan2.1", capability="video"
    )
    lease_id = lease1.lease_id
    del mgr1

    mgr2 = GpuLeaseManager(state_file=state_file)
    restored = mgr2.active_lease("gpu:0")
    assert restored is not None
    assert restored.lease_id == lease_id
    assert restored.operation_id == "op-orig"

    # Competing operation must NOT bypass the restored active lease.
    with pytest.raises(GpuLeaseTimeoutError):
        await mgr2.acquire_lease(
            task_id="t-bypass",
            operation_id="op-bypass",
            engine="localai-image",
            model_id="flux",
            capability="image",
            wait_timeout_sec=0.08,
        )

    # Once released via mgr2, a new operation succeeds.
    released = await mgr2.release_lease(lease_id)
    assert released is not None and released.lease_id == lease_id
    lease2 = await mgr2.acquire_lease(
        task_id="t-after", operation_id="op-after", engine="localai-image", model_id="flux", capability="image"
    )
    assert lease2.operation_id == "op-after"
    await mgr2.release_lease(lease2.lease_id)


async def test_reconciliation_unblocks_waiting_worker_with_no_stranded_lock(tmp_path):
    """P1-B Test D: Reconciling a terminated owner's lease allows a waiting worker to acquire immediately."""
    state_file = tmp_path / "reconcile_wait.json"
    owner_proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        _write_active_lease(state_file, lease_id="gpu-lease-dying", pid=owner_proc.pid)
        waiter_mgr = GpuLeaseManager(state_file=state_file)

        # Start a waiter while the owner subprocess is still alive.
        wait_task = asyncio.create_task(
            waiter_mgr.acquire_lease(
                task_id="t-waiter",
                operation_id="op-waiter",
                engine="local-video",
                model_id="wan2.1",
                capability="video",
                wait_timeout_sec=5.0,
            )
        )
        await asyncio.sleep(0.08)
        assert not wait_task.done()

        # Terminate owner subprocess; reconciliation inside waiter/explicit reconcile must unblock it.
        owner_proc.terminate()
        owner_proc.wait(timeout=10)
        waiter_mgr.reconcile()

        new_lease = await asyncio.wait_for(wait_task, timeout=3.0)
        assert new_lease.operation_id == "op-waiter"
        assert waiter_mgr.active_lease("gpu:0").lease_id == new_lease.lease_id

        # Calling release_lease on the already-reconciled old lease must safely return None without affecting new_lease.
        assert await waiter_mgr.release_lease("gpu-lease-dying") is None
        assert waiter_mgr.active_lease("gpu:0").lease_id == new_lease.lease_id

        await waiter_mgr.release_lease(new_lease.lease_id)
        assert waiter_mgr.active_lease("gpu:0") is None
    finally:
        _cleanup_proc(owner_proc)


async def test_duplicate_operation_protection_across_managers_and_devices(tmp_path):
    """P1-B Test E: Duplicate operation_id is rejected across independent managers; distinct devices coexist."""
    state_file = tmp_path / "dup_cross.json"
    mgr1 = GpuLeaseManager(state_file=state_file)
    mgr2 = GpuLeaseManager(state_file=state_file)

    lease0 = await mgr1.acquire_lease(
        task_id="t-0", operation_id="op-shared", engine="localai-image", model_id="flux", capability="image", device_id="gpu:0"
    )
    try:
        # Same operation_id on second manager -> DuplicateGpuLeaseError
        with pytest.raises(DuplicateGpuLeaseError):
            await mgr2.acquire_lease(
                task_id="t-0b", operation_id="op-shared", engine="localai-image", model_id="flux", capability="image", device_id="gpu:0"
            )
        # Different operation_id on same device -> GpuLeaseTimeoutError
        with pytest.raises(GpuLeaseTimeoutError):
            await mgr2.acquire_lease(
                task_id="t-other", operation_id="op-different", engine="local-video", model_id="wan2.1", capability="video", device_id="gpu:0", wait_timeout_sec=0.06
            )
        # Different operation_id on a different device -> allowed concurrently
        lease1 = await mgr2.acquire_lease(
            task_id="t-dev1", operation_id="op-dev1", engine="local-video", model_id="wan2.1", capability="video", device_id="gpu:1"
        )
        assert mgr1.active_lease("gpu:1").lease_id == lease1.lease_id
        await mgr2.release_lease(lease1.lease_id)
    finally:
        await mgr1.release_lease(lease0.lease_id)


async def test_crash_safety_unexpected_termination_releases_os_lock_and_recovers(tmp_path):
    """P1-B Test F: Hard-killing an owner subprocess releases OS lock resources and allows full recovery."""
    state_file = tmp_path / "crash_recovery.json"
    ready_file = tmp_path / "acquired.flag"
    recovery_mgr = GpuLeaseManager(state_file=state_file)
    crash_script = """
import asyncio, json, os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from app.services.gpu_lease import GpuLeaseManager, _os_file_lock

state_file = Path(sys.argv[2])
ready_file = Path(sys.argv[3])

async def main():
    manager = GpuLeaseManager(state_file=state_file)
    lease = await manager.acquire_lease(
        task_id="task-crasher",
        operation_id="op-crasher",
        engine="local-video",
        model_id="wan2.1",
        capability="video",
        owner_id=f"crasher-{os.getpid()}",
        device_id="gpu:0",
    )
    with _os_file_lock(manager._lock_file):
        temp = ready_file.with_suffix(".tmp")
        temp.write_text(json.dumps({"lease_id": lease.lease_id, "pid": os.getpid()}), encoding="utf-8")
        temp.replace(ready_file)
        await asyncio.sleep(10)

asyncio.run(main())
"""
    proc = subprocess.Popen(
        [sys.executable, "-c", crash_script, _backend_root(), str(state_file), str(ready_file)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    real_owner_pid: int | None = None
    try:
        deadline = time.monotonic() + 10.0
        while not ready_file.exists() and time.monotonic() < deadline:
            assert proc.poll() is None, f"crasher exited early: {proc.stderr.read()}"
            time.sleep(0.02)
        assert ready_file.exists(), "crasher did not acquire lease in time"
        info = json.loads(ready_file.read_text(encoding="utf-8"))
        crashed_lease_id = info["lease_id"]
        real_owner_pid = int(info["pid"])
        assert real_owner_pid != os.getpid()
        with pytest.raises(_LockBusy):
            with _os_file_lock(recovery_mgr._lock_file, blocking=False):
                pytest.fail("child signalled readiness without holding the OS lock")

        contender = asyncio.create_task(recovery_mgr.acquire_lease(
            task_id="blocked", operation_id="blocked", engine="video", model_id="v",
            capability="video", wait_timeout_sec=0.35,
        ))
        start = time.monotonic()
        ticks = 0
        while not contender.done():
            await asyncio.sleep(0.02)
            ticks += 1
        with pytest.raises(GpuLeaseTimeoutError):
            await contender
        assert ticks >= 5 and time.monotonic() - start < 1.5

        # Unexpected hard termination of the actual Python owner process (not just venv launcher stub).
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/PID", str(real_owner_pid)],
                capture_output=True,
                timeout=10,
                check=False,
            )
        else:
            import signal

            os.kill(real_owner_pid, signal.SIGKILL)
        proc.wait(timeout=10)
        assert _pid_alive(real_owner_pid) is False

        # Parent manager must acquire OS lock without hanging, reconcile crashed lease, and claim gpu:0.
        with _os_file_lock(recovery_mgr._lock_file, blocking=False):
            pass
        reconciled = recovery_mgr.reconcile()
        assert len(reconciled) == 1
        assert reconciled[0].lease_id == crashed_lease_id
        assert reconciled[0].status == "reconciled"
        assert reconciled[0].release_reason == "owner_process_exited"

        recovered = await recovery_mgr.acquire_lease(
            task_id="task-after-crash",
            operation_id="op-after-crash",
            engine="localai-image",
            model_id="flux",
            capability="image",
            wait_timeout_sec=2.0,
        )
        assert recovered.operation_id == "op-after-crash"
        await recovery_mgr.release_lease(recovered.lease_id)
    finally:
        if real_owner_pid and _pid_alive(real_owner_pid) and os.name == "nt":
            subprocess.run(["taskkill", "/F", "/PID", str(real_owner_pid)], capture_output=True, timeout=5, check=False)
        _cleanup_proc(proc)


def _claim(manager, name, **options):
    return manager.acquire_lease(task_id=name, operation_id=name, engine="video",
                                 model_id=name, capability="video", **options)


async def test_failed_state_writes_restore_owner_and_history(tmp_path, monkeypatch):
    from app.services import gpu_lease

    path = tmp_path / "leases.json"
    manager = GpuLeaseManager(state_file=path)

    def fail(*args):
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(gpu_lease, "_write_json_atomic", fail)
        with pytest.raises(OSError, match="disk full"):
            await _claim(manager, "first")
        assert not path.exists() and not manager._active_leases
    owner = await _claim(manager, "retry")
    before = path.read_bytes()
    with monkeypatch.context() as patch:
        patch.setattr(gpu_lease, "_write_json_atomic", fail)
        with pytest.raises(OSError, match="disk full"):
            await manager.release_lease(owner.lease_id)
        assert manager._active_leases["gpu:0"].lease_id == owner.lease_id
        assert not manager.history() and path.read_bytes() == before
    await manager.release_lease(owner.lease_id)


@pytest.mark.parametrize("bad", ["{", "[]", "{}", '{"schema_version":1,"active_leases":[{}],"residency":[]}'])
async def test_corrupt_state_blocks_previously_initialized_manager(tmp_path, bad):
    path = tmp_path / "leases.json"
    manager = GpuLeaseManager(state_file=path)
    await _claim(manager, "owner")
    path.write_text(bad, encoding="utf-8")
    with pytest.raises((GpuLeaseError, ValueError)):
        await _claim(manager, "next")
    assert not manager._active_leases and path.read_text(encoding="utf-8") == bad


async def test_handoff_pins_live_owner_and_revalidates_identity(tmp_path):
    path = tmp_path / "leases.json"
    manager = GpuLeaseManager(state_file=path)
    peer = GpuLeaseManager(state_file=path)
    entered, finish = asyncio.Event(), asyncio.Event()

    async def load(engine, model):
        entered.set()
        await finish.wait()

    manager.register_engine_hooks("video", on_load=load)
    first = asyncio.create_task(_claim(manager, "first", ttl_sec=5))
    await asyncio.wait_for(entered.wait(), 2)
    assert peer.reconcile(now=time.time() + 3600) == []
    with pytest.raises(GpuLeaseTimeoutError):
        await _claim(peer, "second", wait_timeout_sec=0.05)
    # Simulate authoritative recovery/replacement before the old hook returns.
    _write_active_lease(path, lease_id="replacement", pid=os.getpid())
    finish.set()
    with pytest.raises(GpuLeaseError, match="lost GPU lease ownership"):
        await first
    assert peer.active_lease().lease_id == "replacement"
    assert peer.residency() is None


async def test_unreadable_state_fails_closed_until_repaired(tmp_path, monkeypatch):
    path = tmp_path / "state.json"
    manager = GpuLeaseManager(state_file=path)
    owner = await _claim(manager, "owner")
    original = path.read_bytes()

    def denied(*args, **kwargs):
        raise PermissionError("state read denied")

    with monkeypatch.context() as patch:
        patch.setattr(type(path), "read_text", denied)
        with pytest.raises(PermissionError, match="state read denied"):
            await _claim(manager, "next")
        assert not manager._active_leases
    assert path.read_bytes() == original
    assert manager.active_lease().lease_id == owner.lease_id


@pytest.mark.parametrize("outcome", ["success", "failure", "cancel"])
async def test_unload_retains_ownership_until_hook_finishes(tmp_path, outcome):
    path = tmp_path / "state.json"
    manager = GpuLeaseManager(state_file=path)
    peer = GpuLeaseManager(state_file=path)
    entered, finish = asyncio.Event(), asyncio.Event()

    async def unload(engine, model):
        entered.set()
        await finish.wait()
        if outcome == "failure":
            raise RuntimeError("unload failed")

    manager.register_engine_hooks("video", on_release=unload)
    owner = await _claim(manager, "first")
    expiry = owner.expires_at
    release = asyncio.create_task(manager.release_lease(owner.lease_id, unload_engine=True))
    await asyncio.wait_for(entered.wait(), 2)
    assert peer.reconcile(now=expiry + 1) == []
    with pytest.raises(GpuLeaseError, match="handoff in progress"):
        await peer.release_lease(owner.lease_id)
    with pytest.raises(GpuLeaseTimeoutError):
        await _claim(peer, "second", wait_timeout_sec=0.05)
    if outcome == "cancel":
        release.cancel()
    finish.set()
    if outcome == "success":
        assert (await release).lease_id == owner.lease_id
        assert peer.residency().engine == ""
    else:
        with pytest.raises(asyncio.CancelledError if outcome == "cancel" else RuntimeError):
            await release
        assert peer.active_lease().expires_at == expiry
        assert peer.residency().engine == "video"
        await peer.release_lease(owner.lease_id)
    assert (await _claim(peer, "second")).operation_id == "second"


# ---------------- P1-A：expired lease reconcile 後所有權與互斥一致（無殘留鎖） ----------------

async def test_expired_lease_reconcile_clears_ownership_and_new_acquire_succeeds(tmp_path):
    manager = GpuLeaseManager(state_file=tmp_path / "leases.json")
    stale = await manager.acquire_lease(
        task_id="t-stale", operation_id="op-stale", engine="localai-image",
        model_id="flux", capability="image", ttl_sec=30,
    )
    assert stale.expires_at > 0

    reconciled = manager.reconcile(now=stale.expires_at + 1)
    assert [r.lease_id for r in reconciled] == [stale.lease_id]
    assert reconciled[0].status == "reconciled"
    assert reconciled[0].release_reason == "expired"
    assert manager.active_lease("gpu:0") is None
    assert manager.lease_for_task("t-stale") is None

    # 到期的舊持有者之後才釋放：不得報錯，且回傳 None（已被 reconcile）
    assert await manager.release_lease(stale.lease_id) is None

    fresh = await manager.acquire_lease(
        task_id="t-fresh", operation_id="op-fresh", engine="local-video",
        model_id="wan", capability="video", wait_timeout_sec=1.0,
    )
    assert manager.active_lease("gpu:0").lease_id == fresh.lease_id

    # 新持有者在舊持有者遲到釋放後仍保有互斥：舊 lease_id 的釋放不得影響新 lease
    assert await manager.release_lease(stale.lease_id) is None
    assert manager.active_lease("gpu:0").lease_id == fresh.lease_id
    with pytest.raises(GpuLeaseTimeoutError):
        await manager.acquire_lease(
            task_id="t-third", operation_id="op-third", engine="localai-image",
            model_id="flux", capability="image", wait_timeout_sec=0.05,
        )
    await manager.release_lease(fresh.lease_id)
    assert manager.active_lease("gpu:0") is None


async def test_reconcile_does_not_release_unexpired_live_lease_or_handoff_reservation(tmp_path):
    manager = GpuLeaseManager(state_file=tmp_path / "leases.json")
    held = await manager.acquire_lease(
        task_id="t-live", operation_id="op-live", engine="local-video",
        model_id="wan", capability="video", ttl_sec=600,
    )
    # 未到期且 owner 存活 → 不得被 reconcile
    assert manager.reconcile(now=held.expires_at - 1) == []
    assert manager.active_lease("gpu:0").lease_id == held.lease_id
    with pytest.raises(GpuLeaseTimeoutError):
        await manager.acquire_lease(
            task_id="t-other", operation_id="op-other", engine="localai-image",
            model_id="flux", capability="image", wait_timeout_sec=0.05,
        )
    await manager.release_lease(held.lease_id)

    # Handoff 預留租約（expires_at == 0）只在 owner 死亡時回收，不因時間流逝而釋放
    state_file = tmp_path / "handoff.json"
    mgr = GpuLeaseManager(state_file=state_file)
    lease, _ = await mgr._try_acquire_atomic(
        task_id="t-h", operation_id="op-h", engine="localai-image", model_id="flux",
        capability="image", owner_id="agent", device_id="gpu:0", deadline=time.monotonic() + 1,
    )
    assert lease is not None and lease.expires_at == 0
    assert mgr.reconcile(now=time.time() + 10_000_000) == []
    assert mgr.active_lease("gpu:0").lease_id == lease.lease_id


async def test_waiting_worker_acquires_after_expired_lease_is_reconciled(tmp_path):
    state_file = tmp_path / "leases.json"
    manager = GpuLeaseManager(state_file=state_file)
    stale = await manager.acquire_lease(
        task_id="t-a", operation_id="op-a", engine="local-video",
        model_id="wan", capability="video", ttl_sec=30,
    )

    async def waiter():
        return await manager.acquire_lease(
            task_id="t-b", operation_id="op-b", engine="localai-image",
            model_id="flux", capability="image", wait_timeout_sec=5.0,
        )

    task = asyncio.create_task(waiter())
    await asyncio.sleep(0.05)
    assert not task.done()  # 租約仍有效 → 等待者被擋住

    manager.reconcile(now=stale.expires_at + 1)  # 到期回收
    got = await asyncio.wait_for(task, timeout=3.0)
    assert got.task_id == "t-b"
    assert manager.active_lease("gpu:0").lease_id == got.lease_id

    # 重啟：新 manager 讀同一狀態檔，只看到新的持有者
    restarted = GpuLeaseManager(state_file=state_file)
    assert restarted.active_lease("gpu:0").lease_id == got.lease_id
    await manager.release_lease(got.lease_id)
    assert GpuLeaseManager(state_file=state_file).active_lease("gpu:0") is None


async def test_concurrent_reconcile_and_release_are_idempotent(tmp_path):
    manager = GpuLeaseManager(state_file=tmp_path / "leases.json")
    stale = await manager.acquire_lease(
        task_id="t-c", operation_id="op-c", engine="local-video",
        model_id="wan", capability="video", ttl_sec=30,
    )
    results = await asyncio.gather(
        asyncio.to_thread(manager.reconcile, now=stale.expires_at + 1),
        manager.release_lease(stale.lease_id),
        asyncio.to_thread(manager.reconcile, now=stale.expires_at + 1),
    )
    # 同一租約只會被其中一方結案，另一方得到空結果；最終無任何殘留所有權
    finished = len(results[0]) + len(results[2]) + (1 if results[1] is not None else 0)
    assert finished == 1
    assert manager.active_lease("gpu:0") is None
    assert manager.history()[-1].lease_id == stale.lease_id
    again = await manager.acquire_lease(
        task_id="t-d", operation_id="op-d", engine="localai-image",
        model_id="flux", capability="image", wait_timeout_sec=1.0,
    )
    await manager.release_lease(again.lease_id)
