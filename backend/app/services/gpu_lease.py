"""Single GPU Owner and Lease manager for local heavy media generation.

PrintFilm keeps one authoritative GPU lease coordinator so concurrent agents or
generation handlers serialize heavy image/video workloads on a single device,
perform orderly engine residency handoff without blind process termination, and
reconcile interrupted leases after crashes.
"""
from __future__ import annotations

import asyncio
import contextvars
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


ENGINE_HOOK_NOT_CONFIGURED = "ENGINE_HOOK_NOT_CONFIGURED"
ENGINE_NOT_CONFIGURED = "ENGINE_NOT_CONFIGURED"

_CURRENT_HOOK_CONTEXT: contextvars.ContextVar[dict[str, str]] = contextvars.ContextVar(
    "gpu_engine_hook_context", default={}
)


def current_hook_context() -> dict[str, str]:
    """Return the active GPU lease context (device_id, operation_id, lease_id) during hook execution."""
    return dict(_CURRENT_HOOK_CONTEXT.get() or {})


class EngineHookError(GpuLeaseError):
    """Raised when an engine load/unload hook fails during GPU residency handoff."""

    code = "ENGINE_HOOK_ERROR"


class EngineHookNotConfiguredError(EngineHookError):
    """Raised fail-closed when real GPU engine load/unload hooks are not configured."""

    code = ENGINE_NOT_CONFIGURED


class VramAdmissionError(GpuLeaseError):
    """KNIFE-10 P1-1: manifest VRAM admission gate failures (fail-closed)."""

    code = "VRAM_ADMISSION_FAILED"


class VramUnknownError(VramAdmissionError):
    """Available VRAM could not be measured (nvidia-smi unavailable/invalid); refuse to start."""

    code = "VRAM_UNKNOWN"


class VramInsufficientError(VramAdmissionError):
    """Measured available VRAM is below the manifest-required VRAM; refuse to start."""

    code = "VRAM_INSUFFICIENT"


MANUAL_RECOVERY_REQUIRED = "MANUAL_RECOVERY_REQUIRED"
TERMINAL_VERIFIED_STATUSES = frozenset({"succeeded", "failed", "cancelled"})
VALID_AUDIT_PHASES = frozenset({"PREPARED", "COMMITTED", "ABORTED", "REJECTED"})
DEFAULT_EVIDENCE_MAX_AGE_SEC = 30.0
_VERIFIER_TOKEN = object()

RECOVERY_PENDING = "PENDING"
RECOVERY_IN_PROGRESS = "IN_PROGRESS"
RECOVERY_READY = "READY"
RECOVERY_FAILED = "FAILED"


@dataclass(frozen=True)
class VerifiedTerminationEvidence:
    """System-issued, immutable engine termination evidence bound to a specific GPU lease.

    Cannot be forged from operator free-text input; must be issued by an internal
    engine/provider verifier after querying the formal upstream task status interface.
    """

    lease_id: str
    device_id: str
    operation_id: str
    provider_task_id: str
    upstream_status: str
    source: str
    endpoint: str
    verified_at: float
    expires_at: float
    detail: str
    _issuer_token: object = field(repr=False, compare=False)
    lease_revision: int | None = None

    @classmethod
    def issue(
        cls,
        *,
        lease_id: str,
        device_id: str,
        operation_id: str,
        provider_task_id: str,
        upstream_status: str,
        source: str,
        endpoint: str,
        detail: str,
        verified_at: float | None = None,
        max_age_sec: float = DEFAULT_EVIDENCE_MAX_AGE_SEC,
        lease_revision: int | None = None,
    ) -> "VerifiedTerminationEvidence":
        status = str(upstream_status or "").strip().casefold()
        if status not in TERMINAL_VERIFIED_STATUSES:
            raise GpuLeaseError(
                f"MANUAL_RECOVERY_REQUIRED: non-terminal upstream status cannot be issued as termination evidence: {upstream_status!r}"
            )
        src = str(source or "").strip()
        if not src.startswith(("provider_adapter:", "engine_verifier:")):
            raise GpuLeaseError(
                "MANUAL_RECOVERY_REQUIRED: termination evidence must originate from a trusted system verifier"
            )
        clean_endpoint = str(endpoint or "").strip().rstrip("/")
        if src.startswith("provider_adapter:") and not clean_endpoint:
            raise GpuLeaseError(
                "MANUAL_RECOVERY_REQUIRED: missing endpoint in provider adapter termination evidence"
            )
        for field_name, val in (
            ("lease_id", lease_id),
            ("device_id", device_id),
            ("operation_id", operation_id),
            ("provider_task_id", provider_task_id),
            ("detail", detail),
        ):
            if not str(val or "").strip():
                raise GpuLeaseError(f"MANUAL_RECOVERY_REQUIRED: missing {field_name} in termination evidence")
        ts = time.time() if verified_at is None else float(verified_at)
        ttl = max(0.001, float(max_age_sec))
        if not math.isfinite(ts) or not math.isfinite(ttl):
            raise GpuLeaseError("MANUAL_RECOVERY_REQUIRED: invalid termination evidence timestamp")
        rev = int(lease_revision) if lease_revision is not None else None
        if rev is not None and rev < 0:
            raise GpuLeaseError("MANUAL_RECOVERY_REQUIRED: invalid lease_revision in termination evidence")
        return cls(
            lease_id=str(lease_id).strip(),
            device_id=str(device_id).strip(),
            operation_id=str(operation_id).strip(),
            provider_task_id=str(provider_task_id).strip(),
            upstream_status=status,
            source=src,
            endpoint=clean_endpoint,
            verified_at=ts,
            expires_at=ts + ttl,
            detail=str(detail).strip(),
            _issuer_token=_VERIFIER_TOKEN,
            lease_revision=rev,
        )

    def to_audit_dict(self) -> dict[str, Any]:
        return {
            "lease_id": self.lease_id,
            "device_id": self.device_id,
            "operation_id": self.operation_id,
            "provider_task_id": self.provider_task_id,
            "upstream_status": self.upstream_status,
            "source": self.source,
            "endpoint": self.endpoint,
            "verified_at": self.verified_at,
            "expires_at": self.expires_at,
            "detail": self.detail,
            "lease_revision": self.lease_revision,
        }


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

    upstream_endpoint: str = ""
    upstream_state: str = ""
    retention_reason: str = ""
    last_upstream_confirmed_at: float | None = None
    upstream_unknown_since: float | None = None
    last_reconciliation_at: float | None = None
    recovery_status: str = ""
    state_revision: int = 0
    upstream_protocol: str = ""
    upstream_api_format: str = ""

    @property
    def is_upstream_tracked(self) -> bool:
        """True when ownership depends on an external/remote upstream task rather than local PID."""
        return bool(
            self.upstream_endpoint
            or (
                self.engine == "local-video"
                and self.task_id.startswith("local-video:")
                and self.task_id != self.operation_id
            )
        )

    def is_tracking_lost(self, now: float | None = None) -> bool:
        """True when TTL has elapsed without recent upstream liveness confirmation."""
        current = time.time() if now is None else float(now)
        return bool(
            self.is_upstream_tracked
            and self.expires_at > 0
            and current >= self.expires_at
            and self.upstream_unknown_since is not None
        )

    def requires_manual_recovery(self, now: float | None = None) -> bool:
        """True when an upstream-tracked lease is unknown/unverified and needs operator review."""
        return bool(
            self.recovery_status == MANUAL_RECOVERY_REQUIRED
            or (self.is_upstream_tracked and self.upstream_state == "unknown")
            or self.is_tracking_lost(now)
        )

    def diagnostic_dict(self, now: float | None = None) -> dict[str, Any]:
        """Structured operational diagnostics for snapshot and Admin inspection."""
        current = time.time() if now is None else float(now)
        manual_required = self.requires_manual_recovery(current)
        unknown_duration = (
            max(0.0, current - self.upstream_unknown_since)
            if self.upstream_unknown_since is not None
            else None
        )
        payload = self.to_dict()
        payload.update(
            {
                "provider_task_id": self.task_id,
                "unknown_duration_sec": round(unknown_duration, 3) if unknown_duration is not None else None,
                "tracking_lost": self.is_tracking_lost(current),
                "manual_recovery_required": manual_required,
                "recovery_status": (
                    MANUAL_RECOVERY_REQUIRED if manual_required else (self.recovery_status or "HEALTHY")
                ),
            }
        )
        return payload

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
            "upstream_endpoint": self.upstream_endpoint,
            "upstream_state": self.upstream_state,
            "retention_reason": self.retention_reason,
            "last_upstream_confirmed_at": self.last_upstream_confirmed_at,
            "upstream_unknown_since": self.upstream_unknown_since,
            "last_reconciliation_at": self.last_reconciliation_at,
            "recovery_status": self.recovery_status,
            "state_revision": self.state_revision,
            "upstream_protocol": self.upstream_protocol,
            "upstream_api_format": self.upstream_api_format,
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
            upstream_endpoint=str(data.get("upstream_endpoint") or ""),
            upstream_state=str(data.get("upstream_state") or ""),
            retention_reason=str(data.get("retention_reason") or ""),
            last_upstream_confirmed_at=(
                float(data["last_upstream_confirmed_at"])
                if data.get("last_upstream_confirmed_at") is not None
                else None
            ),
            upstream_unknown_since=(
                float(data["upstream_unknown_since"])
                if data.get("upstream_unknown_since") is not None
                else None
            ),
            last_reconciliation_at=(
                float(data["last_reconciliation_at"])
                if data.get("last_reconciliation_at") is not None
                else None
            ),
            recovery_status=str(data.get("recovery_status") or ""),
            state_revision=int(data.get("state_revision") or 0),
            upstream_protocol=str(data.get("upstream_protocol") or ""),
            upstream_api_format=str(data.get("upstream_api_format") or ""),
        )


@dataclass
class ResidencyState:
    """Tracks which engine and model are currently resident on a GPU device."""

    device_id: str
    engine: str = ""
    model_id: str = ""
    updated_at: float = 0.0
    handoff_count: int = 0
    verified: bool = False
    status: str = "UNVERIFIED"  # LOADED | UNLOADED | UNVERIFIED | ENGINE_HOOK_NOT_CONFIGURED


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
    # os.kill() raises OverflowError for PIDs exceeding the C signed int range.
    if pid > 2**31 - 1:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OverflowError:
        return False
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
        vram_query: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        self._state_file = state_file
        self._state_seen = False
        self._lock_file = (
            state_file.with_suffix(state_file.suffix + ".lock")
            if state_file is not None
            else None
        )
        self._recovery_lock_file = (
            state_file.with_suffix(state_file.suffix + ".recovery.lock")
            if state_file is not None
            else None
        )
        self._recovery_state_file = (
            state_file.with_suffix(state_file.suffix + ".recovery.json")
            if state_file is not None
            else None
        )
        self._audit_file = (
            state_file.with_suffix(state_file.suffix + ".audit.jsonl")
            if state_file is not None
            else None
        )
        self._local_tx_lock = (
            _process_lock_for_path(state_file)
            if state_file is not None
            else threading.Lock()
        )
        self._local_recovery_lock = (
            _process_lock_for_path(self._recovery_lock_file)
            if self._recovery_lock_file is not None
            else threading.Lock()
        )
        self._audit_records: list[dict[str, Any]] = []
        self._pending_audit_commits: dict[str, dict[str, Any]] = {}
        self._require_startup_recovery: bool = False
        self._in_memory_recovery_state: dict[str, Any] | None = None
        self._default_ttl_sec = max(10.0, float(default_ttl_sec))
        self._pid_alive = pid_alive_checker or _pid_alive
        # KNIFE-10 P1-1：VRAM 實測查詢可注入（測試用）；None 時延遲呼叫 engine_controller.query_nvidia_smi。
        self._vram_query = vram_query
        self._active_leases: dict[str, GpuLease] = {}
        self._leases_by_operation: dict[str, str] = {}
        self._leases_by_task: dict[str, str] = {}
        self._residency: dict[str, ResidencyState] = {}
        self._release_hooks: dict[str, EngineHook] = {}
        self._load_hooks: dict[str, EngineHook] = {}
        self._history: list[GpuLease] = []
        self._max_history = 200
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
        self._pending_audit_commits.clear()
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
        raw_pending = data.get("pending_audit_commits", {})
        if not isinstance(raw_pending, dict):
            raise GpuLeaseError("Invalid GPU pending audit commits")
        pending_audit_commits: dict[str, dict[str, Any]] = {}
        for tx_id, tx_rec in raw_pending.items():
            if not isinstance(tx_id, str) or not tx_id.strip() or not isinstance(tx_rec, dict):
                raise GpuLeaseError("Invalid GPU pending audit commit entry")
            pending_audit_commits[tx_id] = dict(tx_rec)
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
            allowed_keys = {"device_id", "engine", "model_id", "updated_at", "handoff_count", "verified", "status"}
            if not set(raw.keys()).issubset(allowed_keys):
                raise GpuLeaseError("Invalid GPU residency fields")
            state = ResidencyState(
                device_id=raw["device_id"],
                engine=raw.get("engine", ""),
                model_id=raw.get("model_id", ""),
                updated_at=raw.get("updated_at", 0.0),
                handoff_count=raw.get("handoff_count", 0),
                verified=bool(raw.get("verified", False)),
                status=str(raw.get("status") or ("LOADED" if raw.get("verified") else "UNVERIFIED")),
            )
            if (state.device_id in residency or not isinstance(state.engine, str)
                    or not isinstance(state.model_id, str) or type(state.handoff_count) is not int
                    or state.handoff_count < 0 or type(state.updated_at) not in (float, int)
                    or not math.isfinite(state.updated_at)
                    or ("verified" in raw and not isinstance(raw["verified"], bool))
                    or ("status" in raw and not isinstance(raw["status"], str))):
                raise GpuLeaseError("Invalid GPU residency fields")
            residency[state.device_id] = state
        self._active_leases = active_leases
        self._leases_by_operation = leases_by_operation
        self._leases_by_task = leases_by_task
        self._residency = residency
        self._pending_audit_commits = pending_audit_commits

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
                    "verified": state.verified,
                    "status": state.status,
                }
                for state in self._residency.values()
            ],
        }
        if self._pending_audit_commits:
            payload["pending_audit_commits"] = dict(self._pending_audit_commits)
        try:
            _write_json_atomic(self._state_file, payload)
            self._state_seen = True
        except Exception:
            self._load_state_from_disk()
            raise

    async def bind_upstream_task(
        self,
        lease: GpuLease,
        task_id: str,
        endpoint: str,
        *,
        upstream_state: str = "submitted",
        retention_reason: str = "upstream_submitted",
        protocol: str = "",
        api_format: str = "",
    ) -> GpuLease:
        """Pin remote execution to this lease until its upstream task is terminal."""
        async with self._async_transaction():
            self._load_state_from_disk()
            current = self._active_leases.get(lease.device_id)
            if current is None or current.lease_id != lease.lease_id:
                raise GpuLeaseError("Lost GPU task binding ownership")
            if self._leases_by_task.get(task_id) not in (None, current.lease_id):
                raise GpuLeaseError("Conflicting GPU task binding")
            now = time.time()
            self._leases_by_task.pop(current.task_id, None)
            current.task_id = task_id
            current.upstream_endpoint = endpoint
            current.upstream_state = upstream_state
            current.retention_reason = retention_reason
            if protocol:
                current.upstream_protocol = str(protocol).strip().casefold()
            if api_format:
                current.upstream_api_format = str(api_format).strip().casefold()
            current.last_upstream_confirmed_at = now
            current.upstream_unknown_since = None
            current.state_revision += 1
            self._leases_by_task[task_id] = current.lease_id
            self._persist_state_unlocked()
            return current

    async def renew_upstream_lease(
        self,
        lease_id: str,
        *,
        upstream_state: str,
        retention_reason: str = "",
        ttl_sec: float | None = None,
        confirmed_alive: bool = False,
        recovery_status: str | None = None,
        reconciled: bool = False,
        now: float | None = None,
    ) -> GpuLease:
        """Update upstream lifecycle metadata and extend TTL only on verified upstream liveness."""
        async with self._async_transaction():
            self._load_state_from_disk()
            current = next(
                (active for active in self._active_leases.values() if active.lease_id == lease_id),
                None,
            )
            if current is None:
                raise GpuLeaseError("Lost GPU lease ownership during renewal")
            if current.expires_at == 0:
                raise GpuLeaseError("GPU handoff in progress")
            ts = time.time() if now is None else float(now)
            current.upstream_state = str(upstream_state or "").strip() or current.upstream_state
            if retention_reason:
                current.retention_reason = str(retention_reason).strip()
            if reconciled:
                current.last_reconciliation_at = ts
            if confirmed_alive:
                renew_ttl = self._default_ttl_sec if ttl_sec is None else max(5.0, float(ttl_sec))
                if not math.isfinite(renew_ttl):
                    raise ValueError("GPU lease renewal requires a finite TTL")
                current.expires_at = max(current.expires_at, ts + renew_ttl)
                current.last_upstream_confirmed_at = ts
                current.upstream_unknown_since = None
                current.recovery_status = (
                    str(recovery_status).strip() if recovery_status is not None else "RECOVERED_ACTIVE"
                )
            else:
                if current.upstream_unknown_since is None:
                    current.upstream_unknown_since = ts
                if recovery_status is not None:
                    current.recovery_status = str(recovery_status).strip()
                elif current.upstream_state == "unknown":
                    current.recovery_status = MANUAL_RECOVERY_REQUIRED
                logger.warning(
                    "Conservatively retaining GPU lease=%s device=%s task=%s state=%s recovery_status=%s reason=%s expires_at=%.3f",
                    current.lease_id,
                    current.device_id,
                    current.task_id,
                    current.upstream_state,
                    current.recovery_status or "RETAINED",
                    current.retention_reason or "upstream_unconfirmed",
                    current.expires_at,
                )
            current.state_revision += 1
            self._persist_state_unlocked()
            return current

    @contextmanager
    def recovery_coordinator_lock(self) -> Iterator[bool]:
        """Non-blocking cross-process lock used internally by the Startup Recovery Barrier."""
        if not self._local_recovery_lock.acquire(blocking=False):
            yield False
            return
        try:
            with ExitStack() as stack:
                if self._recovery_lock_file is not None:
                    try:
                        stack.enter_context(_os_file_lock(self._recovery_lock_file, blocking=False))
                    except _LockBusy:
                        yield False
                        return
                yield True
        finally:
            self._local_recovery_lock.release()

    def read_recovery_state(self) -> dict[str, Any] | None:
        """Read the authoritative cross-process startup recovery readiness state."""
        if self._recovery_state_file is None:
            return dict(self._in_memory_recovery_state) if self._in_memory_recovery_state else None
        try:
            raw_text = self._recovery_state_file.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        try:
            data = json.loads(raw_text)
        except ValueError:
            return {"state": RECOVERY_FAILED, "error": "corrupt_recovery_state"}
        if not isinstance(data, dict) or not isinstance(data.get("state"), str):
            return {"state": RECOVERY_FAILED, "error": "invalid_recovery_state"}
        return data

    def _write_recovery_state(self, payload: dict[str, Any]) -> None:
        record = {"schema_version": 1, "updated_at": time.time(), **payload}
        self._in_memory_recovery_state = dict(record)
        if self._recovery_state_file is not None:
            _write_json_atomic(self._recovery_state_file, record)

    def _is_live_peer_recovery(self, existing: dict[str, Any] | None, *, include_self: bool = False) -> bool:
        """True only when persisted recovery state belongs to a live peer process (or optionally self).

        Never adopts READY/FAILED state left behind by an exited process from a prior boot,
        preventing service restarts from silently skipping startup GPU lease reconciliation.
        """
        if not existing or not str(existing.get("generation_id") or "").strip():
            return False
        owner_pid = int(existing.get("owner_pid") or 0)
        if owner_pid <= 0:
            return False
        if owner_pid == os.getpid():
            return include_self
        return self._pid_alive(owner_pid)

    def mark_startup_recovery_pending(self, *, generation_id: str | None = None) -> dict[str, Any]:
        """Enable the GPU startup readiness gate before initial recovery completes."""
        self._require_startup_recovery = True
        gen = (generation_id or os.environ.get("FILMPRINT_RECOVERY_GENERATION_ID") or "").strip()
        existing = self.read_recovery_state()
        if existing is not None and gen and existing.get("generation_id") == gen:
            if existing.get("state") in {RECOVERY_IN_PROGRESS, RECOVERY_READY, RECOVERY_FAILED}:
                return existing
        if existing is not None and not gen and self._is_live_peer_recovery(existing, include_self=True):
            if existing.get("state") in {RECOVERY_PENDING, RECOVERY_IN_PROGRESS, RECOVERY_READY, RECOVERY_FAILED}:
                return existing
        state = {
            "generation_id": gen or f"rec-gen-{uuid.uuid4().hex[:12]}",
            "state": RECOVERY_PENDING,
            "owner_pid": os.getpid(),
            "supervisor_pid": os.getppid(),
            "started_at": None,
            "completed_at": None,
            "error": "",
            "recovered_count": 0,
        }
        with self.recovery_coordinator_lock() as acquired:
            if acquired:
                rechecked = self.read_recovery_state()
                if rechecked is not None and gen and rechecked.get("generation_id") == gen:
                    if rechecked.get("state") in {RECOVERY_IN_PROGRESS, RECOVERY_READY, RECOVERY_FAILED}:
                        return rechecked
                if rechecked is not None and not gen and self._is_live_peer_recovery(rechecked, include_self=True):
                    if rechecked.get("state") in {
                        RECOVERY_PENDING,
                        RECOVERY_IN_PROGRESS,
                        RECOVERY_READY,
                        RECOVERY_FAILED,
                    }:
                        return rechecked
                self._write_recovery_state(state)
                return state
        return self.read_recovery_state() or state

    def assert_recovery_ready(self, *, capability: str = "", engine: str = "") -> None:
        """Fail-closed admission gate blocking new GPU video work until startup recovery is READY."""
        cap = (capability or "").strip().casefold()
        eng = (engine or "").strip().casefold()
        if cap != "video" and eng != "local-video":
            return
        state = self.read_recovery_state()
        if state is None:
            if self._require_startup_recovery:
                raise GpuLeaseError(
                    "GPU_RECOVERY_NOT_READY: startup recovery has not completed yet"
                )
            return
        status = str(state.get("state") or "").upper()
        if status != RECOVERY_READY:
            detail = str(state.get("error") or status)
            raise GpuLeaseError(
                f"GPU_RECOVERY_NOT_READY: startup recovery state={status} ({detail})"
            )

    def _recovery_ready_for_generation(
        self,
        state: dict[str, Any] | None,
        generation_id: str,
        *,
        adopt_live_peer: bool = False,
    ) -> bool:
        if not state or state.get("state") != RECOVERY_READY:
            return False
        if generation_id:
            return state.get("generation_id") == generation_id
        if not adopt_live_peer:
            return False
        return self._is_live_peer_recovery(state, include_self=False)

    def _recovery_failed_for_generation(
        self,
        state: dict[str, Any] | None,
        generation_id: str,
        *,
        adopt_live_peer: bool = False,
    ) -> bool:
        if not state or state.get("state") != RECOVERY_FAILED:
            return False
        if generation_id:
            return state.get("generation_id") == generation_id
        if not adopt_live_peer:
            return False
        return self._is_live_peer_recovery(state, include_self=False)

    async def coordinate_startup_recovery(
        self,
        recover_fn: Callable[[], Awaitable[list[dict[str, Any]]]],
        *,
        generation_id: str | None = None,
        wait_timeout_sec: float = 15.0,
        poll_interval_sec: float = 0.03,
        adopt_live_peer: bool = True,
    ) -> dict[str, Any]:
        """Cross-process startup recovery barrier with leader election, crash takeover, and fail-closed gating."""
        self._require_startup_recovery = True
        gen = (generation_id or os.environ.get("FILMPRINT_RECOVERY_GENERATION_ID") or "").strip()
        deadline = time.monotonic() + max(0.05, float(wait_timeout_sec))
        sleep_step = max(0.005, min(0.1, float(poll_interval_sec)))

        while True:
            existing = self.read_recovery_state()
            if self._recovery_ready_for_generation(existing, gen, adopt_live_peer=adopt_live_peer):
                return {
                    "state": RECOVERY_READY,
                    "ready": True,
                    "role": "follower",
                    "generation_id": existing.get("generation_id", ""),
                    "outcomes": [],
                }
            if self._recovery_failed_for_generation(existing, gen, adopt_live_peer=adopt_live_peer):
                return {
                    "state": RECOVERY_FAILED,
                    "ready": False,
                    "role": "follower",
                    "generation_id": existing.get("generation_id", ""),
                    "error": str(existing.get("error") or "recovery_failed"),
                    "outcomes": [],
                }

            with self.recovery_coordinator_lock() as acquired:
                if acquired:
                    rechecked = self.read_recovery_state()
                    if self._recovery_ready_for_generation(rechecked, gen, adopt_live_peer=adopt_live_peer):
                        return {
                            "state": RECOVERY_READY,
                            "ready": True,
                            "role": "follower",
                            "generation_id": rechecked.get("generation_id", ""),
                            "outcomes": [],
                        }
                    if self._recovery_failed_for_generation(rechecked, gen, adopt_live_peer=adopt_live_peer):
                        return {
                            "state": RECOVERY_FAILED,
                            "ready": False,
                            "role": "follower",
                            "generation_id": rechecked.get("generation_id", ""),
                            "error": str(rechecked.get("error") or "recovery_failed"),
                            "outcomes": [],
                        }
                    if gen:
                        active_gen = gen
                    elif (
                        adopt_live_peer
                        and rechecked is not None
                        and rechecked.get("state") in {RECOVERY_PENDING, RECOVERY_IN_PROGRESS}
                        and str(rechecked.get("generation_id") or "").strip()
                        and self._is_live_peer_recovery(rechecked, include_self=True)
                    ):
                        active_gen = str(rechecked["generation_id"]).strip()
                    else:
                        active_gen = f"rec-gen-{uuid.uuid4().hex[:12]}"
                    started = time.time()
                    self._write_recovery_state(
                        {
                            "generation_id": active_gen,
                            "state": RECOVERY_IN_PROGRESS,
                            "owner_pid": os.getpid(),
                            "supervisor_pid": os.getppid(),
                            "started_at": started,
                            "completed_at": None,
                            "error": "",
                            "recovered_count": 0,
                        }
                    )
                    try:
                        # First reconcile any interrupted manual-release audit transactions.
                        async with self._async_transaction():
                            self._load_state_from_disk()
                            self._reconcile_audit_transactions_unlocked()
                        outcomes = await recover_fn()
                    except BaseException as exc:
                        self._write_recovery_state(
                            {
                                "generation_id": active_gen,
                                "state": RECOVERY_FAILED,
                                "owner_pid": os.getpid(),
                                "supervisor_pid": os.getppid(),
                                "started_at": started,
                                "completed_at": time.time(),
                                "error": f"{type(exc).__name__}: {exc}",
                                "recovered_count": 0,
                            }
                        )
                        if isinstance(exc, asyncio.CancelledError):
                            raise
                        logger.error(
                            "Startup GPU lease recovery failed generation=%s: %s",
                            active_gen,
                            exc,
                        )
                        return {
                            "state": RECOVERY_FAILED,
                            "ready": False,
                            "role": "leader",
                            "generation_id": active_gen,
                            "error": f"{type(exc).__name__}: {exc}",
                            "outcomes": [],
                        }
                    self._write_recovery_state(
                        {
                            "generation_id": active_gen,
                            "state": RECOVERY_READY,
                            "owner_pid": os.getpid(),
                            "supervisor_pid": os.getppid(),
                            "started_at": started,
                            "completed_at": time.time(),
                            "error": "",
                            "recovered_count": len(outcomes),
                        }
                    )
                    return {
                        "state": RECOVERY_READY,
                        "ready": True,
                        "role": "leader",
                        "generation_id": active_gen,
                        "outcomes": outcomes,
                    }

            # Another worker currently holds the recovery lock: wait instead of skipping.
            if time.monotonic() >= deadline:
                logger.error(
                    "Timed out waiting for peer worker startup GPU lease recovery (generation=%s)",
                    gen or "auto",
                )
                return {
                    "state": "TIMEOUT",
                    "ready": False,
                    "role": "follower",
                    "generation_id": gen,
                    "error": "Timed out waiting for startup GPU lease recovery barrier",
                    "outcomes": [],
                }
            await asyncio.sleep(sleep_step)

    def _append_audit_record_durable(self, record: dict[str, Any]) -> None:
        """Append one audit WAL/commit entry durably with flush + fsync; never drops I/O errors."""
        if self._audit_file is not None:
            self._audit_file.parent.mkdir(parents=True, exist_ok=True)
            line = json.dumps(record, ensure_ascii=False) + "\n"
            with open(self._audit_file, "a", encoding="utf-8") as stream:
                stream.write(line)
                stream.flush()
                os.fsync(stream.fileno())
        self._audit_records.append(record)
        if len(self._audit_records) > self._max_history:
            self._audit_records = self._audit_records[-self._max_history :]

    def _append_audit_record(self, record: dict[str, Any]) -> None:
        self._append_audit_record_durable(record)

    def _load_all_audit_records_unlocked(self) -> list[dict[str, Any]]:
        """Load all audit WAL records; fail-closed on any corrupt, non-dict, or schema-invalid line."""
        if self._audit_file is not None and self._audit_file.exists():
            lines = self._audit_file.read_text(encoding="utf-8").splitlines()
            parsed: list[dict[str, Any]] = []
            for lineno, line in enumerate(lines, start=1):
                if not line.strip():
                    continue
                try:
                    item = json.loads(line)
                except ValueError as exc:
                    raise GpuLeaseError(
                        f"Corrupt GPU audit WAL at {self._audit_file} line {lineno}: "
                        f"invalid JSON ({type(exc).__name__})"
                    ) from exc
                if not isinstance(item, dict):
                    raise GpuLeaseError(
                        f"Corrupt GPU audit WAL at {self._audit_file} line {lineno}: "
                        f"expected JSON object, got {type(item).__name__}"
                    )
                tx_id = item.get("tx_id")
                phase = item.get("phase")
                if not isinstance(tx_id, str) or not tx_id.strip():
                    raise GpuLeaseError(
                        f"Corrupt GPU audit WAL at {self._audit_file} line {lineno}: "
                        "missing non-empty tx_id"
                    )
                if not isinstance(phase, str) or phase.strip().upper() not in VALID_AUDIT_PHASES:
                    raise GpuLeaseError(
                        f"Corrupt GPU audit WAL at {self._audit_file} line {lineno}: "
                        f"invalid phase {phase!r}"
                    )
                parsed.append(item)
            return parsed
        return list(self._audit_records)

    def _reconcile_audit_transactions_unlocked(self) -> list[dict[str, Any]]:
        """Recover any interrupted two-phase manual-release audit transactions fail-closed."""
        recovered: list[dict[str, Any]] = []
        records = self._load_all_audit_records_unlocked()
        prepared: dict[str, dict[str, Any]] = {}
        finalized: set[str] = set()
        for rec in records:
            tx_id = str(rec["tx_id"]).strip()
            phase = str(rec["phase"]).strip().upper()
            if phase == "PREPARED":
                prepared[tx_id] = rec
            elif phase in {"COMMITTED", "ABORTED"}:
                finalized.add(tx_id)

        # 1) Crash after Phase 2 (lease removed, pending_audit_commits recorded) before Phase 3 COMMIT:
        #    Finish writing COMMITTED durably BEFORE unblocking the device.
        completed_pending: list[str] = []
        for tx_id, tx_rec in list(self._pending_audit_commits.items()):
            if tx_id not in finalized:
                commit_entry = {
                    **tx_rec,
                    "tx_id": tx_id,
                    "phase": "COMMITTED",
                    "outcome": "released",
                    "recovered": True,
                    "recovered_at": time.time(),
                }
                self._append_audit_record_durable(commit_entry)
                recovered.append(commit_entry)
                finalized.add(tx_id)
            completed_pending.append(tx_id)
        if completed_pending:
            for tx_id in completed_pending:
                self._pending_audit_commits.pop(tx_id, None)
            self._persist_state_unlocked()

        # 2) Crash after Phase 1 PREPARED before Phase 2 state update:
        #    Lease state was never released; record ABORTED so the WAL has no dangling prepare.
        for tx_id, prep_rec in prepared.items():
            if tx_id in finalized or tx_id in self._pending_audit_commits:
                continue
            abort_entry = {
                "tx_id": tx_id,
                "phase": "ABORTED",
                "operator_id": prep_rec.get("operator_id", ""),
                "operated_at": time.time(),
                "lease_id": prep_rec.get("lease_id", ""),
                "task_id": prep_rec.get("task_id", ""),
                "operation_id": prep_rec.get("operation_id", ""),
                "device_id": prep_rec.get("device_id", ""),
                "reason": prep_rec.get("reason", ""),
                "termination_evidence": prep_rec.get("termination_evidence", {}),
                "outcome": "aborted",
                "recovered": True,
                "error": "recovered_incomplete_prepare_transaction",
            }
            self._append_audit_record_durable(abort_entry)
            recovered.append(abort_entry)
        return recovered

    def reconcile_audit_transactions(self) -> list[dict[str, Any]]:
        """Public atomic entrypoint to recover interrupted manual-release audit transactions."""
        with self._state_transaction():
            self._load_state_from_disk()
            return self._reconcile_audit_transactions_unlocked()

    def audit_records(self, *, limit: int = 50) -> list[dict[str, Any]]:
        """Return recent manual-recovery audit records (disk-backed and transaction-locked when configured)."""
        with self._state_transaction():
            all_recs = self._load_all_audit_records_unlocked()
        return all_recs[-max(1, int(limit)) :]

    @staticmethod
    def _validate_verified_evidence(
        evidence: Any,
        *,
        lease: GpuLease,
        now: float,
    ) -> VerifiedTerminationEvidence:
        if not isinstance(evidence, VerifiedTerminationEvidence):
            raise GpuLeaseError(
                "MANUAL_RECOVERY_REQUIRED: operator free-text is rejected; system-verified engine termination evidence is required"
            )
        if evidence._issuer_token is not _VERIFIER_TOKEN:
            raise GpuLeaseError(
                "MANUAL_RECOVERY_REQUIRED: termination evidence was not issued by a trusted system verifier"
            )
        if evidence.upstream_status not in TERMINAL_VERIFIED_STATUSES:
            raise GpuLeaseError(
                f"MANUAL_RECOVERY_REQUIRED: upstream status is not terminal ({evidence.upstream_status})"
            )
        if now > evidence.expires_at or evidence.verified_at > now + 1.0:
            raise GpuLeaseError(
                "MANUAL_RECOVERY_REQUIRED: system termination evidence has expired"
            )
        if (
            evidence.lease_id != lease.lease_id
            or evidence.device_id != lease.device_id
            or evidence.operation_id != lease.operation_id
            or evidence.provider_task_id != lease.task_id
        ):
            raise GpuLeaseError(
                "MANUAL_RECOVERY_REQUIRED: termination evidence does not match active lease identity"
            )
        if lease.upstream_endpoint and evidence.endpoint != lease.upstream_endpoint.rstrip("/"):
            raise GpuLeaseError(
                "MANUAL_RECOVERY_REQUIRED: termination evidence endpoint does not match lease endpoint"
            )
        if (
            evidence.lease_revision is not None
            and lease.state_revision != evidence.lease_revision
        ):
            raise GpuLeaseError(
                "MANUAL_RECOVERY_REQUIRED: lease was renewed as active after termination verification (revision mismatch)"
            )
        if (
            lease.last_upstream_confirmed_at is not None
            and lease.last_upstream_confirmed_at > evidence.verified_at
        ):
            raise GpuLeaseError(
                "MANUAL_RECOVERY_REQUIRED: lease was renewed as active after termination verification"
            )
        return evidence

    async def manual_release_lease(
        self,
        *,
        lease_id: str,
        operator_id: str,
        reason: str,
        termination_evidence: VerifiedTerminationEvidence | Any,
        device_id: str | None = None,
        operation_id: str | None = None,
        expected_task_id: str | None = None,
        rejection_reason: str | None = None,
    ) -> dict[str, Any]:
        """Crash-safe two-phase WAL release requiring system-verified engine termination evidence."""
        op_actor = str(operator_id or "").strip()
        if not op_actor:
            raise GpuLeaseError("operator_id is required for manual GPU lease release")
        clean_reason = str(reason or "").strip()
        if not clean_reason:
            raise GpuLeaseError("reason is required for manual GPU lease release")
        target_lease_id = str(lease_id or "").strip()
        if not target_lease_id:
            raise GpuLeaseError("lease_id is required for manual GPU lease release")

        async with self._async_transaction():
            self._load_state_from_disk()
            # Reconcile any prior crashed audit transactions first.
            self._reconcile_audit_transactions_unlocked()

            now = time.time()
            current = next(
                (a for a in self._active_leases.values() if a.lease_id == target_lease_id),
                None,
            )
            if current is None:
                # Prevent duplicate release/audit for an already released lease.
                prior = self._load_all_audit_records_unlocked()
                if any(
                    rec.get("lease_id") == target_lease_id and rec.get("phase") == "COMMITTED"
                    for rec in prior
                ):
                    raise GpuLeaseError(f"GPU lease already released: {target_lease_id}")
                raise GpuLeaseError(f"Active GPU lease not found: {target_lease_id}")
            if current.expires_at == 0:
                raise GpuLeaseError("GPU handoff in progress")
            if device_id is not None and current.device_id != str(device_id).strip():
                raise GpuLeaseError("GPU lease device_id mismatch")
            if operation_id is not None and current.operation_id != str(operation_id).strip():
                raise GpuLeaseError("GPU lease operation_id mismatch")
            if expected_task_id is not None and current.task_id != str(expected_task_id).strip():
                raise GpuLeaseError("GPU lease task_id mismatch")

            try:
                verified = self._validate_verified_evidence(
                    termination_evidence, lease=current, now=now
                )
            except GpuLeaseError as exc:
                current.recovery_status = MANUAL_RECOVERY_REQUIRED
                current.last_reconciliation_at = now
                self._persist_state_unlocked()
                try:
                    self._append_audit_record_durable(
                        {
                            "tx_id": f"audit-rej-{uuid.uuid4().hex[:12]}",
                            "phase": "REJECTED",
                            "operator_id": op_actor,
                            "operated_at": now,
                            "lease_id": current.lease_id,
                            "task_id": current.task_id,
                            "operation_id": current.operation_id,
                            "device_id": current.device_id,
                            "reason": clean_reason,
                            "termination_evidence": (
                                termination_evidence.to_audit_dict()
                                if isinstance(termination_evidence, VerifiedTerminationEvidence)
                                else {}
                            ),
                            "outcome": "rejected",
                            "error": str(rejection_reason).strip() if rejection_reason else str(exc),
                        }
                    )
                except Exception:  # noqa: BLE001
                    logger.exception("Failed persisting rejected audit record for lease=%s", current.lease_id)
                raise

            tx_id = f"audit-tx-{uuid.uuid4().hex[:12]}"
            evidence_dict = verified.to_audit_dict()
            base_record = {
                "tx_id": tx_id,
                "operator_id": op_actor,
                "operated_at": now,
                "lease_id": current.lease_id,
                "task_id": current.task_id,
                "operation_id": current.operation_id,
                "device_id": current.device_id,
                "reason": clean_reason,
                "termination_evidence": evidence_dict,
            }

            # Phase 1: Durable WAL PREPARE (flush + fsync) BEFORE mutating lease state.
            # If PREPARE write or fsync fails, lease state is completely untouched.
            self._append_audit_record_durable(
                {**base_record, "phase": "PREPARED", "outcome": "prepared"}
            )

            # Phase 2: Atomic lease state update with pending_audit_commits guard.
            # If state write fails, _persist_state_unlocked restores disk state and we abort WAL.
            current.status = "reconciled"
            current.released_at = now
            current.release_reason = f"manual_recovery:{clean_reason}"
            current.recovery_status = "MANUALLY_RELEASED"
            current.last_reconciliation_at = now
            self._active_leases.pop(current.device_id, None)
            self._leases_by_operation.pop(current.operation_id, None)
            self._leases_by_task.pop(current.task_id, None)
            self._pending_audit_commits[tx_id] = dict(base_record)
            try:
                self._persist_state_unlocked()
            except Exception as exc:
                self._pending_audit_commits.pop(tx_id, None)
                try:
                    self._append_audit_record_durable(
                        {
                            **base_record,
                            "phase": "ABORTED",
                            "outcome": "aborted",
                            "error": f"lease_state_persist_failed:{type(exc).__name__}",
                        }
                    )
                except Exception:  # noqa: BLE001
                    logger.exception("Failed persisting ABORTED WAL entry tx_id=%s", tx_id)
                raise

            # Phase 3: Durable COMMIT audit entry (flush + fsync).
            # If COMMIT fails, exception propagates (never reports success) and device remains
            # fail-closed blocked by pending_audit_commits until recovery completes COMMIT.
            commit_record = {**base_record, "phase": "COMMITTED", "outcome": "released"}
            self._append_audit_record_durable(commit_record)

            # Phase 4: Clear pending commit guard once COMMIT is durably synced.
            self._pending_audit_commits.pop(tx_id, None)
            self._persist_state_unlocked()
            self._record_history(current)
            logger.warning(
                "Manually released GPU lease=%s tx_id=%s device=%s task=%s operator=%s source=%s",
                current.lease_id,
                tx_id,
                current.device_id,
                current.task_id,
                op_actor,
                verified.source,
            )
            return commit_record

    def _record_history(self, lease: GpuLease) -> None:
        self._history.append(lease)
        if len(self._history) > self._max_history:
            self._history = self._history[-self._max_history :]

    def _reconcile_unlocked(self, *, now: float | None = None) -> list[GpuLease]:
        current = time.time() if now is None else float(now)
        reconciled: list[GpuLease] = []
        for device_id, lease in list(self._active_leases.items()):
            # Provider jobs outlive their submitting PID and require trusted upstream
            # terminal evidence before releasing GPU ownership.
            if lease.is_upstream_tracked:
                expired = lease.expires_at > 0 and current >= lease.expires_at
                dead_owner = lease.pid > 0 and not self._pid_alive(lease.pid)
                if expired or dead_owner:
                    logger.warning(
                        "Retaining upstream-tracked GPU lease=%s device=%s task=%s state=%s reason=%s dead_owner=%s expired=%s tracking_lost=%s",
                        lease.lease_id,
                        device_id,
                        lease.task_id,
                        lease.upstream_state or "unknown",
                        lease.retention_reason or "awaiting_upstream_terminal_confirmation",
                        dead_owner,
                        expired,
                        lease.is_tracking_lost(current),
                    )
                continue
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

    def invalidate_residency_after_restart(self) -> dict[str, dict[str, Any]]:
        """Downgrade any persisted residency to UNKNOWN on restart so stale disk LOADED is never trusted blindly."""
        with self._state_transaction():
            self._load_state_from_disk()
            changed = False
            now = time.time()
            for state in self._residency.values():
                if state.verified or state.status == "LOADED":
                    state.verified = False
                    state.status = "UNKNOWN"
                    state.updated_at = now
                    changed = True
            if changed:
                self._persist_state_unlocked()
            return {
                dev: {
                    "engine": st.engine,
                    "model_id": st.model_id,
                    "verified": st.verified,
                    "status": st.status,
                }
                for dev, st in self._residency.items()
            }

    async def reconcile_residency_with_controller(
        self,
        probe_fn: Callable[[str], Awaitable[dict[str, Any]]] | None = None,
        *,
        device_id: str = "gpu:0",
    ) -> dict[str, Any]:
        """Mark stale disk residency UNKNOWN on restart, then verify authoritative state from Engine Controller.

        Never releases active GPU leases and never assumes LOADED when controller cannot verify.
        """
        self.invalidate_residency_after_restart()
        if probe_fn is None:
            return {"device_id": device_id, "verified": False, "status": "UNKNOWN", "engine": "", "model_id": ""}
        try:
            obs = await probe_fn(device_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Controller residency verification failed for %s: %s", device_id, exc)
            return {
                "device_id": device_id,
                "verified": False,
                "status": "UNKNOWN",
                "error": f"{type(exc).__name__}: {exc}",
            }
        async with self._async_transaction():
            self._load_state_from_disk()
            state = self._residency.get(device_id)
            if state is None:
                state = ResidencyState(device_id=device_id)
                self._residency[device_id] = state
            now = time.time()
            obs_status = str((obs or {}).get("status") or "").strip().upper()
            obs_verified = bool((obs or {}).get("verified") is True)
            if obs_verified and obs_status == "LOADED":
                eng = str(obs.get("engine") or "").strip().casefold()
                mid = str(obs.get("model_id") or "").strip()
                if eng and mid:
                    state.engine = eng
                    state.model_id = mid
                    state.verified = True
                    state.status = "LOADED"
                    state.updated_at = now
                else:
                    state.verified = False
                    state.status = "UNKNOWN"
                    state.updated_at = now
            elif obs_verified and obs_status in {"UNLOADED", "RELEASED", "IDLE"}:
                state.engine = ""
                state.model_id = ""
                state.verified = True
                state.status = "UNLOADED"
                state.updated_at = now
            else:
                state.verified = False
                state.status = "UNKNOWN"
                state.updated_at = now
            self._persist_state_unlocked()
            return {
                "device_id": device_id,
                "engine": state.engine,
                "model_id": state.model_id,
                "verified": state.verified,
                "status": state.status,
            }

    async def _handoff_residency(
        self,
        device_id: str,
        lease_id: str,
        operation_id: str,
        ttl: float,
        engine: str,
        model_id: str,
        previous_residency: tuple[str, str, bool, str],
    ) -> GpuLease:
        engine_key = engine.strip().casefold()
        prev_engine, prev_model, prev_verified, prev_status = previous_residency
        prev_is_verified_loaded = bool(prev_engine and prev_verified and prev_status == "LOADED")
        switched = bool(prev_engine and (prev_engine != engine_key or prev_model != model_id))
        # If prior residency is unverified/UNKNOWN (e.g., after restart), NEVER skip load_hook!
        needs_load = (not prev_is_verified_loaded) or (prev_engine != engine_key or prev_model != model_id)
        release_executed = False
        load_executed = False
        ctx_token = _CURRENT_HOOK_CONTEXT.set(
            {"device_id": device_id, "lease_id": lease_id, "operation_id": operation_id}
        )
        try:
            if switched:
                prev_release = self._release_hooks.get(prev_engine)
                # KNIFE-10 P0-1 fail-closed：舊引擎可能實際常駐（已驗證 LOADED，或本 manager
                # 登記過其 load hook 故可能經 hook 載入）且缺少 release hook 時，絕不可先啟動
                # 第二個大型 Runtime 再事後標記未配置，必須在任何新 load 前拒絕。
                # 從未載入過的未驗證 residency（無 load hook 且非已驗證常駐）沒有程序需要釋放，
                # 沿用既有未驗證語意直接載入新引擎，不在此強制 release hook。
                prev_may_be_resident = prev_is_verified_loaded or prev_engine in self._load_hooks
                if prev_release is None:
                    if prev_may_be_resident:
                        raise EngineHookNotConfiguredError(
                            f"{ENGINE_HOOK_NOT_CONFIGURED}: no release hook registered for previous "
                            f"engine={prev_engine!r}; refusing to load {engine_key!r} while the previous "
                            "engine may still hold the GPU"
                        )
                else:
                    await prev_release(prev_engine, prev_model)
                    release_executed = True
            if needs_load:
                load_hook = self._load_hooks.get(engine_key)
                if load_hook is not None:
                    await load_hook(engine_key, model_id)
                    load_executed = True
        finally:
            _CURRENT_HOOK_CONTEXT.reset(ctx_token)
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
                if release_executed and load_executed:
                    state.handoff_count += 1
            if needs_load:
                if load_executed and (not switched or release_executed):
                    state.engine = engine_key
                    state.model_id = model_id
                    state.verified = True
                    state.status = "LOADED"
                    state.updated_at = time.time()
                else:
                    # Never fabricate verified residency or completed handoff when real hooks did not execute.
                    state.engine = engine_key
                    state.model_id = model_id
                    state.verified = False
                    state.status = ENGINE_HOOK_NOT_CONFIGURED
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
    ) -> tuple[GpuLease | None, tuple[str, str, bool, str]]:
        """Attempt one atomic ownership check + reconcile + claim + persist transaction."""
        async with self._async_transaction(deadline):
            self._load_state_from_disk()
            self.assert_recovery_ready(capability=capability, engine=engine)
            self._reconcile_audit_transactions_unlocked()
            self._reconcile_unlocked()
            if any(
                rec.get("device_id") == device_id
                for rec in self._pending_audit_commits.values()
            ):
                return None, ("", "", False, "UNVERIFIED")
            if operation_id in self._leases_by_operation:
                raise DuplicateGpuLeaseError(
                    f"GPU lease already active for operation_id={operation_id}"
                )
            if device_id in self._active_leases:
                return None, ("", "", False, "UNVERIFIED")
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
            prev_residency = (
                (prev_state.engine, prev_state.model_id, prev_state.verified, prev_state.status)
                if prev_state
                else ("", "", False, "UNVERIFIED")
            )
            self._active_leases[device_id] = lease
            self._leases_by_operation[operation_id] = lease.lease_id
            self._leases_by_task[lease.task_id] = lease.lease_id
            self._persist_state_unlocked()
            return lease, prev_residency

    def _query_vram(self) -> dict[str, Any]:
        if self._vram_query is not None:
            return self._vram_query() or {}
        from app.services.engine_controller import query_nvidia_smi

        return query_nvidia_smi()

    @staticmethod
    def _resolve_required_vram_gb(required_vram_gb: Any, manifest: Any) -> float | None:
        """KNIFE-10 P1-1：解析 admission 門檻（顯式參數優先，其次 manifest.hardware）。

        未提供門檻（None）或 manifest 未宣告（缺欄位/0）時回 None＝不啟用閘門，
        保證既有未傳 VRAM 參數的呼叫方行為不變；顯式傳入非法數值則 fail-fast。
        """
        if required_vram_gb is not None:
            if (
                isinstance(required_vram_gb, bool)
                or not isinstance(required_vram_gb, (int, float))
                or not math.isfinite(float(required_vram_gb))
                or float(required_vram_gb) <= 0
            ):
                raise ValueError("required_vram_gb must be a positive finite number")
            return float(required_vram_gb)
        if manifest is None:
            return None
        if isinstance(manifest, dict):
            hardware = manifest.get("hardware")
            value = hardware.get("min_vram_gb") if isinstance(hardware, dict) else None
            if value is None:
                value = manifest.get("min_vram_gb")
        else:
            hardware = getattr(manifest, "hardware", None)
            value = getattr(hardware, "min_vram_gb", None) if hardware is not None else None
            if value is None:
                value = getattr(manifest, "min_vram_gb", None)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        return float(value) if float(value) > 0 else None

    def _enforce_vram_admission(
        self, *, required_vram_gb: float | None = None, manifest: Any = None
    ) -> None:
        """KNIFE-10 P1-1 全域 Manifest VRAM admission gate（acquire 唯一入口、claim 前執行）。

        有門檻時以實測可用 VRAM 比對：量測失效 → VRAM_UNKNOWN，不足 → VRAM_INSUFFICIENT，
        一律 fail-closed 拒絕（不建立 lease、不執行任何 load hook）；無門檻則直接放行（相容）。
        """
        required = self._resolve_required_vram_gb(required_vram_gb, manifest)
        if required is None:
            return
        sample = self._query_vram()
        used = sample.get("memory_used_mib")
        total = sample.get("memory_total_mib")
        if not sample.get("available") or type(used) is not int or type(total) is not int:
            raise VramUnknownError(
                f"VRAM_UNKNOWN: cannot verify available VRAM for required {required:g} GiB "
                "(nvidia-smi unavailable or invalid); refusing to start"
            )
        available_gb = (total - used) / 1024.0
        if available_gb < required:
            raise VramInsufficientError(
                f"VRAM_INSUFFICIENT: required {required:g} GiB, available {available_gb:.2f} GiB "
                f"(used {used} MiB / total {total} MiB); refusing to start"
            )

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
        required_vram_gb: float | None = None,
        manifest: Any = None,
    ) -> GpuLease:
        """Acquire an exclusive, cross-process atomic GPU lease for one heavy generation task.

        KNIFE-10 P1-1：傳入 ``required_vram_gb`` 或帶 ``hardware.min_vram_gb`` 的 manifest 時，
        先經 VRAM admission gate（未知/不足 fail-closed）；未傳門檻的既有呼叫行為不變。
        """
        op_key = (operation_id or "").strip()
        if not op_key:
            raise ValueError("operation_id must be non-empty")
        self._enforce_vram_admission(required_vram_gb=required_vram_gb, manifest=manifest)
        ttl = self._default_ttl_sec if ttl_sec is None else max(5.0, float(ttl_sec))
        if not math.isfinite(ttl) or not device_id.strip():
            raise ValueError("GPU lease requires a finite TTL and a device ID")

        deadline = time.monotonic() + max(0.01, float(wait_timeout_sec))
        lease: GpuLease | None = None
        prev_residency: tuple[str, str, bool, str] = ("", "", False, "UNVERIFIED")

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
            owned = await self._handoff_residency(
                device_id, lease.lease_id, op_key, ttl, engine, model_id, prev_residency
            )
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

        hook_operation_id = ""
        async with self._async_transaction():
            self._load_state_from_disk()
            for dev, active in self._active_leases.items():
                if active.lease_id == lease_id:
                    if active.expires_at == 0 and not handoff:
                        raise GpuLeaseError("GPU handoff in progress")
                    target_device = dev
                    hook_engine = active.engine
                    hook_model = active.model_id
                    hook_operation_id = active.operation_id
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
                if hook is None:
                    raise EngineHookNotConfiguredError(
                        f"{ENGINE_HOOK_NOT_CONFIGURED}: no release/unload hook registered for engine={hook_engine!r}"
                    )
                ctx_token = _CURRENT_HOOK_CONTEXT.set(
                    {"device_id": target_device, "lease_id": lease_id, "operation_id": hook_operation_id}
                )
                try:
                    await hook(hook_engine, hook_model)
                finally:
                    _CURRENT_HOOK_CONTEXT.reset(ctx_token)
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
                        state.verified = True
                        state.status = "UNLOADED"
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
                        # The controller may have unloaded before its acknowledgement was lost.
                        state = self._residency.get(target_device)
                        if state is not None and state.engine == current.engine:
                            state.verified = False
                            state.status = "UNKNOWN"
                            state.updated_at = time.time()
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
        required_vram_gb: float | None = None,
        manifest: Any = None,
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
            required_vram_gb=required_vram_gb,
            manifest=manifest,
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

    def active_leases(self) -> list[GpuLease]:
        """Return all currently persisted active leases across devices."""
        with self._state_transaction():
            self._load_state_from_disk()
            return list(self._active_leases.values())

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
            now = time.time()
            active_diag = {
                dev: lease.diagnostic_dict(now) for dev, lease in self._active_leases.items()
            }
            manual_required = [
                diag for diag in active_diag.values() if diag.get("manual_recovery_required")
            ]
            return {
                "active_leases": active_diag,
                "manual_recovery_leases": manual_required,
                "residency": {
                    dev: {
                        "engine": state.engine,
                        "model_id": state.model_id,
                        "handoff_count": state.handoff_count,
                        "updated_at": state.updated_at,
                        "verified": state.verified,
                        "status": state.status,
                    }
                    for dev, state in self._residency.items()
                },
                "registered_hooks": {
                    eng: {
                        "on_load": eng in self._load_hooks,
                        "on_release": eng in self._release_hooks,
                    }
                    for eng in sorted(set(self._load_hooks) | set(self._release_hooks))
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



async def finish_inference(manager, lease_id: str, *, unload: bool, reason: str = "completed"):
    """Only after confirmed success. A cleanup error must not replay paid inference."""
    if unload:
        try:
            return await manager.release_lease(lease_id, status="released", reason=reason, unload_engine=True)
        except Exception:
            logging.getLogger(__name__).exception("GPU unload failed, residency requires reconciliation")
    return await manager.release_lease(lease_id, status="released", reason=reason)
