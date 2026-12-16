"""QA-KNIFE07: independent security / negative regression suite for Agent MCP.

Scope (independent from the implementation test-suite):

* query flags (``allow_write`` / ``allow_generate`` / ``project_id``) can never
  widen a token-scoped identity;
* an agent service token is rejected by every admin route (MCP and non-MCP);
* credential parsing / revocation / expiry fail closed and never echo the
  plaintext token;
* project-set binding cannot be widened by arguments;
* per-token rate limiting uses an HTTP-200 + JSON-RPC error envelope;
* allow / deny decisions are persisted in ``agent_audit_logs`` and the audit
  summary never contains credentials;
* malformed JSON-RPC payloads are rejected with stable error codes.

This file uses an in-process ASGI transport backed by a temporary SQLite
database.  It is therefore an API / Security regression suite, NOT a Real
Server / Integration Test and NOT a browser test.
"""
from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import Settings
from app.database import Base, get_db
import app.models  # noqa: F401
import app.models_agent_mcp  # noqa: F401
import app.models_drama  # noqa: F401
import app.models_printfilm_studio  # noqa: F401
from app.models import User
from app.models_agent_mcp import AgentAuditLog, AgentServiceToken
from app.models_drama import DramaProject
from app.services.agent_mcp_auth import (
    TokenBucketRateLimiter,
    hash_agent_token,
    record_agent_audit,
)

_QA_READ_TOKEN = "qa-knife07-read-token-20261216-aaaa"
_QA_WRITE_TOKEN = "qa-knife07-write-token-20261216-bbbb"
_QA_GENERATE_TOKEN = "qa-knife07-generate-token-20261216-cccc"
_QA_REVOKED_TOKEN = "qa-knife07-revoked-token-20261216-dddd"
_QA_EXPIRED_TOKEN = "qa-knife07-expired-token-20261216-eeee"
_QA_UNKNOWN_TOKEN = "qa-knife07-unknown-token-20261216-ffff"

_ALL_TOKENS = (
    _QA_READ_TOKEN,
    _QA_WRITE_TOKEN,
    _QA_GENERATE_TOKEN,
    _QA_REVOKED_TOKEN,
    _QA_EXPIRED_TOKEN,
    _QA_UNKNOWN_TOKEN,
)

_MISSING = object()


def _auth_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _rpc(
    client: httpx.AsyncClient,
    token: str,
    method: str,
    params: object = _MISSING,
    *,
    query: str = "",
    req_id: int = 1,
) -> httpx.Response:
    payload: dict[str, object] = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not _MISSING:
        payload["params"] = params
    return await client.post(
        f"/api/agent/mcp{query}",
        headers=_auth_headers(token),
        json=payload,
    )


async def _call(
    client: httpx.AsyncClient,
    token: str,
    name: str,
    arguments: dict[str, object],
    *,
    query: str = "",
    req_id: int = 1,
) -> httpx.Response:
    return await _rpc(
        client,
        token,
        "tools/call",
        {"name": name, "arguments": arguments},
        query=query,
        req_id=req_id,
    )


def _assert_rpc_error(
    response: httpx.Response,
    code: int,
    *,
    data_code: str | None = None,
    contains: str | None = None,
    expected_id: object = _MISSING,
) -> dict:
    assert response.status_code == 200, response.text
    body = response.json()
    assert body.get("jsonrpc") == "2.0", body
    assert "id" in body, body
    if expected_id is not _MISSING:
        assert body.get("id") == expected_id, body
    error = body.get("error")
    assert isinstance(error, dict), body
    assert error.get("code") == code, body
    if data_code is not None:
        assert (error.get("data") or {}).get("code") == data_code, body
    if contains is not None:
        assert contains in str(error.get("message")), body
    for token in _ALL_TOKENS:
        assert token not in response.text
    return body


async def _seed(db: AsyncSession) -> dict[str, int]:
    admin_user = User(
        email="qa-knife07-admin@example.com",
        hashed_password="qa-not-used-hash",
        role="admin",
    )
    owner = User(
        email="qa-knife07-owner@example.com",
        hashed_password="qa-not-used-hash",
        role="user",
    )
    db.add_all([admin_user, owner])
    await db.flush()

    project_a = DramaProject(user_id=owner.id, title="QA KNIFE07 Project A")
    project_b = DramaProject(user_id=owner.id, title="QA KNIFE07 Project B")
    db.add_all([project_a, project_b])
    await db.flush()

    now = datetime.now(UTC)
    read_token = AgentServiceToken(
        name="qa-reader",
        token_hash=hash_agent_token(_QA_READ_TOKEN),
        allowed_project_ids=[project_a.id],
        scopes=["read"],
    )
    write_token = AgentServiceToken(
        name="qa-writer",
        token_hash=hash_agent_token(_QA_WRITE_TOKEN),
        allowed_project_ids=[project_a.id],
        scopes=["read", "write"],
    )
    generate_token = AgentServiceToken(
        name="qa-generator",
        token_hash=hash_agent_token(_QA_GENERATE_TOKEN),
        allowed_project_ids=[project_a.id],
        scopes=["read", "write", "generate"],
    )
    revoked_token = AgentServiceToken(
        name="qa-revoked",
        token_hash=hash_agent_token(_QA_REVOKED_TOKEN),
        allowed_project_ids=[project_a.id],
        scopes=["read", "write", "generate"],
        revoked_at=now - timedelta(seconds=1),
    )
    expired_token = AgentServiceToken(
        name="qa-expired",
        token_hash=hash_agent_token(_QA_EXPIRED_TOKEN),
        allowed_project_ids=[project_a.id],
        scopes=["read"],
        expires_at=now - timedelta(seconds=1),
    )
    db.add_all([read_token, write_token, generate_token, revoked_token, expired_token])
    await db.commit()

    return {
        "admin_id": int(admin_user.id),
        "owner_id": int(owner.id),
        "project_a": int(project_a.id),
        "project_b": int(project_b.id),
        "read_token_id": int(read_token.id),
        "write_token_id": int(write_token.id),
        "generate_token_id": int(generate_token.id),
        "revoked_token_id": int(revoked_token.id),
        "expired_token_id": int(expired_token.id),
    }


@pytest.fixture
async def qa_env(tmp_path, monkeypatch):
    """Isolated ASGI + temporary SQLite database for the KNIFE-07 QA suite."""
    from app.api.agent import mcp as agent_route
    from app.api.admin import router as admin_router

    enabled_settings = Settings(_env_file=None, printfilm_studio_enabled=True)
    monkeypatch.setattr("app.printfilm_studio.get_settings", lambda: enabled_settings)
    agent_route.rate_limiter.reset()

    db_file = tmp_path / "qa-knife07.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}", future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    async with SessionLocal() as db:
        ids = await _seed(db)

    app = FastAPI()
    app.include_router(admin_router, prefix="/api")
    app.include_router(agent_route.router, prefix="/api")

    async def _override_get_db():
        async with SessionLocal() as session:
            yield session

    app.dependency_overrides[get_db] = _override_get_db
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://qa.test") as client:
            yield {"client": client, "SessionLocal": SessionLocal, **ids}
    finally:
        agent_route.rate_limiter.reset()
        await engine.dispose()


async def test_query_flags_cannot_escalate_write_or_generate_scope(qa_env):
    """?allow_write / ?allow_generate are never an authorization source."""
    client = qa_env["client"]
    project_a = qa_env["project_a"]

    read_tools = await _rpc(
        client,
        _QA_READ_TOKEN,
        "tools/list",
        query="?allow_write=true&allow_generate=true",
    )
    assert read_tools.status_code == 200, read_tools.text
    read_annotations = {
        row["name"]: row["annotations"] for row in read_tools.json()["result"]["tools"]
    }
    assert read_annotations["production_upsert_asset"]["writePermitted"] is False
    assert read_annotations["production_render_previs_3d"]["writePermitted"] is False

    write_tools = await _rpc(
        client,
        _QA_WRITE_TOKEN,
        "tools/list",
        query="?allow_generate=true",
    )
    assert write_tools.status_code == 200, write_tools.text
    write_annotations = {
        row["name"]: row["annotations"] for row in write_tools.json()["result"]["tools"]
    }
    assert write_annotations["production_upsert_asset"]["writePermitted"] is True
    assert write_annotations["production_render_previs_3d"]["writePermitted"] is False

    read_write_denied = await _call(
        client,
        _QA_READ_TOKEN,
        "production_upsert_asset",
        {
            "project_id": project_a,
            "asset_id": "qa-asset-1",
            "kind": "character",
            "name": "QA Hero",
            "media_url": "http://127.0.0.1:8000/static/qa-hero.png",
        },
        query="?allow_write=true&allow_generate=true",
    )
    _assert_rpc_error(read_write_denied, -32003, data_code="MCP_WRITE_FORBIDDEN")

    read_generate_denied = await _call(
        client,
        _QA_READ_TOKEN,
        "production_render_previs_3d",
        {"project_id": project_a, "shot_id": "qa-shot-1"},
        query="?allow_generate=true",
    )
    body = _assert_rpc_error(read_generate_denied, -32003)
    assert body["error"]["data"]["code"] in {
        "MCP_WRITE_FORBIDDEN",
        "MCP_GENERATE_FORBIDDEN",
    }

    write_generate_denied = await _call(
        client,
        _QA_WRITE_TOKEN,
        "production_render_previs_3d",
        {"project_id": project_a, "shot_id": "qa-shot-1"},
        query="?allow_generate=true",
    )
    _assert_rpc_error(write_generate_denied, -32003, data_code="MCP_GENERATE_FORBIDDEN")


async def test_agent_token_is_rejected_by_admin_mcp_and_admin_non_mcp_routes(qa_env):
    """R-04: an agent service token must never reach any admin surface."""
    client = qa_env["client"]

    admin_mcp = await client.post(
        "/api/admin/mcp",
        headers=_auth_headers(_QA_GENERATE_TOKEN),
        json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
    )
    assert admin_mcp.status_code in {401, 403}, admin_mcp.text
    assert _QA_GENERATE_TOKEN not in admin_mcp.text

    for path in ("/api/admin/users", "/api/admin/teams"):
        admin_route = await client.get(path, headers=_auth_headers(_QA_GENERATE_TOKEN))
        assert admin_route.status_code in {401, 403}, (path, admin_route.text)
        assert _QA_GENERATE_TOKEN not in admin_route.text


async def test_authorization_header_variants_fail_closed_without_leaking_plaintext(qa_env):
    """Only exactly ``Bearer <one-token>`` is accepted."""
    client = qa_env["client"]

    variants: list[tuple[str, str | None]] = [
        ("missing-header", None),
        ("empty-header", ""),
        ("scheme-only", "Bearer"),
        ("scheme-and-space-only", "Bearer "),
        ("basic-scheme", f"Basic {_QA_READ_TOKEN}"),
        ("lowercase-scheme", f"bearer {_QA_READ_TOKEN}"),
        ("uppercase-scheme", f"BEARER {_QA_READ_TOKEN}"),
        ("wrong-scheme", f"Token {_QA_READ_TOKEN}"),
        ("double-space", f"Bearer  {_QA_READ_TOKEN}"),
        ("trailing-token-text", f"Bearer {_QA_READ_TOKEN} extra"),
        ("leading-space", f" Bearer {_QA_READ_TOKEN}"),
    ]

    for label, header_value in variants:
        headers = {} if header_value is None else {"Authorization": header_value}
        response = await client.post(
            "/api/agent/mcp",
            headers=headers,
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
        )
        assert response.status_code == 200, (label, response.text)
        body = response.json()
        assert body["error"]["code"] == -32001, (label, body)
        assert body["error"]["data"]["code"] == "AGENT_TOKEN_INVALID", (label, body)
        assert _QA_READ_TOKEN not in response.text, label


async def test_unknown_revoked_and_expired_tokens_are_indistinguishable_and_hashed_at_rest(qa_env):
    """Credential probing must not distinguish unknown / revoked / expired."""
    client = qa_env["client"]

    messages: set[str] = set()
    for token in (_QA_UNKNOWN_TOKEN, _QA_REVOKED_TOKEN, _QA_EXPIRED_TOKEN):
        response = await _rpc(client, token, "initialize", {"protocolVersion": "2025-06-18"})
        body = _assert_rpc_error(
            response,
            -32001,
            data_code="AGENT_TOKEN_INVALID",
            expected_id=None,
        )
        messages.add(str(body["error"]["message"]))
        assert token not in response.text

    assert len(messages) == 1, messages

    async with qa_env["SessionLocal"]() as db:
        token_rows = list((await db.scalars(select(AgentServiceToken))).all())
        audit_rows = list((await db.scalars(select(AgentAuditLog))).all())

    assert len(token_rows) == 5
    for row in token_rows:
        assert len(row.token_hash) == 64
        for token in _ALL_TOKENS:
            assert token not in str(row.token_hash)
            for column in AgentServiceToken.__table__.columns:
                assert token not in str(getattr(row, column.name))
    for row in audit_rows:
        for token in _ALL_TOKENS:
            assert token not in str(row.request_summary)


async def test_project_set_binding_cannot_be_widened_by_arguments_or_query(qa_env):
    """A token bound to project A can never act on project B."""
    client = qa_env["client"]
    project_a = qa_env["project_a"]
    project_b = qa_env["project_b"]

    outside_int = await _call(
        client,
        _QA_READ_TOKEN,
        "get_production_status",
        {"project_id": project_b},
    )
    _assert_rpc_error(outside_int, -32003, data_code="AGENT_SCOPE_DENIED")

    outside_str = await _call(
        client,
        _QA_READ_TOKEN,
        "get_production_status",
        {"project_id": str(project_b)},
    )
    _assert_rpc_error(outside_str, -32003, data_code="AGENT_SCOPE_DENIED")

    outside_write = await _call(
        client,
        _QA_WRITE_TOKEN,
        "production_upsert_asset",
        {
            "project_id": project_b,
            "asset_id": "qa-outside",
            "kind": "scene",
            "name": "Outside",
            "media_url": "http://127.0.0.1:8000/static/outside.png",
        },
    )
    _assert_rpc_error(outside_write, -32003, data_code="AGENT_SCOPE_DENIED")

    inside = await _call(
        client,
        _QA_READ_TOKEN,
        "get_production_status",
        {"project_id": project_a},
    )
    assert inside.status_code == 200, inside.text
    assert inside.json()["result"]["isError"] is False

    # Query flags are not an authorization source: they cannot narrow or widen
    # the project binding of the token.
    query_ignored = await _call(
        client,
        _QA_READ_TOKEN,
        "get_production_status",
        {"project_id": project_a},
        query=f"?project_id={project_b}&allow_write=true&allow_generate=true",
    )
    assert query_ignored.status_code == 200, query_ignored.text
    assert query_ignored.json()["result"]["isError"] is False


async def test_per_token_rate_limit_returns_http_200_jsonrpc_error_and_isolated(qa_env):
    """The limiter is per token and still uses the HTTP-200 error envelope."""
    from app.api.agent import mcp as agent_route

    client = qa_env["client"]
    original = agent_route.rate_limiter
    agent_route.rate_limiter = TokenBucketRateLimiter(capacity=2, refill_rate_per_second=0.000001)
    try:
        for req_id in (1, 2):
            response = await _rpc(
                client,
                _QA_READ_TOKEN,
                "initialize",
                {"protocolVersion": "2025-06-18"},
                req_id=req_id,
            )
            assert response.status_code == 200, response.text
            assert response.json()["result"]["protocolVersion"] == "2025-06-18"

        limited = await _rpc(
            client,
            _QA_READ_TOKEN,
            "initialize",
            {"protocolVersion": "2025-06-18"},
            req_id=3,
        )
        _assert_rpc_error(limited, -32029, data_code="RATE_LIMITED", expected_id=3)

        # A different token has its own bucket and is unaffected.
        other_token = await _rpc(
            client,
            _QA_GENERATE_TOKEN,
            "initialize",
            {"protocolVersion": "2025-06-18"},
            req_id=4,
        )
        assert other_token.status_code == 200, other_token.text
        assert other_token.json()["result"]["protocolVersion"] == "2025-06-18"
    finally:
        agent_route.rate_limiter = original
        agent_route.rate_limiter.reset()

    async with qa_env["SessionLocal"]() as db:
        audit_rows = list((await db.scalars(select(AgentAuditLog))).all())

    rate_limited_rows = [row for row in audit_rows if row.error_code == "RATE_LIMITED"]
    assert rate_limited_rows, "rate-limit denial must be persisted in the audit log"
    assert all(row.decision == "deny" for row in rate_limited_rows)
    for row in audit_rows:
        for token in _ALL_TOKENS:
            assert token not in str(row.request_summary)


async def test_allow_and_deny_decisions_are_persisted_without_plaintext_token(qa_env, caplog):
    """Authenticated allow / deny calls are both written to agent_audit_logs."""
    client = qa_env["client"]
    project_a = qa_env["project_a"]

    with caplog.at_level(logging.DEBUG):
        allowed = await _rpc(client, _QA_READ_TOKEN, "initialize", {"protocolVersion": "2025-06-18"})
        assert allowed.status_code == 200, allowed.text

        denied = await _call(
            client,
            _QA_READ_TOKEN,
            "production_upsert_asset",
            {"project_id": project_a},
        )
        _assert_rpc_error(denied, -32003, data_code="MCP_WRITE_FORBIDDEN")

    async with qa_env["SessionLocal"]() as db:
        rows = list((await db.scalars(select(AgentAuditLog).order_by(AgentAuditLog.id))).all())

    assert len(rows) >= 2
    decisions = {row.decision for row in rows}
    assert decisions == {"allow", "deny"}
    deny_rows = [row for row in rows if row.decision == "deny"]
    assert any(row.error_code == "MCP_WRITE_FORBIDDEN" for row in deny_rows)
    assert all(row.agent_token_id == qa_env["read_token_id"] for row in rows)

    for row in rows:
        summary_text = json.dumps(row.request_summary, ensure_ascii=False, sort_keys=True)
        for token in _ALL_TOKENS:
            assert token not in summary_text
            assert token not in str(row.agent_name)
        assert "authorization" not in summary_text.casefold()

    assert _QA_READ_TOKEN not in caplog.text


async def test_audit_sanitizer_removes_sensitive_keys_and_masks_bearer_values(qa_env):
    """Service-level sanitizer check: sensitive keys are dropped, values masked."""
    summary_input = {
        "method": "tools/call",
        "authorization": f"Bearer {_QA_READ_TOKEN}",
        "token": _QA_READ_TOKEN,
        "api_secret": "super-secret-value",
        "nested": {
            "access_token": _QA_READ_TOKEN,
            "client_secret": "nested-secret",
            "safe": "keep-me",
        },
        "bearer_text": f"Bearer {_QA_READ_TOKEN}",
        "plain_value": _QA_READ_TOKEN,
    }

    async with qa_env["SessionLocal"]() as db:
        row = await record_agent_audit(
            db,
            agent_name="qa-sanitizer",
            method="tools/call",
            decision="deny",
            agent_token_id=qa_env["read_token_id"],
            tool_or_resource="production_upsert_asset",
            error_code="QA_SANITIZER",
            request_summary=summary_input,
            sensitive_values=(_QA_READ_TOKEN,),
        )
        await db.commit()
        stored = row.request_summary

    assert "authorization" not in stored
    assert "token" not in stored
    assert "api_secret" not in stored
    assert "access_token" not in stored["nested"]
    assert "client_secret" not in stored["nested"]
    assert stored["nested"]["safe"] == "keep-me"
    assert stored["bearer_text"] == "Bearer [redacted]"
    assert stored["plain_value"] == "[redacted]"

    serialized = json.dumps(stored, ensure_ascii=False, sort_keys=True)
    assert _QA_READ_TOKEN not in serialized
    assert "super-secret-value" not in serialized
    assert "nested-secret" not in serialized


async def test_malformed_json_rpc_payloads_are_rejected_with_stable_codes(qa_env):
    """Malformed body / method / params boundaries stay HTTP-200 JSON-RPC errors."""
    client = qa_env["client"]

    malformed = await client.post(
        "/api/agent/mcp",
        headers={**_auth_headers(_QA_READ_TOKEN), "Content-Type": "application/json"},
        content=b'{"jsonrpc": "2.0", "method": "initialize"',
    )
    _assert_rpc_error(malformed, -32700, expected_id=None)

    json_array = await client.post(
        "/api/agent/mcp",
        headers={**_auth_headers(_QA_READ_TOKEN), "Content-Type": "application/json"},
        json=["jsonrpc", "2.0"],
    )
    _assert_rpc_error(json_array, -32700, expected_id=None)

    wrong_version = await client.post(
        "/api/agent/mcp",
        headers=_auth_headers(_QA_READ_TOKEN),
        json={"jsonrpc": "1.0", "id": 1, "method": "initialize"},
    )
    _assert_rpc_error(wrong_version, -32600, expected_id=1)

    unknown_method = await _rpc(client, _QA_READ_TOKEN, "qa/unknown-method")
    _assert_rpc_error(unknown_method, -32601, expected_id=1)

    missing_params = await _rpc(client, _QA_READ_TOKEN, "tools/call")
    _assert_rpc_error(missing_params, -32602, contains="UNKNOWN_TOOL", expected_id=1)

    missing_tool_name = await _rpc(client, _QA_READ_TOKEN, "tools/call", {"arguments": {}})
    _assert_rpc_error(
        missing_tool_name,
        -32602,
        contains="UNKNOWN_TOOL",
        expected_id=1,
    )

    unknown_tool = await _rpc(
        client,
        _QA_READ_TOKEN,
        "tools/call",
        {"name": "qa_unknown_tool", "arguments": {}},
    )
    _assert_rpc_error(unknown_tool, -32602, contains="UNKNOWN_TOOL", expected_id=1)

    missing_required_argument = await _rpc(
        client,
        _QA_READ_TOKEN,
        "tools/call",
        {"name": "check_model_adapter", "arguments": {}},
    )
    _assert_rpc_error(
        missing_required_argument,
        -32602,
        contains="MISSING_REQUIRED_ARGUMENT",
        expected_id=1,
    )

    async with qa_env["SessionLocal"]() as db:
        rows = list((await db.scalars(select(AgentAuditLog))).all())

    assert rows, "authenticated malformed calls must be audited"
    error_codes = {row.error_code for row in rows}
    assert "PARSE_ERROR" in error_codes
    assert "INVALID_REQUEST" in error_codes
    assert "-32601" in error_codes
    assert "-32602" in error_codes
    assert all(row.decision == "deny" for row in rows)
    for row in rows:
        for token in _ALL_TOKENS:
            assert token not in str(row.request_summary)
