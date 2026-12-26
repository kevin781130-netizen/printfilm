"""Authentication, scoped authorization, rate limiting and audit for Agent MCP."""

from __future__ import annotations

import hashlib
import hmac
import math
import re
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Iterable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models_agent_mcp import AgentAuditLog, AgentServiceToken

import os

AGENT_SCOPES = frozenset({"read", "write", "generate"})
_AGENT_AUTH_CODE = -32001
_AGENT_SCOPE_CODE = -32003
_SENSITIVE_KEY_PARTS = ("token", "authorization", "secret")
_BEARER_RE = re.compile(r"(?i)\bBearer\s+[^\s,;]+")
_HEX_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")


class AgentMcpError(Exception):
    """Base error carrying a stable JSON-RPC application error code."""

    def __init__(self, code: int, message: str) -> None:
        self.code = int(code)
        self.message = str(message)
        super().__init__(self.message)


class AgentAuthError(AgentMcpError):
    pass


class AgentScopeError(AgentMcpError):
    pass


def _invalid_credentials() -> AgentAuthError:
    # Deliberately identical for missing, unknown, revoked and expired credentials.
    return AgentAuthError(_AGENT_AUTH_CODE, "invalid or expired agent credentials")


def _utc_datetime(value: datetime | None) -> datetime:
    if value is None:
        return datetime.now(UTC)
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def hash_agent_token(raw: str) -> str:
    """Hash a non-empty service token without logging or persisting its plaintext."""
    if not isinstance(raw, str) or not raw or raw.strip() != raw or any(ch.isspace() for ch in raw):
        raise ValueError("agent token must be a single non-whitespace token")
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def verify_agent_token_hash(raw: str, expected_hash: str) -> bool:
    """Fail closed on malformed inputs and compare the digest in constant time."""
    if not isinstance(raw, str) or not raw or raw.strip() != raw or any(ch.isspace() for ch in raw):
        return False
    if not isinstance(expected_hash, str) or _HEX_SHA256_RE.fullmatch(expected_hash) is None:
        return False
    return hmac.compare_digest(hashlib.sha256(raw.encode("utf-8")).hexdigest(), expected_hash)


def parse_bearer_token(authorization: str | None) -> str | None:
    """Accept exactly ``Bearer <one-token>``; reject alternate schemes and whitespace."""
    if not isinstance(authorization, str):
        return None
    match = re.fullmatch(r"Bearer ([^\s]+)", authorization, flags=re.ASCII)
    return match.group(1) if match else None


async def authenticate_agent_token(
    db: AsyncSession,
    authorization_header: str | None,
    now: datetime | None = None,
) -> AgentServiceToken:
    """Resolve a valid token row and mark its use in the caller's transaction.

    If FILMPRINT_LOCAL_SOLO_MODE=1 and no valid bearer token, auto-create
    chief-live@test.local user and return a synthetic token with full MCP scopes.
    The synthetic token is generated in-memory only — never persisted to DB,
    so no fixed string `chief-live@filmprint.app:solo` is ever written to
    `agent_service_tokens`.
    """
    if os.getenv("FILMPRINT_LOCAL_SOLO_MODE") == "1":
        # 本機單人免登入：無 Header、Token 過期或無效一律放行本機擁有者（全 MCP 權限）
        from app.models import User

        # 注意：email-validator 會把保留網域（如 .local）判定為不合法，
        # 導致回應序列化 500，故 solo 帳號採用可通過 EmailStr 驗證的網域。
        solo_email = "chief-live@filmprint.app"
        result = await db.execute(select(User).where(User.email == solo_email))
        user = result.scalar_one_or_none()
        if not user:
            user = User(
                email=solo_email,
                nickname="Chief",
                hashed_password="",  # solo 模式不使用密碼登入
                role="admin",
            )
            db.add(user)
            await db.flush()
        # 同步 projects 的 allowed_project_ids 到 user 物件（讓 _project_id 等邏輯得以使用）
        # 僅在記憶體中組裝 Token 物件，絕不寫入 agent_service_tokens 表
        from app.services.agent_mcp_auth import AgentServiceToken as _MemToken

        # S2：從 drama_projects (及 studio 專案) 中動態查詣 solo user 名下的專案 id，
        # 確保 allowed_project_ids 不為空，並能通過 project_id=1 等驗證。
        # 使用局部 import 避免循環問題
        from app.models_drama import DramaProject  # type: ignore
        drama_proj_result = await db.execute(
            select(DramaProject).where(DramaProject.user_id == user.id)  # type: ignore
        )
        drama_projects = drama_proj_result.scalars().all()
        project_ids = [str(p.id) for p in drama_projects]

        # 記憶體中合成的 token：id 使用負號表示「非 DB 行」，避免與 real DB id 冲突
        mem_token = _MemToken(
            id=-1,  # sentinel: 表示記憶體中僅存在，非 DB row
            name=solo_email,
            token_hash=hash_agent_token(f"{solo_email}:solo"),
            scopes=["read", "write", "generate"],
            allowed_project_ids=project_ids,
            expires_at=None,
            revoked_at=None,
            created_at=None,
            last_used_at=None,
        )
        return mem_token

    raw = parse_bearer_token(authorization_header)
    if raw is None:
        raise _invalid_credentials()
    result = await db.execute(
        select(AgentServiceToken).where(AgentServiceToken.token_hash == hash_agent_token(raw))
    )
    token_row = result.scalar_one_or_none()
    current = _utc_datetime(now)
    if token_row is None or token_row.revoked_at is not None:
        raise _invalid_credentials()
    if token_row.expires_at is not None and _utc_datetime(token_row.expires_at) <= current:
        raise _invalid_credentials()
    token_row.last_used_at = current
    await db.flush()
    return token_row


def _project_id(value: object) -> int:
    # bool is an int subclass but is never a valid external project identifier.
    if isinstance(value, bool):
        raise AgentScopeError(_AGENT_SCOPE_CODE, "invalid project scope")
    try:
        project_id = int(value)  # accepts the JSON string/int forms in the token contract
    except (TypeError, ValueError, OverflowError):
        raise AgentScopeError(_AGENT_SCOPE_CODE, "invalid project scope") from None
    if project_id < 1 or str(value).strip() != str(project_id):
        raise AgentScopeError(_AGENT_SCOPE_CODE, "invalid project scope")
    return project_id


def resolve_agent_scope(
    token_row: AgentServiceToken,
    requested_project_id: str | int | None = None,
) -> dict[str, object]:
    """Derive permissions exclusively from the persisted token, never query flags."""
    scopes = token_row.scopes
    if not isinstance(scopes, list) or any(not isinstance(scope, str) for scope in scopes):
        raise AgentScopeError(_AGENT_SCOPE_CODE, "invalid agent scopes")
    scope_set = frozenset(scopes)
    if not scope_set.issubset(AGENT_SCOPES):
        raise AgentScopeError(_AGENT_SCOPE_CODE, "invalid agent scopes")

    raw_project_ids = token_row.allowed_project_ids
    if not isinstance(raw_project_ids, list):
        raise AgentScopeError(_AGENT_SCOPE_CODE, "invalid project scope")
    allowed = frozenset(_project_id(value) for value in raw_project_ids)
    if requested_project_id is None:
        selected = allowed
    else:
        requested = _project_id(requested_project_id)
        if requested not in allowed:
            raise AgentScopeError(_AGENT_SCOPE_CODE, "project is outside the agent token scope")
        selected = frozenset({requested})
    return {
        "allowed_project_ids": selected,
        "allow_write": "write" in scope_set,
        "allow_generate": "generate" in scope_set,
    }


@dataclass
class _Bucket:
    tokens: float
    updated_at: float


class TokenBucketRateLimiter:
    """Small in-process limiter keyed by a non-secret token ID or token hash."""

    def __init__(
        self,
        capacity: float = 20.0,
        refill_rate_per_second: float = 10.0,
        *,
        clock=time.monotonic,
    ) -> None:
        if not math.isfinite(capacity) or capacity <= 0:
            raise ValueError("capacity must be positive")
        if not math.isfinite(refill_rate_per_second) or refill_rate_per_second <= 0:
            raise ValueError("refill rate must be positive")
        self.capacity = float(capacity)
        self.refill_rate_per_second = float(refill_rate_per_second)
        self._clock = clock
        self._buckets: dict[str, _Bucket] = {}
        self._lock = threading.Lock()

    def allow(self, token_key: str | int, cost: float = 1.0) -> bool:
        if not isinstance(token_key, (str, int)) or isinstance(token_key, bool) or not str(token_key):
            return False
        if not math.isfinite(cost) or cost <= 0:
            return False
        key = str(token_key)
        now = float(self._clock())
        with self._lock:
            bucket = self._buckets.setdefault(key, _Bucket(self.capacity, now))
            elapsed = max(0.0, now - bucket.updated_at)
            bucket.tokens = min(self.capacity, bucket.tokens + elapsed * self.refill_rate_per_second)
            bucket.updated_at = now
            if cost > bucket.tokens:
                return False
            bucket.tokens -= cost
            return True

    def reset(self, token_key: str | int | None = None) -> None:
        """Clear all buckets, or one bucket, without exposing any token material."""
        with self._lock:
            if token_key is None:
                self._buckets.clear()
            else:
                self._buckets.pop(str(token_key), None)


def _sanitize_summary(value: Any, sensitive_values: tuple[str, ...]) -> Any:
    if isinstance(value, dict):
        sanitized = {}
        for key, item in value.items():
            key_text = str(key)
            if any(part in key_text.casefold() for part in _SENSITIVE_KEY_PARTS):
                continue
            sanitized[key_text] = _sanitize_summary(item, sensitive_values)
        return sanitized
    if isinstance(value, (list, tuple)):
        return [_sanitize_summary(item, sensitive_values) for item in value]
    if isinstance(value, str):
        result = _BEARER_RE.sub("Bearer [redacted]", value)
        for secret in sensitive_values:
            result = result.replace(secret, "[redacted]")
        return result
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, datetime):
        return value.isoformat()
    return "[unserializable]"


async def record_agent_audit(
    db: AsyncSession,
    *,
    agent_name: str,
    method: str,
    decision: str,
    agent_token_id: int | None = None,
    tool_or_resource: str | None = None,
    project_id: int | None = None,
    error_code: str | None = None,
    estimated_cost_fen: int | None = None,
    billing_owner_id: int | None = None,
    request_summary: dict[str, Any] | None = None,
    sensitive_values: Iterable[str] | None = None,
) -> AgentAuditLog:
    """Add a sanitized audit row; transaction ownership remains with the caller."""
    if decision not in {"allow", "deny"}:
        raise ValueError("audit decision must be allow or deny")
    if isinstance(sensitive_values, str):
        sensitive_values = (sensitive_values,)
    secrets = tuple(
        value for value in (sensitive_values or ())
        if isinstance(value, str) and value
    )
    summary = _sanitize_summary(request_summary or {}, secrets)
    row = AgentAuditLog(
        agent_token_id=agent_token_id,
        agent_name=str(agent_name)[:128],
        method=str(method)[:128],
        tool_or_resource=str(tool_or_resource)[:256] if tool_or_resource is not None else None,
        project_id=project_id,
        decision=decision,
        error_code=str(error_code)[:64] if error_code is not None else None,
        estimated_cost_fen=estimated_cost_fen,
        billing_owner_id=billing_owner_id,
        request_summary=summary,
    )
    db.add(row)
    await db.flush()
    return row
