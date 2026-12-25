"""FP3-C2：MCP 四工具 handler（_project_data 分支）經 tools/call 完整路徑測試。

MCP 永遠不能核准：approve/token 簽發只在人類 REST 路徑（本測試以 service
直接核准模擬人類）；handler 只 request/status/入列 pending。allow_generate
取自 token context（_build_agent_mcp_server 參數），絕不讀 args。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.models_confirmation_card  # noqa: F401
import app.models_generation_schedule  # noqa: F401
from app.api.agent.mcp import _build_agent_mcp_server
from app.database import Base
from app.models_confirmation_card import ConfirmationCard
from app.models_generation_schedule import GenerationSchedule
from app.printfilm_studio.mcp_server import McpAuthContext
from app.services import confirmation_card as cc

T0 = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)
SCHEDULE = {
    "shot_ids": [1, 2, 3], "plan_ref": "plan-9",
    "shots": [{"duration": 100}, {"duration": 90}, {"duration": 1}],  # 191 >= 181
}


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
