"""Agent Service Token administration (COMMERCIAL-SPRINT-1).

One-click issuance/listing/revocation for scoped AgentServiceTokens used by
``POST /api/agent/mcp``. Invariants:

- The plaintext token is generated with ``secrets`` entropy, returned to
  the caller exactly once (``IssuedAgentToken.plaintext``), and never
  persisted or logged - the DB stores only its SHA-256 hash
  (``AgentServiceToken.token_hash``), verified constant-time at auth time.
- ``list_agent_tokens`` exposes neither plaintext nor hash.
- Scope/project rules fail closed: scopes must be a non-empty subset of
  ``read/write/generate`` and project ids a non-empty set of positive ints.
- Revocation is idempotent and stamps ``revoked_at`` once.

Rate-limit honesty note: ``AgentServiceToken`` has no per-token rate
column in the current schema (and this sprint's file boundary excludes
model/migration changes), so ``rate_limit_per_min`` cannot be persisted
yet. When set, it is registered in this module's process-local registry
and the agent MCP endpoint applies a dedicated bucket for that token id
in the same process; tokens without an entry use the endpoint's global
limiter. A persistent column + migration is the documented follow-up -
callers must not mistake the runtime registry for durable storage.

Transaction ownership stays with the caller (functions flush only), which
lets the CLI and tests wrap issuance in one commit.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Iterable

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models_agent_mcp import AgentServiceToken
from app.services.agent_mcp_auth import AGENT_SCOPES, hash_agent_token

_TOKEN_PREFIX = "fp_agent_"
_MAX_NAME_LEN = 128
_MAX_EXPIRES_DAYS = 3650
_MAX_RATE_PER_MIN = 100_000


class AgentTokenAdminError(Exception):
    code = "AGENT_TOKEN_ADMIN_ERROR"

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        if code:
            self.code = code


class TokenAdminValidationError(AgentTokenAdminError, ValueError):
    code = "AGENT_TOKEN_VALIDATION"


class TokenAdminNotFoundError(AgentTokenAdminError, LookupError):
    code = "AGENT_TOKEN_NOT_FOUND"


@dataclass(frozen=True)
class IssuedAgentToken:
    """One-time issuance result. ``plaintext`` is shown once, never stored."""

    token_id: int
    name: str
    scopes: tuple[str, ...]
    project_ids: tuple[int, ...]
    expires_at: datetime | None
    rate_limit_per_min: int | None
    plaintext: str = field(repr=False)

    def __repr__(self) -> str:  # defensive: plaintext must never leak via logs/reprs
        return (
            f"IssuedAgentToken(token_id={self.token_id}, name={self.name!r}, "
            f"scopes={self.scopes!r}, project_ids={self.project_ids!r}, "
            f"expires_at={self.expires_at!r}, rate_limit_per_min={self.rate_limit_per_min!r}, "
            "plaintext=[redacted])"
        )


# ---------------------------------------------------------------------------
# process-local per-token rate registry (see module docstring honesty note)
# ---------------------------------------------------------------------------

_RUNTIME_RATE_LIMITS: dict[int, int] = {}


def register_runtime_rate_limit(token_id: int, rate_limit_per_min: int | None) -> None:
    if rate_limit_per_min is None:
        _RUNTIME_RATE_LIMITS.pop(int(token_id), None)
    else:
        _RUNTIME_RATE_LIMITS[int(token_id)] = int(rate_limit_per_min)


def runtime_rate_limit_for_token(token_id: int) -> int | None:
    return _RUNTIME_RATE_LIMITS.get(int(token_id))


def clear_runtime_rate_limits() -> None:
    """Test/maintenance helper; production code never needs to call this."""
    _RUNTIME_RATE_LIMITS.clear()


# ---------------------------------------------------------------------------
# validation helpers
# ---------------------------------------------------------------------------

def _clean_name(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise TokenAdminValidationError("token name must be a non-empty string")
    name = value.strip()
    if len(name) > _MAX_NAME_LEN:
        raise TokenAdminValidationError(f"token name must be at most {_MAX_NAME_LEN} characters")
    return name


def _clean_scopes(value: Any) -> tuple[str, ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Iterable):
        raise TokenAdminValidationError("scopes must be an iterable of scope strings")
    cleaned: list[str] = []
    for item in value:
        if not isinstance(item, str) or item not in AGENT_SCOPES:
            raise TokenAdminValidationError(f"scope must be one of {sorted(AGENT_SCOPES)}, got {item!r}")
        if item not in cleaned:
            cleaned.append(item)
    if not cleaned:
        raise TokenAdminValidationError("scopes must include at least one of read/write/generate")
    return tuple(cleaned)


def _clean_project_ids(value: Any) -> tuple[int, ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Iterable):
        raise TokenAdminValidationError("project_ids must be an iterable of positive integers")
    cleaned: list[int] = []
    for item in value:
        if type(item) is not int or item < 1:
            raise TokenAdminValidationError("project_ids must be positive integers")
        if item not in cleaned:
            cleaned.append(item)
    if not cleaned:
        raise TokenAdminValidationError("project_ids must include at least one project")
    return tuple(cleaned)


def _clean_expires_in_days(value: Any) -> int | None:
    if value is None:
        return None
    if type(value) is not int or not 1 <= value <= _MAX_EXPIRES_DAYS:
        raise TokenAdminValidationError(f"expires_in_days must be an integer in 1..{_MAX_EXPIRES_DAYS} or None")
    return value


def _clean_rate_limit(value: Any) -> int | None:
    if value is None:
        return None
    if type(value) is not int or not 1 <= value <= _MAX_RATE_PER_MIN:
        raise TokenAdminValidationError(f"rate_limit_per_min must be an integer in 1..{_MAX_RATE_PER_MIN} or None")
    return value


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


# ---------------------------------------------------------------------------
# issue / list / revoke
# ---------------------------------------------------------------------------

async def issue_agent_token(
    db: AsyncSession,
    name: str,
    scopes: Iterable[str],
    project_ids: Iterable[int],
    expires_in_days: int | None = None,
    rate_limit_per_min: int | None = None,
    *,
    now: datetime | None = None,
) -> IssuedAgentToken:
    """Issue a scoped token; returns the plaintext exactly once to the caller."""
    clean_name = _clean_name(name)
    clean_scopes = _clean_scopes(scopes)
    clean_projects = _clean_project_ids(project_ids)
    days = _clean_expires_in_days(expires_in_days)
    rate = _clean_rate_limit(rate_limit_per_min)
    expires_at = None
    if days is not None:
        base = now or datetime.now(UTC)
        if base.tzinfo is None:
            base = base.replace(tzinfo=UTC)
        expires_at = base + timedelta(days=days)

    last_error: Exception | None = None
    for _attempt in range(5):  # hash-collision retry; practically unreachable with 256-bit entropy
        plaintext = _TOKEN_PREFIX + secrets.token_urlsafe(32)
        digest = hash_agent_token(plaintext)
        clash = await db.scalar(
            select(AgentServiceToken.id).where(AgentServiceToken.token_hash == digest)
        )
        if clash is not None:
            continue
        row = AgentServiceToken(
            name=clean_name,
            token_hash=digest,
            allowed_project_ids=list(clean_projects),
            scopes=list(clean_scopes),
            expires_at=expires_at,
        )
        try:
            async with db.begin_nested():
                db.add(row)
                await db.flush()
        except IntegrityError as exc:
            last_error = exc
            continue
        register_runtime_rate_limit(int(row.id), rate)
        return IssuedAgentToken(
            token_id=int(row.id),
            name=clean_name,
            scopes=clean_scopes,
            project_ids=clean_projects,
            expires_at=expires_at,
            rate_limit_per_min=rate,
            plaintext=plaintext,
        )
    raise TokenAdminValidationError("could not allocate a unique agent token; retry") from last_error


async def list_agent_tokens(db: AsyncSession) -> list[dict[str, Any]]:
    """List tokens without plaintext or hash material (safe for display/logs)."""
    rows = list(
        (await db.scalars(select(AgentServiceToken).order_by(AgentServiceToken.id))).all()
    )
    now = datetime.now(UTC)
    result: list[dict[str, Any]] = []
    for row in rows:
        expires_at = row.expires_at
        expired = expires_at is not None and (
            expires_at.replace(tzinfo=UTC) if expires_at.tzinfo is None else expires_at
        ) <= now
        result.append(
            {
                "id": int(row.id),
                "name": row.name,
                "scopes": list(row.scopes or []),
                "project_ids": list(row.allowed_project_ids or []),
                "revoked": row.revoked_at is not None,
                "revoked_at": _iso(row.revoked_at),
                "expired": bool(expired),
                "expires_at": _iso(expires_at),
                "created_at": _iso(row.created_at),
                "last_used_at": _iso(row.last_used_at),
                "rate_limit_per_min": _RUNTIME_RATE_LIMITS.get(int(row.id)),
            }
        )
    return result


async def revoke_agent_token(db: AsyncSession, token_id: int) -> AgentServiceToken:
    """Revoke a token (idempotent). Caller owns the surrounding transaction."""
    if type(token_id) is not int or token_id < 1:
        raise TokenAdminValidationError("token_id must be a positive integer")
    row = await db.get(AgentServiceToken, token_id)
    if row is None:
        raise TokenAdminNotFoundError(f"agent token {token_id} not found")
    if row.revoked_at is None:
        row.revoked_at = datetime.now(UTC)
        await db.flush()
    _RUNTIME_RATE_LIMITS.pop(int(row.id), None)
    return row


__all__ = [
    "AGENT_SCOPES",
    "AgentTokenAdminError",
    "IssuedAgentToken",
    "TokenAdminNotFoundError",
    "TokenAdminValidationError",
    "clear_runtime_rate_limits",
    "issue_agent_token",
    "list_agent_tokens",
    "register_runtime_rate_limit",
    "revoke_agent_token",
    "runtime_rate_limit_for_token",
]
