"""Single GPU Owner and Lease manager for local heavy media generation.

PrintFilm keeps one authoritative GPU lease coordinator so concurrent agents or
generation handlers serialize heavy image/video workloads on a single device,
perform orderly engine residency handoff without blind process termination, and
reconcile interrupted leases after crashes.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import tempfile
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

EngineHook = Callable[[str, str], Awaitable[None]]


class GpuLeaseError(RuntimeError):
    """Base error for GPU lease operations."""


class DuplicateGpuLeaseError(GpuLeaseError):
    """Raised when an operation attempts to acquire a duplicate active lease."""

    code = "DUPLICATE_GPU_LEASE"


class GpuLeaseTimeoutError(GpuLeaseError):
    """Raised when waiting for a single-GPU lease exceeds timeout."""

    code = "GPU_LEASE_TIMEOUT"


@dataclass
class GpuLease:
    """Active or historical single-GPU lease record."""

    lease_id: str
    device_id: str
    task_id: str
    operation_id: str
    owner_id: str
    engine: str
    model_id: str
    capability: str
    pid: int
    acquired_at: float
    expires_at: float
    status: str = "active"  # active | released | failed | cancelled | reconciled
    released_at: float | None = None
    release_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "lease_id": self.lease_id,
            "device_id": self.device_id,
            "task_id": self.task_id,
            "operation_id": self.operation_id,
            "owner_id": self.owner_id,
            "engine": self.engine,
            "model_id": self.model_id,
            "capability": self.capability,
            "pid": self.pid,
            "acquired_at": self.acquired_at,
            "expires_at": self.expires_at,
            "status": self.status,
            "released_at": self.released_at,
            "release_reason": self.release_reason,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "GpuLease":
        return cls(
            lease_id=str(data["lease_id"]),
            device_id=str(data.get("device_id") or "gpu:0"),
            task_id=str(data.get("task_id") or ""),
            operation_id=str(data.get("operation_id") or ""),
            owner_id=str(data.get("owner_id") or ""),
            engine=str(data.get("engine") or ""),
            model_id=str(data.get("model_id") or ""),
            capability=str(data.get("capability") or ""),
            pid=int(data.get("pid") or 0),
            acquired_at=float(data.get("acquired_at") or 0.0),
            expires_at=float(data.get("expires_at") or 0.0),
            status=str(data.get("status") or "active"),
            released_at=float(data["released_at"]) if data.get("released_at") is not None else None,
            release_reason=str(data.get("release_reason") or ""),
        )


@dataclass
class ResidencyState:
    """Tracks which engine and model are currently resident on a GPU device."""

    device_id: str
    engine: str = ""
    model_id: str = ""
    updated_at: float = 0.0
    handoff_count: int = 0


def _pid_alive(pid: int) -> bool:
    """Check if an OS process ID is alive without sending a terminating signal."""
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    ) as stream:
        stream.write(json.dumps(payload, ensure_ascii=False, indent=2))
        tmp_name = stream.name
    try:
        os.replace(tmp_name, path)
    finally:
        Path(tmp_name).unlink(missing_ok=True)


class GpuLeaseManager:
    """Single-GPU lease coordinator with residency handoff and crash reconciliation."""

    def __init__(
        self,
        *,
        state_file: Path | None = None,
        default_ttl_sec: float = 1800.0,
        pid_alive_checker: Callable[[int], bool] | None = None,
    ) -> None:
        self._state_file = state_file
        self._default_ttl_sec = max(10.0, float(default_ttl_sec))
        self._pid_alive = pid_alive_checker or _pid_alive
        self._device_locks: dict[str, asyncio.Lock] = {}
        self._active_leases: dict[str, GpuLease] = {}
        self._leases_by_operation: dict[str, str] = {}
        self._leases_by_task: dict[str, str] = {}
        self._residency: dict[str, ResidencyState] = {}
        self._release_hooks: dict[str, EngineHook] = {}
        self._load_hooks: dict[str, EngineHook] = {}
        self._history: list[GpuLease] = []
        self._max_history = 200
        self._load_state_from_disk()

    def _lock_for(self, device_id: str) -> asyncio.Lock:
        lock = self._device_locks.get(device_id)
        if lock is None:
            lock = asyncio.Lock()
            self._device_locks[device_id] = lock
        return lock

    def register_engine_hooks(
        self,
        engine: str,
        *,
        on_load: EngineHook | None = None,
        on_release: EngineHook | None = None,
    ) -> None:
        """Register orderly load/release hooks for a local inference engine."""
        key = (engine or "").strip().casefold()
        if not key:
            raise ValueError("engine name must be non-empty")
        if on_load is not None:
            self._load_hooks[key] = on_load
        if on_release is not None:
            self._release_hooks[key] = on_release

    def _load_state_from_disk(self) -> None:
        if self._state_file is None or not self._state_file.exists():
            return
        try:
            data = json.loads(self._state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            logger.warning("GPU lease state file unreadable; starting with empty state")
            return
        if not isinstance(data, dict):
            return
        for raw in data.get("active_leases", []):
            if not isinstance(raw, dict) or not raw.get("lease_id"):
                continue
            lease = GpuLease.from_dict(raw)
            if lease.status == "active":
                self._active_leases[lease.device_id] = lease
                if lease.operation_id:
                    self._leases_by_operation[lease.operation_id] = lease.lease_id
                if lease.task_id:
                    self._leases_by_task[lease.task_id] = lease.lease_id
        for raw in data.get("residency", []):
            if not isinstance(raw, dict) or not raw.get("device_id"):
                continue
            dev = str(raw["device_id"])
            self._residency[dev] = ResidencyState(
                device_id=dev,
                engine=str(raw.get("engine") or ""),
                model_id=str(raw.get("model_id") or ""),
                updated_at=float(raw.get("updated_at") or 0.0),
                handoff_count=int(raw.get("handoff_count") or 0),
            )

    def _persist_state(self) -> None:
        if self._state_file is None:
            return
        payload = {
            "schema_version": 1,
            "updated_at": time.time(),
            "active_leases": [lease.to_dict() for lease in self._active_leases.values()],
            "residency": [
                {
                    "device_id": state.device_id,
                    "engine": state.engine,
                    "model_id": state.model_id,
                    "updated_at": state.updated_at,
                    "handoff_count": state.handoff_count,
                }
                for state in self._residency.values()
            ],
        }
        try:
            _write_json_atomic(self._state_file, payload)
        except OSError as exc:
            logger.warning("Failed to persist GPU lease state: %s", exc)

    def _record_history(self, lease: GpuLease) -> None:
        self._history.append(lease)
        if len(self._history) > self._max_history:
            self._history = self._history[-self._max_history :]

    def reconcile(self, *, now: float | None = None) -> list[GpuLease]:
        """Reconcile expired or orphaned leases after process interruption.

        Never terminates external OS processes; only clears stale ownership records.
        """
        current = time.time() if now is None else float(now)
        reconciled: list[GpuLease] = []
        for device_id, lease in list(self._active_leases.items()):
            expired = lease.expires_at > 0 and current >= lease.expires_at
            dead_owner = lease.pid > 0 and not self._pid_alive(lease.pid)
            if not expired and not dead_owner:
                continue
            reason = "expired" if expired else "owner_process_exited"
            lease.status = "reconciled"
            lease.released_at = current
            lease.release_reason = reason
            self._active_leases.pop(device_id, None)
            if lease.operation_id:
                self._leases_by_operation.pop(lease.operation_id, None)
            if lease.task_id:
                self._leases_by_task.pop(lease.task_id, None)
            self._record_history(lease)
            reconciled.append(lease)
            logger.info(
                "Reconciled stale GPU lease=%s device=%s task=%s reason=%s",
                lease.lease_id,
                device_id,
                lease.task_id,
                reason,
            )
        if reconciled:
            self._persist_state()
        return reconciled

    async def _handoff_residency(self, device_id: str, engine: str, model_id: str) -> None:
        engine_key = engine.strip().casefold()
        state = self._residency.get(device_id)
        if state is None:
            state = ResidencyState(device_id=device_id)
            self._residency[device_id] = state
        switched = bool(
            state.engine and (state.engine != engine_key or state.model_id != model_id)
        )
        if switched:
            prev_release = self._release_hooks.get(state.engine)
            if prev_release is not None:
                await prev_release(state.engine, state.model_id)
            state.handoff_count += 1
        if state.engine != engine_key or state.model_id != model_id:
            load_hook = self._load_hooks.get(engine_key)
            if load_hook is not None:
                await load_hook(engine_key, model_id)
            state.engine = engine_key
            state.model_id = model_id
            state.updated_at = time.time()

    async def acquire_lease(
        self,
        *,
        task_id: str,
        operation_id: str,
        engine: str,
        model_id: str,
        capability: str,
        owner_id: str = "agent",
        device_id: str = "gpu:0",
        ttl_sec: float | None = None,
        wait_timeout_sec: float = 30.0,
    ) -> GpuLease:
        """Acquire an exclusive GPU lease for one heavy generation task."""
        op_key = (operation_id or "").strip()
        if not op_key:
            raise ValueError("operation_id must be non-empty")
        self.reconcile()
        if op_key in self._leases_by_operation:
            raise DuplicateGpuLeaseError(
                f"GPU lease already active for operation_id={op_key}"
            )
        lock = self._lock_for(device_id)
        try:
            await asyncio.wait_for(lock.acquire(), timeout=max(0.01, float(wait_timeout_sec)))
        except asyncio.TimeoutError:
            raise GpuLeaseTimeoutError(
                f"Timed out waiting for GPU lease on {device_id}"
            ) from None

        try:
            self.reconcile()
            if op_key in self._leases_by_operation:
                raise DuplicateGpuLeaseError(
                    f"GPU lease already active for operation_id={op_key}"
                )
            await self._handoff_residency(device_id, engine, model_id)
            now = time.time()
            ttl = self._default_ttl_sec if ttl_sec is None else max(5.0, float(ttl_sec))
            lease = GpuLease(
                lease_id=f"gpu-lease-{uuid.uuid4().hex[:12]}",
                device_id=device_id,
                task_id=(task_id or op_key).strip(),
                operation_id=op_key,
                owner_id=(owner_id or "agent").strip(),
                engine=engine.strip().casefold(),
                model_id=model_id.strip(),
                capability=capability.strip().casefold(),
                pid=os.getpid(),
                acquired_at=now,
                expires_at=now + ttl,
                status="active",
            )
            self._active_leases[device_id] = lease
            self._leases_by_operation[op_key] = lease.lease_id
            self._leases_by_task[lease.task_id] = lease.lease_id
            self._persist_state()
            return lease
        except BaseException:
            if lock.locked():
                lock.release()
            raise

    async def release_lease(
        self,
        lease_id: str,
        *,
        status: str = "released",
        reason: str = "completed",
        unload_engine: bool = False,
    ) -> GpuLease | None:
        """Release an active GPU lease and unlock the device for the next job."""
        target_device: str | None = None
        lease: GpuLease | None = None
        for dev, active in self._active_leases.items():
            if active.lease_id == lease_id:
                target_device = dev
                lease = active
                break
        if lease is None or target_device is None:
            return None

        if unload_engine:
            hook = self._release_hooks.get(lease.engine)
            if hook is not None:
                try:
                    await hook(lease.engine, lease.model_id)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Engine release hook failed for %s: %s", lease.engine, exc)
            state = self._residency.get(target_device)
            if state is not None and state.engine == lease.engine:
                state.engine = ""
                state.model_id = ""
                state.updated_at = time.time()

        lease.status = status
        lease.released_at = time.time()
        lease.release_reason = reason
        self._active_leases.pop(target_device, None)
        self._leases_by_operation.pop(lease.operation_id, None)
        self._leases_by_task.pop(lease.task_id, None)
        self._record_history(lease)
        self._persist_state()

        lock = self._device_locks.get(target_device)
        if lock is not None and lock.locked():
            lock.release()
        return lease

    async def release_by_task(
        self,
        task_id: str,
        *,
        status: str = "released",
        reason: str = "completed",
        unload_engine: bool = False,
    ) -> GpuLease | None:
        lease_id = self._leases_by_task.get((task_id or "").strip())
        if not lease_id:
            return None
        return await self.release_lease(
            lease_id, status=status, reason=reason, unload_engine=unload_engine
        )

    @asynccontextmanager
    async def lease(
        self,
        *,
        task_id: str,
        operation_id: str,
        engine: str,
        model_id: str,
        capability: str,
        owner_id: str = "agent",
        device_id: str = "gpu:0",
        ttl_sec: float | None = None,
        wait_timeout_sec: float = 30.0,
    ) -> AsyncIterator[GpuLease]:
        """Context manager guaranteeing release on completion, error, or cancellation."""
        acquired = await self.acquire_lease(
            task_id=task_id,
            operation_id=operation_id,
            engine=engine,
            model_id=model_id,
            capability=capability,
            owner_id=owner_id,
            device_id=device_id,
            ttl_sec=ttl_sec,
            wait_timeout_sec=wait_timeout_sec,
        )
        try:
            yield acquired
        except asyncio.CancelledError:
            await self.release_lease(
                acquired.lease_id, status="cancelled", reason="cancelled"
            )
            raise
        except BaseException as exc:
            await self.release_lease(
                acquired.lease_id, status="failed", reason=f"error:{type(exc).__name__}"
            )
            raise
        else:
            await self.release_lease(
                acquired.lease_id, status="released", reason="completed"
            )

    def active_lease(self, device_id: str = "gpu:0") -> GpuLease | None:
        return self._active_leases.get(device_id)

    def lease_for_task(self, task_id: str) -> GpuLease | None:
        lease_id = self._leases_by_task.get((task_id or "").strip())
        if not lease_id:
            return None
        for active in self._active_leases.values():
            if active.lease_id == lease_id:
                return active
        return None

    def residency(self, device_id: str = "gpu:0") -> ResidencyState | None:
        return self._residency.get(device_id)

    def history(self) -> list[GpuLease]:
        return list(self._history)

    def snapshot(self) -> dict[str, Any]:
        self.reconcile()
        return {
            "active_leases": {dev: lease.to_dict() for dev, lease in self._active_leases.items()},
            "residency": {
                dev: {
                    "engine": state.engine,
                    "model_id": state.model_id,
                    "handoff_count": state.handoff_count,
                    "updated_at": state.updated_at,
                }
                for dev, state in self._residency.items()
            },
            "history_count": len(self._history),
        }


_DEFAULT_GPU_MANAGER: GpuLeaseManager | None = None


def get_gpu_lease_manager() -> GpuLeaseManager:
    """Return the single authoritative GPU Lease Manager for PrintFilm."""
    global _DEFAULT_GPU_MANAGER
    if _DEFAULT_GPU_MANAGER is None:
        state_path = Path(__file__).resolve().parents[2] / "static" / ".gpu_leases.json"
        _DEFAULT_GPU_MANAGER = GpuLeaseManager(state_file=state_path)
    return _DEFAULT_GPU_MANAGER
