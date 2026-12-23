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
_DUAL_TOKEN = "agent-dual-token-for-tests-0007"  # 授權 proj 與 proj2（限流隔離測試）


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
        AgentServiceToken(name="dual", token_hash=hash_agent_token(_DUAL_TOKEN), allowed_project_ids=[proj.id, proj2.id], scopes=["read"]),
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
    # FP180-S2 計數同步（MCP_DEFERRED §3）：42 基線（1631d2d 實測綠）＋ preprod_plan/
    # preprod_commit +2（A7 重進；宿主 _project_data 已實作＋confirm gate）= 44。
    assert len(tool_rows) == 44  # 42 (G2+G3) + FP180-S2 preprod_plan/preprod_commit +2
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


# ==================== FP180-S2：A7 preprod MCP 重進（MCP_DEFERRED §2/§4；lease f19-l9y4z70t） ====================

async def test_s2_preprod_tools_registered_and_no_approve_entry(agent_env):
    """工具清單審計：preprod_plan（READ_ONLY/readOnlyHint）與 preprod_commit（EDIT）
    已註冊、計數=44；清單不含任何 approve 核准類工具；唯一名稱含「approval」的
    production_request_first_frame_approval 其 decision enum 僅 ["rejected"]
    （結構上不能核准——描述明載 can NEVER approve；核准只由人類 UI 完成，S1 另案）。"""
    client = agent_env["client"]
    tools = await _rpc(client, _READ_TOKEN, "tools/list")
    rows = tools.json()["result"]["tools"]
    assert len(rows) == 44  # 42 基線 + FP180-S2 preprod_plan/preprod_commit +2
    by_name = {r["name"]: r for r in rows}
    assert by_name["preprod_plan"]["risk_level"] == "READ_ONLY"
    assert by_name["preprod_plan"]["annotations"]["readOnlyHint"] is True
    assert by_name["preprod_commit"]["risk_level"] == "EDIT"
    assert by_name["preprod_commit"]["annotations"]["readOnlyHint"] is False
    approve_like = [n for n in by_name if n.startswith("approve")]
    assert approve_like == [], f"MCP must not expose approve tools: {approve_like}"
    approval_row = by_name["production_request_first_frame_approval"]
    assert approval_row["inputSchema"]["properties"]["decision"]["enum"] == ["rejected"]


async def test_s2_preprod_commit_confirm_strict_rejections(agent_env):
    """confirm 嚴格 True（MCP_DEFERRED §2.2）：缺 confirm → MISSING_REQUIRED_ARGUMENT；
    False/"true"/1/"yes"/None/0/""/"True"/2 → CONFIRM_REQUIRED 全拒。
    confirm=True（嚴格布林）放行 gate——後續錯誤來自 plan 驗證而非 confirm。"""
    client = agent_env["client"]
    proj_id = agent_env["proj_id"]

    r = await _call(client, _WRITE_TOKEN, "preprod_commit",
                    {"project_id": proj_id, "plan": {"episode": {}}})
    assert r.json()["error"]["code"] == -32602
    assert "MISSING_REQUIRED_ARGUMENT" in r.text and "confirm" in r.text

    # None：平台通用 required 驗證器（call_tool）對所有 required 欄位「None≡缺失」→
    # MISSING_REQUIRED_ARGUMENT（早於本 gate；两码同为 -32602 fail-closed 拒绝，
    # None 绝不放行这一安全性质成立；gate 内不可達的 None 分支已於 FP180-S2-FIX1 刪除）。
    rn = await _call(client, _WRITE_TOKEN, "preprod_commit",
                     {"project_id": proj_id, "plan": {"episode": {}}, "confirm": None})
    assert rn.json()["error"]["code"] == -32602
    assert "MISSING_REQUIRED_ARGUMENT" in rn.text or "CONFIRM_REQUIRED" in rn.text, rn.text

    for bad in (False, "true", 1, "yes", 0, "", "True", 2):
        rr = await _call(client, _WRITE_TOKEN, "preprod_commit",
                         {"project_id": proj_id, "plan": {"episode": {}}, "confirm": bad})
        assert rr.json()["error"]["code"] == -32602, bad
        assert "CONFIRM_REQUIRED" in rr.text, (bad, rr.text)

    # 嚴格 True 通過 gate：{"episode": {}} 非合法 plan → service 驗證錯誤（非 confirm 碼）
    gate_pass = await _call(client, _WRITE_TOKEN, "preprod_commit",
                            {"project_id": proj_id, "plan": {"episode": {}}, "confirm": True})
    assert "CONFIRM_REQUIRED" not in gate_pass.text
    assert "MISSING_REQUIRED_ARGUMENT: confirm" not in gate_pass.text


async def test_s2_preprod_plan_no_db_write_and_rate_limit(agent_env, monkeypatch):
    """plan 階段一（§2.1）：不寫庫（write 服務spy——被呼叫即測試紅，钉死 MU4）；
    ok/gap 穿透（gap_sec 不靜默截斷）；同源參數轉派；per-project 限流（§4.1，
    capacity 3）：窗口內第 4 次呼叫拒 PREPROD_PLAN_RATE_LIMITED。"""
    from app.api.agent import mcp as agent_route
    from app.models_drama import DramaScript
    from sqlalchemy import func, select as sa_select

    calls = []

    async def fake_plan(idea, fmt, target):
        calls.append((idea, fmt, target))
        if len(calls) == 1:
            return {"status": "ok", "plan": {"title": "t"}}
        return {"status": "gap", "gap_sec": 42}

    async def forbidden_write(*a, **kw):
        raise AssertionError("preprod_plan must NOT write to DB")

    monkeypatch.setattr("app.printfilm_studio.production_routes._plan_with_default_llm", fake_plan)
    monkeypatch.setattr("app.services.idea_to_preprod.write_plan_to_project_async", forbidden_write)
    agent_route.reset_preprod_plan_rate_limiter()
    try:
        client = agent_env["client"]
        proj_id = agent_env["proj_id"]
        args = {"project_id": proj_id, "idea": "一個一句構想", "format": "short_drama",
                "target_total_sec": 181}
        r1 = await _call(client, _READ_TOKEN, "preprod_plan", args)
        assert r1.json()["result"]["isError"] is False, r1.text
        assert r1.json()["result"]["structuredContent"]["status"] == "ok"
        r2 = await _call(client, _READ_TOKEN, "preprod_plan", args)
        sc2 = r2.json()["result"]["structuredContent"]
        assert sc2["status"] == "gap" and sc2["gap_sec"] == 42  # gap 穿透
        assert calls[0] == ("一個一句構想", "short_drama", 181)  # 同源參數轉派
        # 不寫庫实证：該專案 DramaScript 為零
        async with agent_env["SessionLocal"]() as db:
            n = await db.scalar(
                sa_select(func.count()).select_from(DramaScript)
                .where(DramaScript.project_id == proj_id))
        assert n == 0
        # 限流：capacity 3 → 第 3 次仍准（耗盡桶）、第 4 次拒绝
        r3 = await _call(client, _READ_TOKEN, "preprod_plan", args)
        assert r3.json()["result"]["isError"] is False, r3.text
        r4 = await _call(client, _READ_TOKEN, "preprod_plan", args)
        assert r4.json()["error"]["code"] == -32602
        assert "PREPROD_PLAN_RATE_LIMITED" in r4.text
    finally:
        agent_route.reset_preprod_plan_rate_limiter()


async def test_s2_preprod_commit_maps_service_errors(agent_env, monkeypatch):
    """commit 階段二分支映射：IdeaToPreprodError(PREPROD_PLAN_ALREADY_EXISTS) → 同名
    穩定 CODE（冪等語意穿透，MCP 信封 -32602）；IntegrityError → PREPROD_CONFLICT＋
    rollback（REST 409 同語意，§4.2）。service 真實寫入語意由 A5 test_idea_to_preprod
    涵蓋（分層：本測試钉 MCP 分支的映射/gate/回滾，不重複 service e2e）。"""
    from app.services import idea_to_preprod as i2p
    from app.services.idea_to_preprod import IdeaToPreprodError
    from sqlalchemy.exc import IntegrityError

    calls = []

    async def fake_write(project, plan, *, session, episode_name="", source=""):
        calls.append({"episode_name": episode_name, "source": source})
        if len(calls) == 1:
            raise IdeaToPreprodError("PREPROD_PLAN_ALREADY_EXISTS", "already committed")
        raise IntegrityError("INSERT INTO drama_scripts ...", {}, Exception("UNIQUE constraint"))

    monkeypatch.setattr(i2p, "write_plan_to_project_async", fake_write)
    client = agent_env["client"]
    proj_id = agent_env["proj_id"]
    base = {"project_id": proj_id, "plan": {"episode": {}}, "confirm": True}

    r1 = await _call(client, _WRITE_TOKEN, "preprod_commit", base)
    assert r1.json()["error"]["code"] == -32602
    assert "PREPROD_PLAN_ALREADY_EXISTS" in r1.text  # 冪等：二次 commit 語意穿透
    r2 = await _call(client, _WRITE_TOKEN, "preprod_commit", base)
    assert r2.json()["error"]["code"] == -32602
    assert "PREPROD_CONFLICT" in r2.text  # 並發衝突 → REST 409 同語意
    assert calls[0]["source"] == "mcp:preprod_commit"
    # rollback 实证：衝突後 DB 仍可用（專案列完好，無殘留壞交易）
    from app.models_drama import DramaProject
    async with agent_env["SessionLocal"]() as db:
        assert await db.get(DramaProject, proj_id) is not None


async def test_s2_preprod_plan_validation_before_rate_limit_and_default_target(agent_env, monkeypatch):
    """FIX1 入口驗證（先於限流）：無效 idea/format/target 皆 -32602 且不呼叫 LLM
    （不扣限流額度）；缺 target 時預設 181（MIN_TOTAL_SEC）。"""
    from app.api.agent import mcp as agent_route

    calls = []

    async def fake_plan(idea, fmt, target):
        calls.append((idea, fmt, target))
        return {"status": "ok", "plan": {"title": "t"}}

    monkeypatch.setattr("app.printfilm_studio.production_routes._plan_with_default_llm", fake_plan)
    agent_route.reset_preprod_plan_rate_limiter()
    try:
        client = agent_env["client"]
        proj_id = agent_env["proj_id"]
        base = {"project_id": proj_id, "idea": "構想", "format": "short_drama"}
        bad_cases = [
            ({"idea": "x" * 4001}, "INVALID_IDEA"),
            ({"idea": ""}, "INVALID_IDEA"),
            ({"idea": "   "}, "INVALID_IDEA"),
            ({"format": "not_a_format"}, "FORMAT_UNSUPPORTED"),
            ({"target_total_sec": 180}, "TARGET_OUT_OF_RANGE"),
            ({"target_total_sec": 86401}, "TARGET_OUT_OF_RANGE"),
            ({"target_total_sec": "181"}, "TARGET_OUT_OF_RANGE"),
            ({"target_total_sec": True}, "TARGET_OUT_OF_RANGE"),
        ]
        for overrides, code in bad_cases:
            args = {**base, **overrides}
            r = await _call(client, _READ_TOKEN, "preprod_plan", args)
            assert r.json()["error"]["code"] == -32602, (overrides, r.text)
            assert code in r.text, (overrides, r.text)
        assert calls == [], "無效輸入不得呼叫 LLM"
        # capacity 3：驗證失敗未扣額度 → 3 次有效（缺 target）呼叫全過且皆預設 181
        for _ in range(3):
            r = await _call(client, _READ_TOKEN, "preprod_plan", base)
            assert r.json()["result"]["isError"] is False, r.text
        assert calls == [("構想", "short_drama", 181)] * 3
    finally:
        agent_route.reset_preprod_plan_rate_limiter()


async def test_s2_preprod_plan_null_target_treated_as_omitted(agent_env, monkeypatch):
    """Explicit target_total_sec=null (None) is treated as omitted: default 181."""
    from app.api.agent import mcp as agent_route

    calls = []

    async def fake_plan(idea, fmt, target):
        calls.append((idea, fmt, target))
        return {"status": "ok", "plan": {"title": "t"}}

    monkeypatch.setattr("app.printfilm_studio.production_routes._plan_with_default_llm", fake_plan)
    agent_route.reset_preprod_plan_rate_limiter()
    try:
        client = agent_env["client"]
        proj_id = agent_env["proj_id"]
        args = {"project_id": proj_id, "idea": "構想", "format": "short_drama",
                "target_total_sec": None}
        r = await _call(client, _READ_TOKEN, "preprod_plan", args)
        assert "result" in r.json(), r.text
        assert r.json()["result"]["isError"] is False, r.text
        assert calls == [("構想", "short_drama", 181)], calls
    finally:
        agent_route.reset_preprod_plan_rate_limiter()


async def test_s2_preprod_plan_rate_limit_isolated_per_project(agent_env, monkeypatch):
    """FIX1 限流 per-project 隔離：proj 耗盡（capacity 3）後 proj2 仍可用。"""
    from app.api.agent import mcp as agent_route

    async def fake_plan(idea, fmt, target):
        return {"status": "ok", "plan": {"title": "t"}}

    monkeypatch.setattr("app.printfilm_studio.production_routes._plan_with_default_llm", fake_plan)
    agent_route.reset_preprod_plan_rate_limiter()
    try:
        client = agent_env["client"]
        for _ in range(3):
            r = await _call(client, _DUAL_TOKEN, "preprod_plan",
                            {"project_id": agent_env["proj_id"], "idea": "構想", "format": "short_drama"})
            assert r.json()["result"]["isError"] is False, r.text
        r = await _call(client, _DUAL_TOKEN, "preprod_plan",
                        {"project_id": agent_env["proj_id"], "idea": "構想", "format": "short_drama"})
        assert "PREPROD_PLAN_RATE_LIMITED" in r.text
        r2 = await _call(client, _DUAL_TOKEN, "preprod_plan",
                         {"project_id": agent_env["proj2_id"], "idea": "構想", "format": "short_drama"})
        assert r2.json()["result"]["isError"] is False, r2.text
    finally:
        agent_route.reset_preprod_plan_rate_limiter()


async def test_s2_preprod_commit_rollback_called_and_session_usable(agent_env, monkeypatch):
    """FIX1：preprod_commit IntegrityError → commit-local rollback＋外層 ValueError
    handler rollback 計 2 次（Q6 刪 commit-local rollback 時僅剩 1 次）＋PREPROD_CONFLICT；
    隨後第二次 commit 成功且 episode_name 預設「第 1 集」。"""
    from sqlalchemy.ext.asyncio import AsyncSession
    from sqlalchemy.exc import IntegrityError
    from app.services import idea_to_preprod as i2p

    rollbacks = []
    rollback_exc_types = []
    orig_rollback = AsyncSession.rollback

    import sys as _sys

    async def counting_rollback(self, *a, **kw):
        rollback_exc_types.append(_sys.exc_info()[1])
        rollbacks.append(1)
        return await orig_rollback(self, *a, **kw)

    class _FakeScript:
        id = 7

    calls = []

    async def fake_write(project, plan, *, session, episode_name="", source=""):
        calls.append(episode_name)
        if len(calls) == 1:
            raise IntegrityError("INSERT INTO drama_scripts ...", {}, Exception("UNIQUE constraint"))
        return {"script": _FakeScript(), "total_sec": 181}

    monkeypatch.setattr(AsyncSession, "rollback", counting_rollback)
    monkeypatch.setattr(i2p, "write_plan_to_project_async", fake_write)
    client = agent_env["client"]
    base = {"project_id": agent_env["proj_id"], "plan": {"episode": {}}, "confirm": True}
    r1 = await _call(client, _WRITE_TOKEN, "preprod_commit", base)
    assert r1.json()["error"]["code"] == -32602 and "PREPROD_CONFLICT" in r1.text, r1.text
    assert len(rollbacks) >= 2, "IntegrityError 後 commit-local rollback＋外層 handler rollback 各一次"
    from sqlalchemy.exc import IntegrityError as _IntegrityError
    assert isinstance(rollback_exc_types[0], _IntegrityError), (
        f"first rollback must run under IntegrityError, got {rollback_exc_types[0]!r}"
    )
    r2 = await _call(client, _WRITE_TOKEN, "preprod_commit", base)
    assert r2.json()["result"]["isError"] is False, r2.text
    assert r2.json()["result"]["structuredContent"]["script_id"] == 7
    assert calls == ["第 1 集", "第 1 集"]


async def test_s2_preprod_commit_scope_and_read_denied(agent_env):
    """FIX1：read token 對 mutating preprod_commit → MCP_WRITE_FORBIDDEN；
    token 僅授權 proj 對 proj2 的 commit → AGENT_SCOPE_DENIED。"""
    client = agent_env["client"]
    proj_id = agent_env["proj_id"]
    base = {"project_id": proj_id, "plan": {"episode": {}}, "confirm": True}
    r = await _call(client, _READ_TOKEN, "preprod_commit", base)
    assert r.json()["error"]["code"] == -32003
    assert r.json()["error"]["data"]["code"] == "MCP_WRITE_FORBIDDEN"
    r2 = await _call(client, _WRITE_TOKEN, "preprod_commit",
                     {"project_id": agent_env["proj2_id"], "plan": {"episode": {}}, "confirm": True})
    assert r2.json()["error"]["code"] == -32003
    assert r2.json()["error"]["data"]["code"] == "AGENT_SCOPE_DENIED"


async def test_s2_other_tool_integrity_error_not_preprod_conflict(agent_env, monkeypatch):
    """FIX1：非 preprod_commit 工具的 IntegrityError 不得映射 PREPROD_CONFLICT
    （逸出 → 端點 -32603）。"""
    from app.services import timeline_v3 as tl
    from sqlalchemy.exc import IntegrityError

    async def boom(*a, **kw):
        raise IntegrityError("INSERT INTO timeline_cuts ...", {}, Exception("UNIQUE constraint"))

    monkeypatch.setattr(tl, "create_timeline_cut", boom)
    r = await _call(agent_env["client"], _WRITE_TOKEN, "timeline_create_cut",
                    {"project_id": agent_env["proj_id"], "name": "cut1"})
    assert r.json()["error"]["code"] == -32603, r.text
    assert "PREPROD_CONFLICT" not in r.text


async def test_s2_preprod_commit_project_not_found(agent_env):
    """FIX1（Q4）：token 授權了不存在的專案 → preprod_commit → -32002 PROJECT_NOT_FOUND。"""
    from app.services import agent_token_admin as admin

    async with agent_env["SessionLocal"]() as db:
        issued = await admin.issue_agent_token(db, "ghost", ["read", "write"], [999999])
        await db.commit()
        ghost_token = issued.plaintext
    r = await _call(agent_env["client"], ghost_token, "preprod_commit",
                    {"project_id": 999999, "plan": {"episode": {}}, "confirm": True})
    assert r.json()["error"]["code"] == -32002, r.text
    assert "PROJECT_NOT_FOUND" in r.text
