"""KNIFE 01-D Command Dispatcher：統一 command envelope，本刀只接 ``shot.read`` / ``shot.update``。

對接點（用 Protocol 隔離，交件時由整合者接上真實實作）：
- :class:`ShotRevisionStore`  ← K01-C ``revisions.py``（``apply_change`` 負責 expected_revision 比對、
  locked_fields 拒寫與 history）。
- :class:`ShotValidator`      ← K01-A ``contract.ShotContract`` 驗證。

idempotency：同一個 ``command_id`` 成功執行後只會執行一次，之後重送回傳首次結果（``replayed=True``）；
同 ``command_id`` 但內容不同 → 409 ``IDEMPOTENCY_KEY_REUSED``。失敗結果不記錄（可用同 id 重試）。
注意：預設 idempotency store 為單程序記憶體；多程序部署需注入共享 store（本刀未驗）。
"""
from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import re
import time
from typing import Any, Awaitable, Callable, Literal, Optional, Protocol

from pydantic import BaseModel, ConfigDict, Field

SUPPORTED_OPERATIONS = ("shot.read", "shot.update")

ExecutionStatus = Literal["pending", "succeeded", "failed", "conflict", "rejected"]


# ---------------------------------------------------------------- errors
class DispatchError(Exception):
    http_status = 400
    code = "DISPATCH_ERROR"

    def __init__(self, message: str, *, details: Any = None, code: Optional[str] = None):
        super().__init__(message)
        self.message = message
        self.details = details
        if code:
            self.code = code

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "details": self.details}


class ConflictError(DispatchError):  # 409：revision 衝突、欄位鎖定、idempotency key 重用
    http_status = 409
    code = "REVISION_CONFLICT"


class ValidationFailed(DispatchError):  # 422
    http_status = 422
    code = "VALIDATION_FAILED"


class NotFoundError(DispatchError):  # 404
    http_status = 404
    code = "NOT_FOUND"


class BackendUnavailable(DispatchError):  # 503：上游 A/C 尚未接上
    http_status = 503
    code = "BACKEND_UNAVAILABLE"


# ---------------------------------------------------------------- protocols
class ShotRevisionStore(Protocol):
    """K01-C 對接點。同步或 async 皆可。"""

    def get(self, shot_id: str) -> Optional[dict[str, Any]]:
        """回傳目前 Shot（含 ``revision``、可含 ``project_id``）；不存在回 None。"""

    def apply_change(
        self,
        object_id: str,
        expected_revision: int,
        changes: dict[str, Any],
        *,
        actor: Optional[str] = None,
    ) -> dict[str, Any]:
        """套用變更並回傳新狀態。revision 不符或碰到 locked_fields 時拋出衝突例外。"""

    def history(self, object_id: str) -> list[dict[str, Any]]: ...


class ShotValidator(Protocol):
    """K01-A 對接點：驗證完整 Shot dict，失敗拋 :class:`ValidationFailed`。"""

    def validate(self, data: dict[str, Any]) -> dict[str, Any]: ...


class IdempotencyStore(Protocol):
    def get(self, command_id: str) -> Optional[dict[str, Any]]: ...
    def put(self, command_id: str, record: dict[str, Any]) -> None: ...


class InMemoryIdempotencyStore:
    """預設記憶體實作。``ttl_seconds=None``（預設）＝永不過期，行為與舊版相同；可選 TTL 供測試與短期部署。"""

    def __init__(self, *, ttl_seconds: Optional[float] = None, clock: Callable[[], float] = time.time) -> None:
        if ttl_seconds is not None and ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be positive or None")
        self._d: dict[str, dict[str, Any]] = {}
        self._exp: dict[str, float] = {}
        self._ttl = ttl_seconds
        self._clock = clock

    def get(self, command_id: str) -> Optional[dict[str, Any]]:
        exp = self._exp.get(command_id)
        if exp is not None and exp <= self._clock():
            self._d.pop(command_id, None)
            self._exp.pop(command_id, None)
            return None
        return self._d.get(command_id)

    def put(self, command_id: str, record: dict[str, Any]) -> None:
        self._d[command_id] = record
        if self._ttl is not None:
            self._exp[command_id] = self._clock() + self._ttl

    def purge_expired(self) -> int:
        now = self._clock()
        gone = [k for k, e in self._exp.items() if e <= now]
        for k in gone:
            self._d.pop(k, None)
            self._exp.pop(k, None)
        return len(gone)


# ---------------------------------------------------------------- envelope
class CommandEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    command_id: str = Field(min_length=1, max_length=128)
    task_id: Optional[str] = None
    target_object_id: str = Field(min_length=1)
    expected_revision: Optional[int] = Field(default=None, ge=0)
    operation: str = Field(min_length=1)
    parameters: dict[str, Any] = Field(default_factory=dict)
    authorization: Optional[dict[str, Any]] = None  # 僅記錄；實際身分由 API 認證決定
    execution_status: ExecutionStatus = "pending"


# ---------------------------------------------------------------- helpers
async def _call(fn: Callable[..., Any], *a: Any, **kw: Any) -> Any:
    out = fn(*a, **kw)
    return await out if inspect.isawaitable(out) else out


_CONFLICT_CODES = {"REVISION_CONFLICT", "STALE_REVISION", "FIELD_LOCKED", "LOCKED", "LOCKED_FIELD"}


def classify_store_error(exc: Exception) -> DispatchError:
    """把 C 的例外轉成 409/422（以 ``code`` 屬性或類別名稱判斷，避免硬依賴 C 的類別）。"""
    if isinstance(exc, DispatchError):
        return exc
    code = str(getattr(exc, "code", "") or "").upper()
    name = type(exc).__name__
    if code in _CONFLICT_CODES or re.search(r"Conflict|Locked|Stale", name):
        return ConflictError(str(exc) or name, code=code if code in _CONFLICT_CODES else "REVISION_CONFLICT",
                             details=getattr(exc, "details", None))
    if re.search(r"Validation|Invalid", name) or code.startswith("VALIDATION"):
        return ValidationFailed(str(exc) or name, details=getattr(exc, "details", None))
    raise exc


def _fingerprint(cmd: CommandEnvelope) -> str:
    body = {
        "task_id": cmd.task_id, "target": cmd.target_object_id, "rev": cmd.expected_revision,
        "op": cmd.operation, "params": cmd.parameters,
    }
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()


Emitter = Callable[[int, str, dict[str, Any]], Awaitable[Any]]


class CommandDispatcher:
    def __init__(
        self,
        store: ShotRevisionStore,
        validator: Optional[ShotValidator] = None,
        idempotency: Optional[IdempotencyStore] = None,
        emitter: Optional[Emitter] = None,
    ) -> None:
        self._store = store
        self._validator = validator
        self._idem = idempotency or InMemoryIdempotencyStore()
        self._emitter = emitter
        self._lock = asyncio.Lock()

    async def dispatch(self, command: CommandEnvelope | dict[str, Any], *, actor: Optional[str] = None) -> dict[str, Any]:
        cmd = command if isinstance(command, CommandEnvelope) else CommandEnvelope.model_validate(command)
        if cmd.operation not in SUPPORTED_OPERATIONS:
            raise ValidationFailed(
                f"unsupported operation {cmd.operation!r}",
                code="UNSUPPORTED_OPERATION", details={"supported": list(SUPPORTED_OPERATIONS)},
            )
        fp = _fingerprint(cmd)
        async with self._lock:  # 同 command_id 並發只會執行一次
            # K01-P1-3：idempotency 鍵以目標 Shot 的 project_id 為範圍（不同專案互相隔離、不洩漏他專案的鍵）；
            # 找不到 Shot 時用 "_"，該指令必然以 NotFound 失敗且失敗不記錄。
            target = await _call(self._store.get, cmd.target_object_id)
            pid = target.get("project_id") if isinstance(target, dict) else None
            key = f"{'_' if pid is None else str(pid).replace(':', '_')}:{cmd.command_id}"
            prior = self._idem.get(key)
            if prior is not None:
                if prior["fingerprint"] != fp:
                    raise ConflictError("command_id already used with different content",
                                        code="IDEMPOTENCY_KEY_REUSED")
                return {**prior["response"], "replayed": True}
            result = await self._execute(cmd, actor)
            response = {
                "command_id": cmd.command_id, "task_id": cmd.task_id,
                "target_object_id": cmd.target_object_id, "operation": cmd.operation,
                "expected_revision": cmd.expected_revision,
                "execution_status": "succeeded", "replayed": False, "result": result,
            }
            self._idem.put(key, {"fingerprint": fp, "response": response})
        await self._emit(cmd, result)
        return response

    async def _execute(self, cmd: CommandEnvelope, actor: Optional[str]) -> dict[str, Any]:
        if cmd.operation == "shot.read":
            shot = await _call(self._store.get, cmd.target_object_id)
            if shot is None:
                raise NotFoundError(f"shot not found: {cmd.target_object_id}")
            if cmd.expected_revision is not None and shot.get("revision") != cmd.expected_revision:
                raise ConflictError(
                    "stale expected_revision",
                    details={"expected": cmd.expected_revision, "actual": shot.get("revision")},
                )
            return {"shot": shot}

        # shot.update
        changes = cmd.parameters.get("changes")
        if not isinstance(changes, dict) or not changes:
            raise ValidationFailed("parameters.changes must be a non-empty object",
                                   code="INVALID_PARAMETERS", details={"field": "changes"})
        if cmd.expected_revision is None:
            raise ValidationFailed("expected_revision is required for shot.update",
                                   code="EXPECTED_REVISION_REQUIRED")
        current = await _call(self._store.get, cmd.target_object_id)
        if current is None:
            raise NotFoundError(f"shot not found: {cmd.target_object_id}")
        # K01-P1-2-FIX-3（P3-3）：project_id 不可變——任何含 project_id 的變更一律拒絕
        # （防止已授權 owner 把 shot 改掛到他人專案；與 revisions.IMMUTABLE_KEYS 一致）。
        if "project_id" in changes:
            raise ValidationFailed(
                "project_id is immutable and cannot be changed",
                code="IMMUTABLE_FIELD", details={"field": "project_id"},
            )
        if self._validator is not None:  # 先驗證「套用後」的完整 Shot，再交給 C 做 revision/lock 檢查
            await _call(self._validator.validate, {**current, **changes})
        try:
            new_state = await _call(
                self._store.apply_change, cmd.target_object_id, cmd.expected_revision, changes, actor=actor
            )
        except Exception as exc:  # noqa: BLE001
            raise classify_store_error(exc) from exc
        return {"shot": new_state, "revision": new_state.get("revision")}

    async def _emit(self, cmd: CommandEnvelope, result: dict[str, Any]) -> None:
        shot = result.get("shot") or {}
        pid = shot.get("project_id")
        if self._emitter is None or pid is None:
            return
        await self._emitter(int(pid), f"command.{cmd.operation}", {
            "command_id": cmd.command_id, "target_object_id": cmd.target_object_id,
            "revision": shot.get("revision"),
        })
