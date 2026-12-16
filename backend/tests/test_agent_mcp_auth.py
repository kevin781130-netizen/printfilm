from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.models_agent_mcp import AgentAuditLog, AgentServiceToken
from app.services.agent_mcp_auth import (
    AgentAuthError,
    AgentScopeError,
    TokenBucketRateLimiter,
    authenticate_agent_token,
    hash_agent_token,
    parse_bearer_token,
    record_agent_audit,
    resolve_agent_scope,
    verify_agent_token_hash,
)

RAW_TOKEN = "unit-test-agent-token-never-persist"
NOW = datetime(2026, 12, 16, 4, 0, tzinfo=UTC)


def _token_row(**changes):
    values = {
        "id": 7,
        "name": "phase1-agent",
        "token_hash": hash_agent_token(RAW_TOKEN),
        "allowed_project_ids": [101, "202"],
        "scopes": ["read", "write", "generate"],
        "daily_budget_fen": 0,
        "max_parallel_generations": 1,
        "revoked_at": None,
        "expires_at": NOW + timedelta(hours=1),
        "last_used_at": None,
    }
    values.update(changes)
    return SimpleNamespace(**values)


def _db_for(row):
    result = MagicMock()
    result.scalar_one_or_none.return_value = row
    db = MagicMock()
    db.execute = AsyncMock(return_value=result)
    db.flush = AsyncMock()
    return db


def test_model_columns_have_required_defaults_and_constraints():
    token_columns = AgentServiceToken.__table__.columns
    assert token_columns.token_hash.unique is True
    assert token_columns.token_hash.type.length == 64
    assert token_columns.daily_budget_fen.default.arg == 0
    assert token_columns.max_parallel_generations.default.arg == 1
    assert token_columns.revoked_at.nullable is True
    assert token_columns.expires_at.nullable is True
    assert token_columns.last_used_at.nullable is True
    assert AgentAuditLog.__table__.columns.decision.nullable is False
    assert AgentAuditLog.__table__.columns.request_summary.type.__class__.__name__ == "JSON"


def test_hash_and_verify_are_sha256_and_fail_closed():
    expected = hashlib.sha256(RAW_TOKEN.encode()).hexdigest()
    assert hash_agent_token(RAW_TOKEN) == expected
    assert verify_agent_token_hash(RAW_TOKEN, expected) is True
    assert verify_agent_token_hash("wrong", expected) is False
    assert verify_agent_token_hash("", expected) is False
    assert verify_agent_token_hash(None, expected) is False
    assert verify_agent_token_hash(RAW_TOKEN, "") is False
    assert verify_agent_token_hash(RAW_TOKEN, "z" * 64) is False
    with pytest.raises(ValueError):
        hash_agent_token("two tokens")


@pytest.mark.parametrize("value", [None, "", "Bearer", "Bearer ", "bearer abc", "Basic abc", "Bearer  abc", "Bearer abc ", " Bearer abc", "Bearer abc def", "Bearer abc\tdef"])
def test_parse_bearer_rejects_ambiguous_headers(value):
    assert parse_bearer_token(value) is None


def test_parse_bearer_accepts_one_exact_token():
    assert parse_bearer_token(f"Bearer {RAW_TOKEN}") == RAW_TOKEN


@pytest.mark.asyncio
async def test_authenticate_valid_token_updates_last_used_without_commit():
    row = _token_row()
    db = _db_for(row)
    authenticated = await authenticate_agent_token(db, f"Bearer {RAW_TOKEN}", now=NOW)
    assert authenticated is row
    assert row.last_used_at == NOW
    db.flush.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "header,row",
    [
        (None, None),
        ("Basic nope", None),
        (f"Bearer {RAW_TOKEN}", None),
        (f"Bearer {RAW_TOKEN}", _token_row(revoked_at=NOW - timedelta(seconds=1))),
        (f"Bearer {RAW_TOKEN}", _token_row(expires_at=NOW)),
        (f"Bearer {RAW_TOKEN}", _token_row(expires_at=NOW - timedelta(seconds=1))),
    ],
)
async def test_authenticate_rejects_all_invalid_credentials_with_one_error(header, row):
    db = _db_for(row)
    with pytest.raises(AgentAuthError) as caught:
        await authenticate_agent_token(db, header, now=NOW)
    assert caught.value.code == -32001
    assert caught.value.message == "invalid or expired agent credentials"
    db.flush.assert_not_awaited()


def test_scope_is_derived_from_token_and_requested_project_intersection():
    row = _token_row(scopes=["read", "write"])
    full = resolve_agent_scope(row)
    assert full == {
        "allowed_project_ids": frozenset({101, 202}),
        "allow_write": True,
        "allow_generate": False,
    }
    selected = resolve_agent_scope(row, requested_project_id="202")
    assert selected["allowed_project_ids"] == frozenset({202})
    assert selected["allow_write"] is True


@pytest.mark.parametrize("project_id", [303, "303", 0])
def test_scope_denies_project_outside_token(project_id):
    with pytest.raises(AgentScopeError) as caught:
        resolve_agent_scope(_token_row(), requested_project_id=project_id)
    assert caught.value.code == -32003


@pytest.mark.parametrize("changes", [{"scopes": ["read", "admin"]}, {"scopes": "read"}, {"allowed_project_ids": None}, {"allowed_project_ids": [True]}])
def test_scope_rejects_malformed_persisted_values(changes):
    with pytest.raises(AgentScopeError):
        resolve_agent_scope(_token_row(**changes))


def test_token_bucket_limits_per_token_refills_and_resets():
    now = [100.0]
    limiter = TokenBucketRateLimiter(capacity=2, refill_rate_per_second=1, clock=lambda: now[0])
    assert limiter.allow(7) is True
    assert limiter.allow(7) is True
    assert limiter.allow(7) is False
    assert limiter.allow(8) is True  # independent per-token bucket
    now[0] += 1
    assert limiter.allow(7) is True
    assert limiter.allow(7) is False
    limiter.reset(7)
    assert limiter.allow(7) is True
    limiter.reset()
    assert limiter.allow(7, cost=2) is True
    assert limiter.allow(7) is False


def test_token_bucket_rejects_invalid_configuration_and_costs():
    with pytest.raises(ValueError):
        TokenBucketRateLimiter(capacity=0)
    with pytest.raises(ValueError):
        TokenBucketRateLimiter(refill_rate_per_second=0)
    limiter = TokenBucketRateLimiter()
    assert limiter.allow(7, cost=0) is False
    assert limiter.allow(7, cost=float("nan")) is False
    assert limiter.allow(True) is False


@pytest.mark.asyncio
async def test_audit_recursively_removes_sensitive_keys_and_bearer_values():
    db = MagicMock()
    db.add = MagicMock()
    db.flush = AsyncMock()
    row = await record_agent_audit(
        db,
        agent_token_id=7,
        agent_name="phase1-agent",
        method="tools/call",
        tool_or_resource="production_dispatch_video",
        project_id=101,
        decision="deny",
        error_code="-32003",
        estimated_cost_fen=120,
        billing_owner_id=9,
        request_summary={
            "shot_id": "s1",
            "token": RAW_TOKEN,
            "nested": {
                "Authorization": f"Bearer {RAW_TOKEN}",
                "client_secret": "do-not-store",
                "safe": "kept",
            },
            "headers": [f"prefix Bearer {RAW_TOKEN} suffix"],
            "note": RAW_TOKEN,
        },
        sensitive_values=[RAW_TOKEN],
    )
    assert isinstance(row, AgentAuditLog)
    db.add.assert_called_once_with(row)
    db.flush.assert_awaited_once()
    summary = row.request_summary
    assert summary["shot_id"] == "s1"
    assert summary["nested"] == {"safe": "kept"}
    assert "token" not in summary
    serialized = json.dumps(summary)
    assert RAW_TOKEN not in serialized
    assert "do-not-store" not in serialized
    assert "[redacted]" in serialized


@pytest.mark.asyncio
async def test_audit_rejects_invalid_decision_before_db_write():
    db = MagicMock()
    db.add = MagicMock()
    db.flush = AsyncMock()
    with pytest.raises(ValueError):
        await record_agent_audit(db, agent_name="a", method="m", decision="maybe")
    db.add.assert_not_called()
    db.flush.assert_not_awaited()
