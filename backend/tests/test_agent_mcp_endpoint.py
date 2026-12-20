"""KNIFE-07 Agent MCP endpoint tests: scoped identity, HTTP-200 error envelope, isolation, audit, rate limit.

端點：POST /api/agent/mcp（Bearer AgentServiceToken）。
驗證：未認證/吊銷/過期統一 -32001；scope 來自 token（query allow_write 無效）；
read/write/generate 三級閘門；專案交集；agent token 拒絕 /api/admin/*；
append-only 稽核且無明文 token；per-token 限流；notifications 202。
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import Settings
from app.database import Base, get_db
import app.models_agent_mcp  # noqa: F401
import app.models_printfilm_studio  # noqa: F401
from app.models import User
from app.models_agent_mcp import AgentAuditLog, AgentServiceToken
from app.models_drama import DramaProject
from app.services.agent_mcp_auth import TokenBucketRateLimiter, hash_agent_token
from app.services.auth import create_access_token, hash_password

_READ_TOKEN = "agent-read-token-for-tests-0001"
_WRITE_TOKEN = "agent-write-token-for-tests-0002"
_GENERATE_TOKEN = "agent-generate-token-for-tests-0003"
_REVOKED_TOKEN = "agent-revoked-token-for-tests-0004"
_EXPIRED_TOKEN = "agent-expired-token-for-tests-0005"
_EMPTY_SCOPE_TOKEN = "agent-empty-scope-token-for-tests-0006"


async def _seed(db):
    admin_user = User(email="agent-admin@example.com", hashed_password=hash_password("AdminPass123!"), role="admin")
    owner = User(email="agent-owner@example.com", hashed_password=hash_password("OwnerPass123!"), role="user")
    db.add_all([admin_user, owner])
    await db.flush()
    proj = DramaProject(user_id=owner.id, title="Agent MCP Project")
    proj2 = DramaProject(user_id=owner.id, title="Other Project")
    db.add_all([proj, proj2])
    await db.flush()
    now = datetime.now(UTC)
    tokens = [
        AgentServiceToken(name="reader", token_hash=hash_agent_token(_READ_TOKEN), allowed_project_ids=[proj.id], scopes=["read"]),
        AgentServiceToken(name="writer", token_hash=hash_agent_token(_WRITE_TOKEN), allowed_project_ids=[proj.id], scopes=["read", "write"]),
        AgentServiceToken(name="generator", token_hash=hash_agent_token(_GENERATE_TOKEN), allowed_project_ids=[proj.id], scopes=["read", "write", "generate"]),
        AgentServiceToken(name="revoked", token_hash=hash_agent_token(_REVOKED_TOKEN), allowed_project_ids=[proj.id], scopes=["read", "write", "generate"], revoked_at=now - timedelta(seconds=1)),
        AgentServiceToken(name="expired", token_hash=hash_agent_token(_EXPIRED_TOKEN), allowed_project_ids=[proj.id], scopes=["read"], expires_at=now - timedelta(seconds=1)),
        AgentServiceToken(name="empty", token_hash=hash_agent_token(_EMPTY_SCOPE_TOKEN), allowed_project_ids=[proj.id], scopes=[]),
    ]
    db.add_all(tokens)
    await db.commit()
    return admin_user.id, owner.id, proj.id, proj2.id


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _rpc(client, token, method, params=None, *, query="", req_id=1):
    payload: dict = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        payload["params"] = params
    return await client.post(f"/api/agent/mcp{query}", headers=_headers(token), json=payload)


async def _call(client, token, name, arguments, *, query="", req_id=1):
    return await _rpc(client, token, "tools/call", {"name": name, "arguments": arguments}, query=query, req_id=req_id)


@pytest.fixture
async def agent_env(tmp_path, monkeypatch):
    from app.api.agent import mcp as agent_route
    from app.api.admin import router as admin_router

    enabled_settings = Settings(_env_file=None, printfilm_studio_enabled=True)
    monkeypatch.setattr("app.printfilm_studio.get_settings", lambda: enabled_settings)
    # render_previs 將產物寫入測試暫存目錄，避免污染工作區。
    media_dir = tmp_path / "media"
    media_dir.mkdir()
    monkeypatch.setattr("app.services.storage.project_dir", lambda project_id: media_dir)
    monkeypatch.setattr("app.services.storage.publish_local", lambda dest, sync=True: f"/static/test/{dest.name}")
    agent_route.rate_limiter.reset()

    db_file = tmp_path / "agent_mcp.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}", future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    async with SessionLocal() as db:
        admin_id, owner_id, proj_id, proj2_id = await _seed(db)

    app = FastAPI()
    app.include_router(admin_router, prefix="/api")
    app.include_router(agent_route.router, prefix="/api")

    async def _override_get_db():
        async with SessionLocal() as session:
            yield session

    app.dependency_overrides[get_db] = _override_get_db
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield {
                "client": client,
                "SessionLocal": SessionLocal,
                "admin_id": admin_id,
                "owner_id": owner_id,
                "proj_id": proj_id,
                "proj2_id": proj2_id,
            }
    finally:
        agent_route.rate_limiter.reset()
        await engine.dispose()


async def test_agent_endpoint_rejects_missing_invalid_revoked_expired_tokens(agent_env):
    client = agent_env["client"]

    resp = await client.post("/api/agent/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    assert resp.status_code == 200
    assert resp.json()["error"]["code"] == -32001

    for bad in ["not-a-real-token", _REVOKED_TOKEN, _EXPIRED_TOKEN]:
        resp = await _rpc(client, bad, "initialize", {"protocolVersion": "2025-06-18"})
        assert resp.status_code == 200, bad
        assert resp.json()["error"]["code"] == -32001, (bad, resp.text)


async def test_agent_endpoint_read_scope_and_query_allow_write_is_ignored(agent_env):
    client = agent_env["client"]
    proj_id = agent_env["proj_id"]

    init = await _rpc(client, _READ_TOKEN, "initialize", {"protocolVersion": "2025-06-18"})
    assert init.status_code == 200
    result = init.json()["result"]
    assert result["instructions"]
    assert result["capabilities"]["resources"] == {"listChanged": False}

    tools = await _rpc(client, _READ_TOKEN, "tools/list")
    tool_rows = tools.json()["result"]["tools"]
    # COMMERCIAL-SPRINT-1：18 支既有 + 8 支 Memory/Timeline/Assembly + 3 支 Drama (W296) = 29；
    # PORT-S3 longstory +4、SHUZHIDAOYAN-PORT-20261217 turnaround/identity +6、
    # FP-INT-01 export_preview_board +1（整併基準）= 40。
    assert len(tool_rows) == 42  # 40 + G2 production_compose_video + G3 production_request_first_frame_approval
    for row in tool_rows:
        assert row["outputSchema"]["type"] == "object"
        for hint in ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"):
            assert isinstance(row["annotations"][hint], bool)
    by_name = {row["name"]: row for row in tool_rows}
    assert by_name["discover_models"]["risk_level"] == "READ_ONLY"
    assert by_name["production_dispatch_video"]["risk_level"] == "GENERATE"
    assert by_name["production_upsert_asset"]["risk_level"] == "EDIT"
    # FIX-KNIFE07-001：cancel 為唯一 DESTRUCTIVE 工具，annotations 與 risk_level 必須一致。
    assert by_name["production_cancel_video"]["risk_level"] == "DESTRUCTIVE"
    assert by_name["production_cancel_video"]["annotations"]["destructiveHint"] is True
    # COMMERCIAL-SPRINT-1：新工具風險/唯讀標記精確斷言。
    for _name in ("memory_get_context", "assembly_build_plan"):
        assert by_name[_name]["risk_level"] == "READ_ONLY", _name
        assert by_name[_name]["annotations"]["readOnlyHint"] is True, _name
    for _name in ("memory_upsert_character_bible", "memory_upsert_episode_recap",
                  "memory_upsert_relationship_lock", "timeline_create_cut",
                  "timeline_add_clip", "timeline_pin_cut"):
        assert by_name[_name]["risk_level"] == "EDIT", _name
        assert by_name[_name]["annotations"]["readOnlyHint"] is False, _name
        assert by_name[_name]["annotations"]["destructiveHint"] is False, _name

    status = await _call(client, _READ_TOKEN, "get_production_status", {"project_id": proj_id})
    assert status.status_code == 200
    assert status.json()["result"]["isError"] is False

    upsert_args = {
        "project_id": proj_id,
        "asset_id": "char-agent-1",
        "kind": "character",
        "name": "Agent Hero",
        "media_url": "http://127.0.0.1:8000/static/agent_hero.png",
    }
    # read scope 無 write：即使 query 自述 allow_write=true 也必須拒絕（scope 只來自 token）。
    denied = await _call(client, _READ_TOKEN, "production_upsert_asset", upsert_args, query="?allow_write=true")
    assert denied.status_code == 200
    assert denied.json()["error"]["code"] == -32003
    assert denied.json()["error"]["data"]["code"] == "MCP_WRITE_FORBIDDEN"


async def test_agent_endpoint_write_scope_and_generate_gate(agent_env):
    client = agent_env["client"]
    proj_id = agent_env["proj_id"]

    upsert = await _call(
        client,
        _WRITE_TOKEN,
        "production_upsert_asset",
        {
            "project_id": proj_id,
            "asset_id": "char-agent-2",
            "kind": "character",
            "name": "Write Hero",
            "media_url": "http://127.0.0.1:8000/static/write_hero.png",
        },
    )
    assert upsert.status_code == 200, upsert.text
    assert upsert.json()["result"]["structuredContent"]["asset"]["asset_id"] == "char-agent-2"

    confirm = await _call(client, _WRITE_TOKEN, "production_confirm_asset", {"project_id": proj_id, "asset_id": "char-agent-2"})
    assert confirm.json()["result"]["isError"] is False

    shot = await _call(
        client,
        _WRITE_TOKEN,
        "production_create_shot",
        {
            "project_id": proj_id,
            "shot_id": "shot-agent-1",
            "order": 1,
            "title": "Agent Shot",
            "prompt": "agent shot",
            "asset_ids": ["char-agent-2"],
        },
    )
    assert shot.json()["result"]["isError"] is False

    # write scope 無 generate：生成類工具一律 -32003 MCP_GENERATE_FORBIDDEN。
    previs_denied = await _call(client, _WRITE_TOKEN, "production_render_previs_3d", {"project_id": proj_id, "shot_id": "shot-agent-1"})
    assert previs_denied.status_code == 200
    assert previs_denied.json()["error"]["code"] == -32003
    assert previs_denied.json()["error"]["data"]["code"] == "MCP_GENERATE_FORBIDDEN"

    dispatch_denied = await _call(client, _WRITE_TOKEN, "production_dispatch_video", {"project_id": proj_id, "shot_id": "shot-agent-1"})
    assert dispatch_denied.json()["error"]["data"]["code"] == "MCP_GENERATE_FORBIDDEN"

    # FIX-KNIFE07-001：cancel 同樣要求 generate scope（僅 read+write 必須在 HTTP 200 信封內被拒）。
    cancel_denied = await _call(client, _WRITE_TOKEN, "production_cancel_video", {"project_id": proj_id, "shot_id": "shot-agent-1"})
    assert cancel_denied.status_code == 200
    assert cancel_denied.json()["error"]["code"] == -32003
    assert cancel_denied.json()["error"]["data"]["code"] == "MCP_GENERATE_FORBIDDEN"

    # 具備 generate scope 時通過權限閘門（無進行中任務時由正式服務回業務結果，不得再是權限錯誤）。
    cancel_allowed = await _call(client, _GENERATE_TOKEN, "production_cancel_video", {"project_id": proj_id, "shot_id": "shot-agent-1"})
    assert cancel_allowed.status_code == 200
    body = cancel_allowed.json()
    assert not (body.get("error", {}).get("data", {}).get("code") == "MCP_GENERATE_FORBIDDEN"), body

    # generate scope 通過閘門：缺參數回 -32602 而非權限錯誤。
    dispatch_missing = await _call(client, _GENERATE_TOKEN, "production_dispatch_video", {"project_id": proj_id, "shot_id": "shot-agent-1"})
    assert dispatch_missing.json()["error"]["code"] == -32602
    assert "MISSING_REQUIRED_ARGUMENT" in dispatch_missing.json()["error"]["message"]

    # generate scope 可實際渲染 previs。
    previs = await _call(client, _GENERATE_TOKEN, "production_render_previs_3d", {"project_id": proj_id, "shot_id": "shot-agent-1"})
    assert previs.status_code == 200, previs.text
    assert previs.json()["result"]["isError"] is False
    assert previs.json()["result"]["structuredContent"]["previs"]["size_bytes"] > 500


async def test_agent_endpoint_project_intersection_and_empty_scope(agent_env):
    client = agent_env["client"]

    outside = await _call(client, _READ_TOKEN, "get_production_status", {"project_id": agent_env["proj2_id"]})
    assert outside.status_code == 200
    assert outside.json()["error"]["code"] == -32003
    assert outside.json()["error"]["data"]["code"] == "AGENT_SCOPE_DENIED"

    empty = await _rpc(client, _EMPTY_SCOPE_TOKEN, "tools/list")
    assert empty.status_code == 200
    assert empty.json()["error"]["code"] == -32003
    assert empty.json()["error"]["data"]["code"] == "AGENT_SCOPE_REQUIRED"


async def test_agent_token_is_denied_on_admin_routes(agent_env):
    client = agent_env["client"]

    resp = await _rpc(client, _GENERATE_TOKEN, "initialize", {"protocolVersion": "2025-06-18"})
    assert resp.status_code == 200  # agent 端點本身正常

    admin_resp = await client.post(
        "/api/admin/mcp",
        headers=_headers(_GENERATE_TOKEN),
        json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
    )
    assert admin_resp.status_code in {401, 403}


async def test_agent_endpoint_audit_log_records_decisions_without_plaintext_token(agent_env):
    client = agent_env["client"]
    proj_id = agent_env["proj_id"]

    await _rpc(client, _READ_TOKEN, "initialize", {"protocolVersion": "2025-06-18"})
    await _call(client, _READ_TOKEN, "get_production_status", {"project_id": proj_id})
    await _call(client, _READ_TOKEN, "production_upsert_asset", {"project_id": proj_id})

    async with agent_env["SessionLocal"]() as db:
        rows = list((await db.scalars(select(AgentAuditLog).order_by(AgentAuditLog.id))).all())
        token_rows = list((await db.scalars(select(AgentServiceToken))).all())

    assert rows, "audit rows must be recorded"
    decisions = {row.decision for row in rows}
    assert decisions == {"allow", "deny"}
    for row in rows:
        assert _READ_TOKEN not in str(row.request_summary)
        assert _WRITE_TOKEN not in str(row.request_summary)
    for token_row in token_rows:
        assert len(token_row.token_hash) == 64
        assert token_row.token_hash not in {_READ_TOKEN, _WRITE_TOKEN, _GENERATE_TOKEN}


async def test_agent_endpoint_rate_limit_returns_envelope(agent_env, monkeypatch):
    from app.api.agent import mcp as agent_route

    client = agent_env["client"]
    original = agent_route.rate_limiter
    agent_route.rate_limiter = TokenBucketRateLimiter(capacity=2, refill_rate_per_second=0.000001)
    try:
        first = await _rpc(client, _GENERATE_TOKEN, "initialize", {"protocolVersion": "2025-06-18"}, req_id=1)
        second = await _rpc(client, _GENERATE_TOKEN, "initialize", {"protocolVersion": "2025-06-18"}, req_id=2)
        third = await _rpc(client, _GENERATE_TOKEN, "initialize", {"protocolVersion": "2025-06-18"}, req_id=3)
        assert first.json()["result"]["protocolVersion"] == "2025-06-18"
        assert second.json()["result"]["protocolVersion"] == "2025-06-18"
        assert third.status_code == 200
        assert third.json()["error"]["code"] == -32029
        assert third.json()["error"]["data"]["code"] == "RATE_LIMITED"
    finally:
        agent_route.rate_limiter = original
        agent_route.rate_limiter.reset()


async def test_agent_endpoint_notification_and_resources_catalog(agent_env):
    client = agent_env["client"]

    notify = await client.post(
        "/api/agent/mcp",
        headers=_headers(_READ_TOKEN),
        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
    )
    assert notify.status_code == 202 and notify.content == b""

    # KNIFE-08：resources/list 回 11 支真實 URI、templates 回 2 支模板；prompts 維持空列表。
    listed = await _rpc(client, _READ_TOKEN, "resources/list")
    assert listed.status_code == 200, listed.text
    assert len(listed.json()["result"]["resources"]) == 11

    templates = await _rpc(client, _READ_TOKEN, "resources/templates/list")
    assert templates.status_code == 200, templates.text
    assert len(templates.json()["result"]["resourceTemplates"]) == 2

    prompts = await _rpc(client, _READ_TOKEN, "prompts/list")
    assert prompts.status_code == 200, prompts.text
    assert prompts.json()["result"] == {"prompts": []}
