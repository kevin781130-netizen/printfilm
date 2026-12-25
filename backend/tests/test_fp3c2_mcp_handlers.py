"""FP3-C2：MCP 四工具 handler（_project_data 分支）經 tools/call 完整路徑測試。

MCP 永遠不能核准：approve/token 簽發只在人類 REST 路徑（本測試以 service
直接核准模擬人類）；handler 只 request/status/入列 pending。allow_generate
取自 token context（_build_agent_mcp_server 參數），絕不讀 args。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.models_agent_mcp  # noqa: F401
import app.models_confirmation_card  # noqa: F401
import app.models_generation_schedule  # noqa: F401
import app.models_printfilm_studio  # noqa: F401
from app.api.agent.mcp import _build_agent_mcp_server
from app.config import Settings
from app.database import Base, get_db
from app.models import User
from app.models_agent_mcp import AgentServiceToken
from app.models_confirmation_card import ConfirmationCard
from app.models_drama import DramaProject
from app.models_generation_schedule import GenerationSchedule
from app.printfilm_studio.mcp_server import McpAuthContext
from app.services import confirmation_card as cc
from app.services.agent_mcp_auth import hash_agent_token
from app.services.auth import hash_password

T0 = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)
SCHEDULE = {
    "shot_ids": [1, 2, 3], "plan_ref": "plan-9",
    "shots": [{"duration": 100}, {"duration": 90}, {"duration": 1}],  # 191 >= 181
}


@pytest.fixture(autouse=True)
def _inject_fixed_now(monkeypatch):
    """整合修正：handler 路徑的預設 now 注入固定 T0。

    FP3-C2 測試以寫死 T0=2026-12-25 12:00 UTC 建立卡/token，token 過期後
    （實際 now > T0+有效期）handler 路徑的 consume 會誤判過期；注入固定 now
    使測試與 T0 一致。僅測試檔，最小 diff。
    """
    import app.services.confirmation_card as _cc
    import app.services.generation_schedule as _gs

    for _mod in (_cc, _gs):
        _orig = _mod._resolve_now

        def _resolve(now=None, _orig=_orig):
            return T0 if now is None else _orig(now)

        monkeypatch.setattr(_mod, "_resolve_now", _resolve)


@pytest.fixture()
async def session_factory(tmp_path):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{(tmp_path / 'fp3c2.db').as_posix()}",
        connect_args={"timeout": 30},
    )
    async with engine.begin() as conn:
        await conn.run_sync(
            lambda sync: Base.metadata.create_all(
                sync, tables=[ConfirmationCard.__table__, GenerationSchedule.__table__]
            )
        )
    Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    yield Session
    await engine.dispose()


async def _rpc(Session, name, args, *, allow_write=True, allow_generate=None,
               projects=frozenset({101})):
    auth = McpAuthContext(principal_id="fp3c2", allowed_project_ids=projects,
                          allow_write=allow_write, allow_generate=allow_generate)
    db = Session()
    try:
        server = _build_agent_mcp_server(db, projects, actor_id=7,
                                         allow_generate=allow_generate)
        return await server.handle_jsonrpc(
            auth, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                   "params": {"name": name, "arguments": args}})
    finally:
        await db.close()


async def _human_issue_token(Session, schedule=None, project_id=101):
    """人類核准路徑（模擬 FP3-D REST）：request + approve，回 approval_token。"""
    schedule = dict(schedule or SCHEDULE)
    async with Session() as db:
        card = await cc.request_card(db, project_id=project_id,
                                     operation="generation_schedule",
                                     payload=schedule, now=T0)
    async with Session() as db:
        approved = await cc.approve_card(
            db, project_id=project_id, card_id=card["card_id"], approver_id="human-1",
            approver_role="human", now=T0 + timedelta(seconds=1))
    return card, approved["approval_token"]


def _ok(resp):
    assert "error" not in resp, resp
    return resp["result"]["structuredContent"]


def _err(resp):
    assert "error" in resp, resp
    return resp["error"]


# ============================ confirm_card_request / status ============================

async def test_request_creates_pending_via_tools_call(session_factory):
    resp = await _rpc(session_factory, "confirm_card_request",
                      {"project_id": 101, "operation": "generation_schedule",
                       "payload": {"shot_ids": [1]}})
    out = _ok(resp)
    assert out["status"] == "pending" and out["project_id"] == 101
    assert "approval_token" not in out  # MCP 永遠不簽發 token


async def test_request_bad_operation_and_no_write_scope(session_factory):
    err = _err(await _rpc(session_factory, "confirm_card_request",
                          {"project_id": 101, "operation": "dispatch_video",
                           "payload": {"x": 1}}))
    assert err["code"] == -32602 and "INVALID_OPERATION" in err["message"]
    err = _err(await _rpc(session_factory, "confirm_card_request",
                          {"project_id": 101, "operation": "generation_schedule",
                           "payload": {"x": 1}}, allow_write=False))
    assert err["code"] == -32003


async def test_status_cross_project_same_shape_as_unknown(session_factory):
    card = _ok(await _rpc(session_factory, "confirm_card_request",
                          {"project_id": 101, "operation": "generation_schedule",
                           "payload": {"shot_ids": [1]}}))
    known = _ok(await _rpc(session_factory, "confirm_card_status",
                           {"project_id": 101, "card_id": card["card_id"]}))
    assert known["status"] == "pending" and known["payload_hash"] == card["payload_hash"]
    unknown = _ok(await _rpc(session_factory, "confirm_card_status",
                             {"project_id": 101, "card_id": "no-such-id"}))
    # 跨專案（token 範圍外）由 require_project 擋下，不洩他專案卡資訊
    err = _err(await _rpc(session_factory, "confirm_card_status",
                          {"project_id": 101, "card_id": card["card_id"]},
                          projects=frozenset({202})))
    assert err["code"] == -32003
    assert unknown["status"] == "pending" and unknown["payload_hash"] is None


# ============================ generation_schedule_create ============================

async def test_create_enqueues_pending_with_generate_scope(session_factory):
    _, token = await _human_issue_token(session_factory)
    out = _ok(await _rpc(session_factory, "generation_schedule_create",
                         {"project_id": 101, "schedule": dict(SCHEDULE),
                          "approval_token": token, "confirm": True},
                         allow_write=True, allow_generate=True))
    assert out["status"] == "pending" and out["replayed"] is False
    listed = _ok(await _rpc(session_factory, "generation_schedule_list",
                            {"project_id": 101}, allow_write=False))
    assert listed["count"] == 1 and listed["schedules"][0]["status"] == "pending"
    assert _ok(await _rpc(session_factory, "generation_schedule_list",
                          {"project_id": 101, "status": "pending"}))["count"] == 1
    err = _err(await _rpc(session_factory, "generation_schedule_list",
                          {"project_id": 101, "status": "bogus"}))
    assert err["code"] == -32602 and "INVALID_STATUS" in err["message"]


@pytest.mark.parametrize("allow_generate", [None, False, 1, "true"])
async def test_create_requires_explicit_generate_scope(session_factory, allow_generate):
    _, token = await _human_issue_token(session_factory)
    resp = await _rpc(session_factory, "generation_schedule_create",
                      {"project_id": 101, "schedule": dict(SCHEDULE),
                       "approval_token": token, "confirm": True},
                      allow_write=True, allow_generate=allow_generate)
    err = _err(resp)
    # False 由 server 閘門 -32003；None/1/"true" 由 handler require_generate_scope -32602
    assert err["code"] in (-32003, -32602), resp
    assert "GENERATE" in err["message"] or "GENERATE_SCOPE_REQUIRED" in err["message"]


async def test_create_rejects_unapproved_and_tampered_and_replay(session_factory):
    # 未核准：pending 卡從未 approve → 任意 token 必拒
    err = _err(await _rpc(session_factory, "generation_schedule_create",
                          {"project_id": 101, "schedule": dict(SCHEDULE),
                           "approval_token": "never-issued", "confirm": True},
                          allow_write=True, allow_generate=True))
    assert err["code"] == -32602 and "APPROVAL_TOKEN_INVALID" in err["message"]
    # 參數竄改一欄
    _, token = await _human_issue_token(session_factory)
    err = _err(await _rpc(session_factory, "generation_schedule_create",
                          {"project_id": 101, "schedule": dict(SCHEDULE, plan_ref="plan-X"),
                           "approval_token": token, "confirm": True},
                          allow_write=True, allow_generate=True))
    assert "APPROVAL_TOKEN_INVALID" in err["message"]
    # 正常入列後同 token 重放回 replayed，不重複入列
    out = _ok(await _rpc(session_factory, "generation_schedule_create",
                         {"project_id": 101, "schedule": dict(SCHEDULE),
                          "approval_token": token, "confirm": True},
                         allow_write=True, allow_generate=True))
    again = _ok(await _rpc(session_factory, "generation_schedule_create",
                           {"project_id": 101, "schedule": dict(SCHEDULE),
                            "approval_token": token, "confirm": True},
                           allow_write=True, allow_generate=True))
    assert out["replayed"] is False and again["replayed"] is True
    listed = _ok(await _rpc(session_factory, "generation_schedule_list", {"project_id": 101}))
    assert listed["count"] == 1


async def test_create_ignores_sneaked_approver_and_now_args(session_factory):
    # args 夾帶 approver_role/now/approver_id：additionalProperties=false 應先拒
    _, token = await _human_issue_token(session_factory)
    for extra in ({"approver_role": "human"}, {"now": "2026-12-25T12:00:00Z"},
                  {"approver_id": "attacker"}):
        err = _err(await _rpc(session_factory, "generation_schedule_create",
                              {"project_id": 101, "schedule": dict(SCHEDULE),
                               "approval_token": token, "confirm": True, **extra},
                              allow_write=True, allow_generate=True))
        assert err["code"] == -32602 and "UNKNOWN_ARGUMENT" in err["message"]


async def test_expired_token_rejected_via_tools_call(session_factory):
    # 核准後超過卡片有效期：直接以過期 now 呼叫 service 模擬（handler 不接受 now 參數，
    # 故以手動 consume 過期路徑驗證 service 層；handler 層 token 檢查由竄改測試覆蓋）
    card, token = await _human_issue_token(session_factory)
    async with session_factory() as db:
        with pytest.raises(cc.ConfirmationCardError) as exc:
            await cc.consume_approval(db, project_id=101, token=token,
                                      payload=dict(SCHEDULE),
                                      now=T0 + timedelta(seconds=3601))
    assert exc.value.code == "APPROVAL_TOKEN_EXPIRED"


async def test_error_does_not_leak_db_internals(session_factory):
    # 畸形 schedule（shots 非列表）→ 穩定錯誤碼，不含路徑/SQL 字樣
    _, token = await _human_issue_token(session_factory)
    err = _err(await _rpc(session_factory, "generation_schedule_create",
                          {"project_id": 101, "schedule": {"shots": "bad"},
                           "approval_token": token, "confirm": True},
                          allow_write=True, allow_generate=True))
    assert err["code"] == -32602 and "INVALID_PAYLOAD" in err["message"]
    assert "aiosqlite" not in err["message"] and "sqlite" not in err["message"].lower()


async def test_list_cross_project_empty(session_factory):
    _, token = await _human_issue_token(session_factory)
    _ok(await _rpc(session_factory, "generation_schedule_create",
                   {"project_id": 101, "schedule": dict(SCHEDULE),
                    "approval_token": token, "confirm": True},
                   allow_write=True, allow_generate=True))
    out = _ok(await _rpc(session_factory, "generation_schedule_list",
                         {"project_id": 202}, projects=frozenset({202})))
    assert out["count"] == 0 and out["schedules"] == []


# ============================ FP3-C2 R2：多專案綁定（P2-1） ============================

async def test_multi_project_status_binds_calling_pid(session_factory):
    both = frozenset({101, 202})
    card101 = _ok(await _rpc(session_factory, "confirm_card_request",
                             {"project_id": 101, "operation": "generation_schedule",
                              "payload": {"shot_ids": [1]}}, projects=both))
    card202 = _ok(await _rpc(session_factory, "confirm_card_request",
                             {"project_id": 202, "operation": "generation_schedule",
                              "payload": {"shot_ids": [2]}}, projects=both))
    # 以另一專案查對方卡：必須回未知同形，不得讀到他專案卡的雜湊/操作。
    cross = _ok(await _rpc(session_factory, "confirm_card_status",
                           {"project_id": 202, "card_id": card101["card_id"]},
                           projects=both))
    assert cross["project_id"] == 202 and cross["payload_hash"] is None
    assert cross["operation"] is None and cross["status"] == "pending"
    cross2 = _ok(await _rpc(session_factory, "confirm_card_status",
                            {"project_id": 101, "card_id": card202["card_id"]},
                            projects=both))
    assert cross2["project_id"] == 101 and cross2["payload_hash"] is None
    # 本專案仍可查到自己。
    own = _ok(await _rpc(session_factory, "confirm_card_status",
                         {"project_id": 101, "card_id": card101["card_id"]},
                         projects=both))
    assert own["payload_hash"] == card101["payload_hash"]


async def test_multi_project_request_binds_calling_pid(session_factory):
    both = frozenset({101, 202})
    out = _ok(await _rpc(session_factory, "confirm_card_request",
                         {"project_id": 202, "operation": "generation_schedule",
                          "payload": {"shot_ids": [2]}}, projects=both))
    assert out["project_id"] == 202
    async with session_factory() as db:
        row = await db.get(ConfirmationCard, out["card_id"])
    assert row is not None and row.project_id == 202
    # 202 可查、101 只能看到未知同形。
    assert _ok(await _rpc(session_factory, "confirm_card_status",
                          {"project_id": 202, "card_id": out["card_id"]},
                          projects=both))["payload_hash"] == out["payload_hash"]
    assert _ok(await _rpc(session_factory, "confirm_card_status",
                          {"project_id": 101, "card_id": out["card_id"]},
                          projects=both))["payload_hash"] is None


async def test_multi_project_create_binds_calling_pid(session_factory):
    both = frozenset({101, 202})
    _, token101 = await _human_issue_token(session_factory, project_id=101)
    _, token202 = await _human_issue_token(session_factory, project_id=202)
    # 101 的 token 以 202 呼叫必須拒（token 綁專案），不得寫入 101 或 202。
    err = _err(await _rpc(session_factory, "generation_schedule_create",
                           {"project_id": 202, "schedule": dict(SCHEDULE),
                            "approval_token": token101, "confirm": True},
                           projects=both, allow_write=True, allow_generate=True))
    assert err["code"] == -32602 and "APPROVAL" in err["message"]
    # 202 的 token 以 202 呼叫成功，且只落在 202。
    out = _ok(await _rpc(session_factory, "generation_schedule_create",
                          {"project_id": 202, "schedule": dict(SCHEDULE),
                           "approval_token": token202, "confirm": True},
                          projects=both, allow_write=True, allow_generate=True))
    assert out["project_id"] == 202 and out["status"] == "pending"
    assert _ok(await _rpc(session_factory, "generation_schedule_list",
                          {"project_id": 101}, projects=both))["count"] == 0
    assert _ok(await _rpc(session_factory, "generation_schedule_list",
                          {"project_id": 202}, projects=both))["count"] == 1


async def test_sqlalchemy_error_is_generic_and_rolls_back(session_factory, monkeypatch):
    secret = "password=secret host=db.internal"

    async def _boom(db, **kwargs):
        raise SQLAlchemyError(secret)

    monkeypatch.setattr("app.services.confirmation_card.get_card_status", _boom)
    orig_rollback = AsyncSession.rollback
    calls = {"n": 0}

    async def _counting(self, *args, **kwargs):
        calls["n"] += 1
        return await orig_rollback(self, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, "rollback", _counting)
    err = _err(await _rpc(session_factory, "confirm_card_status",
                          {"project_id": 101, "card_id": "any-id"}))
    assert err["code"] == -32602 and "INTERNAL_ERROR" in err["message"]
    assert secret not in err["message"] and "password=" not in err["message"]
    # SQL 分支 rollback + 外層 ValueError rollback 至少兩次（H7 摘除內層者只有一次）。
    assert calls["n"] >= 2, calls


async def test_builder_without_allow_generate_rejects_create(session_factory):
    _, token = await _human_issue_token(session_factory)
    auth = McpAuthContext(principal_id="fp3c2-r2", allowed_project_ids=frozenset({101}),
                          allow_write=True, allow_generate=None)
    db = session_factory()
    try:
        server = _build_agent_mcp_server(db, frozenset({101}), actor_id=7)  # 不傳 allow_generate
        resp = await server.handle_jsonrpc(
            auth, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                   "params": {"name": "generation_schedule_create",
                              "arguments": {"project_id": 101, "schedule": dict(SCHEDULE),
                                            "approval_token": token, "confirm": True}}})
    finally:
        await db.close()
    err = _err(resp)
    assert err["code"] in (-32003, -32602) and "GENERATE" in err["message"]


async def test_request_idempotency_key_replay_via_mcp(session_factory):
    args = {"project_id": 101, "operation": "generation_schedule",
            "payload": {"shot_ids": [1]}, "idempotency_key": "fp3c2-key-1"}
    first = _ok(await _rpc(session_factory, "confirm_card_request", args))
    second = _ok(await _rpc(session_factory, "confirm_card_request", dict(args)))
    assert first["replayed"] is False and second["replayed"] is True
    assert second["card_id"] == first["card_id"]
    err = _err(await _rpc(session_factory, "confirm_card_request",
                          {**args, "payload": {"shot_ids": [2]}}))
    assert err["code"] == -32602 and "IDEMPOTENCY_KEY_REUSED" in err["message"]


# ============================ FP3-C2 R2：端點層真實 token（P2-2） ============================

_FP3C2_WRITE_TOKEN = "fp3c2-r2-write-only-token-0001"
_FP3C2_GENERATE_TOKEN = "fp3c2-r2-generate-token-0002"


@pytest.fixture
async def fp3c2_endpoint_env(tmp_path, monkeypatch):
    from app.api.agent import mcp as agent_route
    import app.models_team_billing  # noqa: F401
    import app.models_team_locks  # noqa: F401
    import app.models_teams  # noqa: F401

    enabled = Settings(_env_file=None, printfilm_studio_enabled=True)
    monkeypatch.setattr("app.printfilm_studio.get_settings", lambda: enabled)
    agent_route.rate_limiter.reset()
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{(tmp_path / 'fp3c2_ep.db').as_posix()}", future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    async with SessionLocal() as db:
        owner = User(email="fp3c2-r2-owner@example.com",
                     hashed_password=hash_password("OwnerPass123!"), role="user")
        db.add(owner)
        await db.flush()
        proj = DramaProject(user_id=owner.id, title="FP3C2 R2 Project")
        db.add(proj)
        await db.flush()
        db.add_all([
            AgentServiceToken(name="writer-only", token_hash=hash_agent_token(_FP3C2_WRITE_TOKEN),
                              allowed_project_ids=[proj.id], scopes=["write"]),
            AgentServiceToken(name="generator", token_hash=hash_agent_token(_FP3C2_GENERATE_TOKEN),
                              allowed_project_ids=[proj.id], scopes=["write", "generate"]),
        ])
        await db.commit()
        proj_id = proj.id
    app = FastAPI()
    app.include_router(agent_route.router, prefix="/api")

    async def _override_get_db():
        async with SessionLocal() as session:
            yield session

    app.dependency_overrides[get_db] = _override_get_db
    try:
        async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            yield {"client": client, "proj_id": proj_id}
    finally:
        agent_route.rate_limiter.reset()
        await engine.dispose()


async def _ep_call(env, token, proj_id):
    return await env["client"].post(
        "/api/agent/mcp", headers={"Authorization": f"Bearer {token}"},
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
              "params": {"name": "generation_schedule_create",
                         "arguments": {"project_id": proj_id, "schedule": dict(SCHEDULE),
                                      "approval_token": "never-issued", "confirm": True}}})


async def test_endpoint_write_only_token_generate_forbidden(fp3c2_endpoint_env):
    resp = await _ep_call(fp3c2_endpoint_env, _FP3C2_WRITE_TOKEN,
                          fp3c2_endpoint_env["proj_id"])
    err = resp.json()["error"]
    assert err["code"] == -32003 and "MCP_GENERATE_FORBIDDEN" in err["message"]


async def test_endpoint_passes_scope_allow_generate_to_builder(
        fp3c2_endpoint_env, monkeypatch):
    # H15：端點不得以 allow_generate=True 硬接——server 閘門雖會先擋 write-only
    # token，但 builder 傳入值必須與 token scope 一致（白箱捕獲傳參）。
    from app.api.agent import mcp as agent_route
    from app.api.agent.mcp import _build_agent_mcp_server as _orig_builder

    captured = {}

    def _capturing(*args, **kwargs):
        captured["allow_generate"] = kwargs.get("allow_generate", "MISSING")
        return _orig_builder(*args, **kwargs)

    monkeypatch.setattr(agent_route, "_build_agent_mcp_server", _capturing)
    await _ep_call(fp3c2_endpoint_env, _FP3C2_WRITE_TOKEN,
                   fp3c2_endpoint_env["proj_id"])
    assert captured["allow_generate"] is False
    await _ep_call(fp3c2_endpoint_env, _FP3C2_GENERATE_TOKEN,
                   fp3c2_endpoint_env["proj_id"])
    assert captured["allow_generate"] is True


async def test_endpoint_generate_token_reaches_handler(fp3c2_endpoint_env):
    resp = await _ep_call(fp3c2_endpoint_env, _FP3C2_GENERATE_TOKEN,
                          fp3c2_endpoint_env["proj_id"])
    err = resp.json()["error"]
    # 進到 handler 後 service 驗 token：未核准 token 應得 handler 層錯誤，非 scope 閘門。
    assert err["code"] == -32602 and "APPROVAL_TOKEN_INVALID" in err["message"]
