"""Single GPU Owner and Lease manager for local heavy media generation.

PrintFilm keeps one authoritative GPU lease coordinator so concurrent agents or
generation handlers serialize heavy image/video workloads on a single device,
perform orderly engine residency handoff without blind process termination, and
reconcile interrupted leases after crashes.
"""
from __future__ import annotations

import asyncio
import ctypes
import errno
import json
import logging
import math
import os
import tempfile
import threading
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import ExitStack, asynccontextmanager, contextmanager
from contextvars import ContextVar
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


_WIN_SYNCHRONIZE = 0x00100000
_WIN_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_WIN_WAIT_OBJECT_0 = 0x00000000
_WIN_WAIT_TIMEOUT = 0x00000102
_WIN_WAIT_FAILED = 0xFFFFFFFF
_WIN_ERROR_ACCESS_DENIED = 5
_WIN_ERROR_INVALID_PARAMETER = 87
_WIN_MAX_PID = 0xFFFFFFFF


def _windows_kernel32() -> Any:
    """Return a kernel32 handle with explicit 64-bit-safe Win32 signatures."""
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    return kernel32


def _pid_alive_windows(pid: int) -> bool:
    """Non-destructive Windows process liveness check via OpenProcess/WaitForSingleObject."""
    if pid > _WIN_MAX_PID:
        return False

    kernel32 = _windows_kernel32()
    ctypes.set_last_error(0)
    access = _WIN_SYNCHRONIZE | _WIN_PROCESS_QUERY_LIMITED_INFORMATION
    handle = kernel32.OpenProcess(access, False, pid)
    if not handle:
        err = ctypes.get_last_error()
        if err == _WIN_ERROR_INVALID_PARAMETER:
            return False
        if err == _WIN_ERROR_ACCESS_DENIED:
            return True
        # Fail-safe: unknown OpenProcess error must not mark a potentially live owner as dead.
        return True
    try:
        ctypes.set_last_error(0)
        wait_result = kernel32.WaitForSingleObject(handle, 0)
        if wait_result == _WIN_WAIT_OBJECT_0:
            return False
        if wait_result == _WIN_WAIT_TIMEOUT:
            return True
        # WAIT_FAILED or unexpected return value: fail-safe True.
        return True
    finally:
        kernel32.CloseHandle(handle)


def _pid_alive_posix(pid: int) -> bool:
    """POSIX non-destructive process liveness check via signal 0."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError as exc:
        if exc.errno == errno.ESRCH:
            return False
        if exc.errno == errno.EPERM:
            return True
        return True
    return True


def _pid_alive(pid: int) -> bool:
    """Check if an OS process ID is alive without terminating the target process."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if os.name == "nt":
        return _pid_alive_windows(pid)
    return _pid_alive_posix(pid)


_PROCESS_STATE_LOCKS_GUARD = threading.Lock()
_PROCESS_STATE_LOCKS: dict[str, threading.Lock] = {}


def _process_lock_for_path(path: Path) -> threading.Lock:
    """Return a process-wide mutex shared by all GpuLeaseManager instances for the same state file."""
    key = os.path.normcase(str(path.resolve()))
    with _PROCESS_STATE_LOCKS_GUARD:
        lock = _PROCESS_STATE_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _PROCESS_STATE_LOCKS[key] = lock
        return lock


_WIN_LOCKFILE_EXCLUSIVE_LOCK = 0x00000002


class _WinOverlapped(ctypes.Structure):
    _fields_ = [
        ("Internal", ctypes.c_void_p),
        ("InternalHigh", ctypes.c_void_p),
        ("Offset", ctypes.c_uint32),
        ("OffsetHigh", ctypes.c_uint32),
        ("hEvent", ctypes.c_void_p),
    ]


def _windows_lockfile_apis() -> Any:
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.LockFileEx.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(_WinOverlapped),
    ]
    kernel32.LockFileEx.restype = wintypes.BOOL
    kernel32.UnlockFileEx.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(_WinOverlapped),
    ]
    kernel32.UnlockFileEx.restype = wintypes.BOOL
    return kernel32


class _LockBusy(GpuLeaseError):
    pass


@contextmanager
def _os_file_lock(lock_path: Path, *, blocking: bool = True) -> Iterator[None]:
    """Acquire an OS-level exclusive lock that the kernel automatically releases on crash."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        if os.name == "nt":
            import msvcrt

            handle = msvcrt.get_osfhandle(fd)
            kernel32 = _windows_lockfile_apis()
            overlapped = _WinOverlapped()
            ctypes.set_last_error(0)
            ok = kernel32.LockFileEx(
                handle, _WIN_LOCKFILE_EXCLUSIVE_LOCK | (0 if blocking else 1), 0, 1, 0, ctypes.byref(overlapped)
            )
            if not ok:
                err = ctypes.get_last_error()
                if not blocking and err == 33:  # ERROR_LOCK_VIOLATION
                    raise _LockBusy(str(lock_path))
                raise OSError(err, f"LockFileEx failed for {lock_path} (WinError {err})")
            try:
                yield
            finally:
                kernel32.UnlockFileEx(handle, 0, 1, 0, ctypes.byref(overlapped))
        else:
            import fcntl

            try:
                fcntl.flock(fd, fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise _LockBusy(str(lock_path)) from exc
            try:
                yield
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    ) as stream:
        stream.write(json.dumps(payload, ensure_ascii=False, indent=2))
        stream.flush()
        os.fsync(stream.fileno())
        tmp_name = stream.name
    try:
        for attempt in range(5):
            try:
                os.replace(tmp_name, path)
                break
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.01 * (attempt + 1))
    finally:
        Path(tmp_name).unlink(missing_ok=True)


class GpuLeaseManager:
    """Single-GPU lease coordinator with cross-process atomic ownership and crash reconciliation."""

    def __init__(
        self,
        *,
        state_file: Path | None = None,
        default_ttl_sec: float = 1800.0,
        pid_alive_checker: Callable[[int], bool] | None = None,
    ) -> None:
        self._state_file = state_file
        self._state_seen = False
        self._lock_file = (
            state_file.with_suffix(state_file.suffix + ".lock")
            if state_file is not None
            else None
        )
        self._local_tx_lock = (
            _process_lock_for_path(state_file)
            if state_file is not None
            else threading.Lock()
        )
        self._default_ttl_sec = max(10.0, float(default_ttl_sec))
        self._pid_alive = pid_alive_checker or _pid_alive
        self._active_leases: dict[str, GpuLease] = {}
        self._leases_by_operation: dict[str, str] = {}
        self._leases_by_task: dict[str, str] = {}
        self._residency: dict[str, ResidencyState] = {}
        self._release_hooks: dict[str, EngineHook] = {}
        self._load_hooks: dict[str, EngineHook] = {}
        self._history: list[GpuLease] = []
        self._max_history = 200
        self._caller_lease: ContextVar[GpuLease | None] = ContextVar("gpu_caller_lease", default=None)
        try:
            with self._state_transaction():
                self._load_state_from_disk()
        except _LockBusy:
            # Async callers can construct a manager while another process owns the lock.
            # Every ownership transaction reloads authoritative state before deciding.
            pass

    @contextmanager
    def _state_transaction(self, *, blocking: bool | None = None) -> Iterator[None]:
        if blocking is None:
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                blocking = True
            else:
                blocking = False
        if not self._local_tx_lock.acquire(blocking=blocking):
            raise _LockBusy("GPU state transaction busy")
        try:
            with ExitStack() as stack:
                if self._lock_file is not None:
                    stack.enter_context(_os_file_lock(self._lock_file, blocking=blocking))
                yield
        finally:
            self._local_tx_lock.release()

    @asynccontextmanager
    async def _async_transaction(self, deadline: float | None = None):
        with ExitStack() as stack:
            while True:
                try:
                    stack.enter_context(self._state_transaction(blocking=False))
                    break
                except _LockBusy:
                    if deadline is not None and time.monotonic() >= deadline:
                        raise GpuLeaseTimeoutError("Timed out waiting for GPU state lock") from None
                    await asyncio.sleep(0.01)
            yield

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
        if self._state_file is None:
            return
        self._active_leases.clear()
        self._leases_by_operation.clear()
        self._leases_by_task.clear()
        self._residency.clear()
        try:
            raw_text = self._state_file.read_text(encoding="utf-8")
        except FileNotFoundError:
            if self._state_seen:
                raise GpuLeaseError("Previously initialized GPU state file is missing")
            return
        self._state_seen = True
        data = json.loads(raw_text)
        if not isinstance(data, dict) or type(data.get("schema_version")) is not int or data["schema_version"] != 1:
            raise GpuLeaseError("Invalid GPU lease schema")
        if not isinstance(data.get("active_leases"), list) or not isinstance(data.get("residency"), list):
            raise GpuLeaseError("Invalid GPU lease state collections")
        active_leases = {}
        leases_by_operation = {}
        leases_by_task = {}
        lease_ids = set()
        for raw in data["active_leases"]:
            identifiers = ("lease_id", "device_id", "operation_id", "task_id")
            if not isinstance(raw, dict) or any(not isinstance(raw.get(k), str) or not raw[k].strip() for k in identifiers):
                raise GpuLeaseError("Invalid GPU lease identity")
            if any(not isinstance(raw.get(k), str) for k in ("owner_id", "engine", "model_id", "capability")):
                raise GpuLeaseError("Invalid GPU lease fields")
            if (raw.get("status", "active") != "active" or type(raw.get("pid")) is not int
                    or raw["pid"] <= 0 or any(type(raw.get(k)) not in (int, float)
                    or not math.isfinite(raw[k]) or raw[k] < 0 for k in ("acquired_at", "expires_at"))):
                raise GpuLeaseError("Invalid GPU lease ownership")
            lease = GpuLease.from_dict(raw)
            if (lease.device_id in active_leases or lease.operation_id in leases_by_operation
                    or lease.lease_id in lease_ids or lease.task_id in leases_by_task):
                raise GpuLeaseError("Conflicting GPU leases")
            active_leases[lease.device_id] = lease
            leases_by_operation[lease.operation_id] = lease.lease_id
            leases_by_task[lease.task_id] = lease.lease_id
            lease_ids.add(lease.lease_id)
        residency = {}
        for raw in data["residency"]:
            if not isinstance(raw, dict) or not isinstance(raw.get("device_id"), str) or not raw["device_id"].strip():
                raise GpuLeaseError("Invalid GPU residency")
            state = ResidencyState(**raw)
            if (state.device_id in residency or not isinstance(state.engine, str)
                    or not isinstance(state.model_id, str) or type(state.handoff_count) is not int
                    or state.handoff_count < 0 or type(state.updated_at) not in (float, int)
                    or not math.isfinite(state.updated_at)):
                raise GpuLeaseError("Invalid GPU residency fields")
            residency[state.device_id] = state
        self._active_leases = active_leases
        self._leases_by_operation = leases_by_operation
        self._leases_by_task = leases_by_task
        self._residency = residency

    def _persist_state_unlocked(self) -> None:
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
            self._state_seen = True
        except Exception:
            self._load_state_from_disk()
            raise

    def _persist_state(self) -> None:
        # Ark binds the upstream task ID on the returned lease after submission.
        # Commit only that binding against the current durable owner.
        binding = self._caller_lease.get()
        if binding is None:
            raise GpuLeaseError("Missing GPU task binding owner")
        task_id = binding.task_id
        with self._state_transaction():
            self._load_state_from_disk()
            current = self._active_leases.get(binding.device_id)
            if current is None or current.lease_id != binding.lease_id:
                raise GpuLeaseError("Lost GPU task binding ownership")
            if self._leases_by_task.get(task_id) not in (None, current.lease_id):
                raise GpuLeaseError("Conflicting GPU task binding")
            self._leases_by_task = {key: owner for key, owner in self._leases_by_task.items()
                                    if owner != current.lease_id}
            current.task_id = task_id
            self._leases_by_task[task_id] = current.lease_id
            self._persist_state_unlocked()

    def _record_history(self, lease: GpuLease) -> None:
        self._history.append(lease)
        if len(self._history) > self._max_history:
            self._history = self._history[-self._max_history :]

    def _reconcile_unlocked(self, *, now: float | None = None) -> list[GpuLease]:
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
            reconciled.append(lease)
            logger.info(
                "Reconciled stale GPU lease=%s device=%s task=%s reason=%s",
                lease.lease_id,
                device_id,
                lease.task_id,
                reason,
            )
        if reconciled:
            self._persist_state_unlocked()
            for lease in reconciled:
                self._record_history(lease)
        return reconciled

    def reconcile(self, *, now: float | None = None) -> list[GpuLease]:
        """Atomically reload, reconcile expired/orphaned leases, and persist updated ownership.

        Never terminates external OS processes; only clears stale ownership records.
        """
        with self._state_transaction():
            self._load_state_from_disk()
            return self._reconcile_unlocked(now=now)

    async def _handoff_residency(
        self,
        device_id: str,
        lease_id: str,
        ttl: float,
        engine: str,
        model_id: str,
        previous_residency: tuple[str, str],
    ) -> GpuLease:
        engine_key = engine.strip().casefold()
        prev_engine, prev_model = previous_residency
        switched = bool(prev_engine and (prev_engine != engine_key or prev_model != model_id))
        if switched:
            prev_release = self._release_hooks.get(prev_engine)
            if prev_release is not None:
                await prev_release(prev_engine, prev_model)
        if prev_engine != engine_key or prev_model != model_id:
            load_hook = self._load_hooks.get(engine_key)
            if load_hook is not None:
                await load_hook(engine_key, model_id)
        async with self._async_transaction():
            self._load_state_from_disk()
            lease = self._active_leases.get(device_id)
            if lease is None or lease.lease_id != lease_id or lease.expires_at != 0:
                raise GpuLeaseError("Handoff lost GPU lease ownership")
            lease.expires_at = time.time() + ttl
            state = self._residency.get(device_id)
            if state is None:
                state = ResidencyState(device_id=device_id)
                self._residency[device_id] = state
            if switched:
                state.handoff_count += 1
            if state.engine != engine_key or state.model_id != model_id:
                state.engine = engine_key
                state.model_id = model_id
                state.updated_at = time.time()
            self._persist_state_unlocked()
            return lease

    async def _try_acquire_atomic(
        self,
        *,
        task_id: str,
        operation_id: str,
        engine: str,
        model_id: str,
        capability: str,
        owner_id: str,
        device_id: str,
        deadline: float,
    ) -> tuple[GpuLease | None, tuple[str, str]]:
        """Attempt one atomic ownership check + reconcile + claim + persist transaction."""
        async with self._async_transaction(deadline):
            self._load_state_from_disk()
            self._reconcile_unlocked()
            if operation_id in self._leases_by_operation:
                raise DuplicateGpuLeaseError(
                    f"GPU lease already active for operation_id={operation_id}"
                )
            if device_id in self._active_leases:
                return None, ("", "")
            now = time.time()
            task_id = task_id.strip() or operation_id
            if task_id in self._leases_by_task:
                raise DuplicateGpuLeaseError("GPU task already active")
            lease = GpuLease(
                lease_id=f"gpu-lease-{uuid.uuid4().hex[:12]}",
                device_id=device_id,
                task_id=(task_id or operation_id).strip(),
                operation_id=operation_id,
                owner_id=(owner_id or "agent").strip(),
                engine=engine.strip().casefold(),
                model_id=model_id.strip(),
                capability=capability.strip().casefold(),
                pid=os.getpid(),
                acquired_at=now,
                expires_at=0.0,  # Handoff reservation expires on owner death only.
                status="active",
            )
            prev_state = self._residency.get(device_id)
            prev_residency = (prev_state.engine, prev_state.model_id) if prev_state else ("", "")
            self._active_leases[device_id] = lease
            self._leases_by_operation[operation_id] = lease.lease_id
            self._leases_by_task[lease.task_id] = lease.lease_id
            self._persist_state_unlocked()
            return lease, prev_residency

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
        """Acquire an exclusive, cross-process atomic GPU lease for one heavy generation task."""
        op_key = (operation_id or "").strip()
        if not op_key:
            raise ValueError("operation_id must be non-empty")
        ttl = self._default_ttl_sec if ttl_sec is None else max(5.0, float(ttl_sec))
        if not math.isfinite(ttl) or not device_id.strip():
            raise ValueError("GPU lease requires a finite TTL and a device ID")

        deadline = time.monotonic() + max(0.01, float(wait_timeout_sec))
        lease: GpuLease | None = None
        prev_residency = ("", "")

        while True:
            lease, prev_residency = await self._try_acquire_atomic(
                task_id=task_id,
                operation_id=op_key,
                engine=engine,
                model_id=model_id,
                capability=capability,
                owner_id=owner_id,
                device_id=device_id,
                deadline=deadline,
            )
            if lease is not None:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise GpuLeaseTimeoutError(
                    f"Timed out waiting for GPU lease on {device_id}"
                )
            await asyncio.sleep(min(0.02, remaining))

        try:
            owned = await self._handoff_residency(device_id, lease.lease_id, ttl, engine, model_id, prev_residency)
            self._caller_lease.set(owned)
            return owned
        except asyncio.CancelledError:
            await self._release_lease(
                lease.lease_id, handoff=True, status="cancelled", reason="handoff_cancelled"
            )
            raise
        except BaseException as exc:
            await self._release_lease(
                lease.lease_id, handoff=True, status="failed", reason=f"handoff_error:{type(exc).__name__}"
            )
            raise

    async def release_lease(
        self,
        lease_id: str,
        *,
        status: str = "released",
        reason: str = "completed",
        unload_engine: bool = False,
    ) -> GpuLease | None:
        return await self._release_lease(lease_id, status=status, reason=reason, unload_engine=unload_engine)

    async def _release_lease(
        self, lease_id: str, *, status: str, reason: str, unload_engine: bool = False, handoff: bool = False
    ) -> GpuLease | None:
        """Atomically release an active GPU lease and persist the updated ownership state."""
        hook: EngineHook | None = None
        hook_engine = ""
        hook_model = ""
        target_device: str | None = None

        async with self._async_transaction():
            self._load_state_from_disk()
            for dev, active in self._active_leases.items():
                if active.lease_id == lease_id:
                    if active.expires_at == 0 and not handoff:
                        raise GpuLeaseError("GPU handoff in progress")
                    target_device = dev
                    hook_engine = active.engine
                    hook_model = active.model_id
                    if unload_engine:
                        # The process executing the hook owns the reservation,
                        # even when it is releasing another process's lease.
                        original_owner = (active.pid, active.expires_at)
                        active.pid = os.getpid()
                        active.expires_at = 0
                        self._persist_state_unlocked()
                    break
        if target_device is None:
            return None

        try:
            if unload_engine:
                hook = self._release_hooks.get(hook_engine)
                if hook is not None:
                    await hook(hook_engine, hook_model)
            async with self._async_transaction():
                self._load_state_from_disk()
                lease = self._active_leases.get(target_device)
                if lease is None or lease.lease_id != lease_id:
                    return None
                if lease.expires_at == 0 and not (unload_engine or handoff):
                    raise GpuLeaseError("GPU handoff in progress")
                if unload_engine:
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
                self._persist_state_unlocked()
                self._record_history(lease)
                return lease
        except BaseException:
            if unload_engine:
                async with self._async_transaction():
                    self._load_state_from_disk()
                    current = self._active_leases.get(target_device)
                    if current is not None and current.lease_id == lease_id:
                        current.pid, current.expires_at = original_owner
                        self._persist_state_unlocked()
            raise

    async def release_by_task(
        self,
        task_id: str,
        *,
        status: str = "released",
        reason: str = "completed",
        unload_engine: bool = False,
    ) -> GpuLease | None:
        key = (task_id or "").strip()
        if not key:
            return None
        async with self._async_transaction():
            self._load_state_from_disk()
            lease_id = self._leases_by_task.get(key)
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
        with self._state_transaction():
            self._load_state_from_disk()
            return self._active_leases.get(device_id)

    def lease_for_task(self, task_id: str) -> GpuLease | None:
        key = (task_id or "").strip()
        if not key:
            return None
        with self._state_transaction():
            self._load_state_from_disk()
            lease_id = self._leases_by_task.get(key)
            if not lease_id:
                return None
            for active in self._active_leases.values():
                if active.lease_id == lease_id:
                    return active
            return None

    def residency(self, device_id: str = "gpu:0") -> ResidencyState | None:
        with self._state_transaction():
            self._load_state_from_disk()
            return self._residency.get(device_id)

    def history(self) -> list[GpuLease]:
        return list(self._history)

    def snapshot(self) -> dict[str, Any]:
        with self._state_transaction():
            self._load_state_from_disk()
            self._reconcile_unlocked()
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
