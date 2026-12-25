"""FP-G3：人類建卡 REST＋三視圖重生 token 端到端接線測試（CPU；ComfyUI 一律 mock）。

真實產圖 GATED NOT RUN：``_comfy_post_prompt`` 以假函式取代，絕不連 ComfyUI。
端到端鏈：REST 建卡（owner）→ REST approve（fp3d，token 只回一次）→ REST
turnaround/request（consume token）→ task_id；重放／竄改／跨專案一律拒絕且同形。
建卡端點屬 FP-G3 新增：agent 服務 token 一律 403、solo 模式瀏覽器來源閘門、
跨專案同形 404、不簽發 token、service 穩定碼映射不洩漏細節。
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.models  # noqa: F401
import app.models_agent_mcp  # noqa: F401
import app.models_approval  # noqa: F401
import app.models_confirmation_card  # noqa: F401
import app.models_drama  # noqa: F401
import app.models_generation_schedule  # noqa: F401
import app.models_teams  # noqa: F401
from app.api.drama import router as drama_router
from app.database import Base, get_db
from app.deps import get_current_user
from app.models import User
from app.models_agent_mcp import AgentServiceToken
from app.models_confirmation_card import ConfirmationCard
from app.models_drama import DramaAsset, DramaProject
from app.services import confirmation_card as cc
from app.services.agent_mcp_auth import hash_agent_token
import app.services.character_turnaround_service as cts

T0 = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)
ORIGIN = {"Origin": "http://localhost:5173"}
NOT_FOUND = {"code": "CONFIRMATION_CARD_NOT_FOUND", "message": "confirmation card not found"}
# 與 G2／MCP 契約一致的三視圖請求 payload（operation 仍為 generation_schedule，
# consume 只綁 payload 雜湊——FP-G2 已釘此契約，FP-G3 不改）。
PAYLOAD = {"character_id": 7, "prompt": "heroine", "costume_version": "v1",
           "views": ["front", "side", "back"], "seed": None}


class Env:
    pass


async def _setup(tmp_path, monkeypatch, *, solo: bool = False):
    if solo:
        monkeypatch.setenv("FILMPRINT_LOCAL_SOLO_MODE", "1")
    else:
        monkeypatch.delenv("FILMPRINT_LOCAL_SOLO_MODE", raising=False)
    # ComfyUI 一律 mock；spec/lock 落 tmp（絕不寫真實目錄）。
    monkeypatch.setattr(cts, "_TURNAROUND_DIR", tmp_path / "turnaround_cache")
    monkeypatch.setattr(cts, "_LOCK_DIR", tmp_path / "turnaround_locks")
    (tmp_path / "turnaround_cache").mkdir()
    (tmp_path / "turnaround_locks").mkdir()
    comfy_calls: list[tuple] = []

    def _fake(prompt_body, client_tag):
        comfy_calls.append((prompt_body, client_tag))
        return f"p{len(comfy_calls)}"

    monkeypatch.setattr(cts, "_comfy_post_prompt", _fake)

    engine = create_async_engine(
        f"sqlite+aiosqlite:///{(tmp_path / 'fpg3.db').as_posix()}",
        connect_args={"timeout": 30})
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    env = Env()
    env.engine, env.Session, env.comfy_calls = engine, Session, comfy_calls
    async with Session() as db:
        owner = User(email="g3-owner@example.com", hashed_password="unused", role="user")
        other = User(email="g3-other@example.com", hashed_password="unused", role="user")
        db.add_all([owner, other])
        await db.flush()
        proj = DramaProject(user_id=owner.id, title="G3 Project")
        proj2 = DramaProject(user_id=other.id, title="Other Project")
        db.add_all([proj, proj2])
        await db.flush()
        asset = DramaAsset(project_id=proj.id, type="character", asset_type="image",
                           name="Heroine", url="/static/hero.png")
        db.add(asset)
        await db.commit()
        env.owner_id, env.other_id = owner.id, other.id
        env.proj, env.proj2, env.asset = proj.id, proj2.id, asset.id

    app = FastAPI()
    app.include_router(drama_router, prefix="/api")

    async def _db():
        async with Session() as session:
            yield session

    app.dependency_overrides[get_db] = _db
    env.app = app
    return env


def _make_client(env, user: str = "owner") -> httpx.AsyncClient:
    async def _user_override():
        async with env.Session() as session:
            return await session.get(User, env.owner_id if user == "owner" else env.other_id)

    app = env.app
    app.dependency_overrides[get_current_user] = _user_override
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def _cards(env, project_id) -> list[ConfirmationCard]:
    async with env.Session() as db:
        rows = (await db.execute(
            select(ConfirmationCard).where(ConfirmationCard.project_id == project_id)
        )).scalars().all()
        return list(rows)


def _create_url(project_id) -> str:
    return f"/api/drama/projects/{project_id}/confirmation-cards"


def _approve_url(project_id, card_id) -> str:
    return f"/api/drama/projects/{project_id}/confirmation-cards/{card_id}/approve"


def _request_url(project_id) -> str:
    return f"/api/drama/projects/{project_id}/turnaround/request"


async def _approve(env, project_id, card_id, user="owner"):
    async with _make_client(env, user) as client:
        resp = await client.post(_approve_url(project_id, card_id))
    assert resp.status_code == 200, resp.text
    return resp.json()["approval_token"]


# ============================ 建卡：成功路徑與身分邊界 ============================

async def test_owner_creates_pending_card_without_token(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch)
    try:
        async with _make_client(env) as client:
            resp = await client.post(_create_url(env.proj), headers=ORIGIN, json={
                "operation": "generation_schedule", "payload": dict(PAYLOAD)})
            assert resp.status_code == 200, resp.text
            assert resp.headers["cache-control"] == "no-store"
            body = resp.json()
            assert body["status"] == "pending"
            assert body["replayed"] is False
            assert body["payload_hash"] == cc.payload_hash(PAYLOAD)
            # 建卡絕不簽發 token（token 只由 approve 回一次）。
            assert "approval_token" not in body
            rows = await _cards(env, env.proj)
            assert len(rows) == 1
            assert rows[0].status == "pending"
            assert rows[0].approval_token_hash is None
    finally:
        await env.engine.dispose()


async def test_create_non_owner_same_shape_404(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch)
    try:
        async with _make_client(env, user="other") as client:
            resp = await client.post(_create_url(env.proj), headers=ORIGIN, json={
                "operation": "generation_schedule", "payload": dict(PAYLOAD)})
            assert resp.status_code == 404
            assert resp.json()["detail"] == NOT_FOUND
            # 未知專案同形 404（不洩漏專案存在性之外的資訊）。
            resp2 = await client.post(_create_url(999_999), headers=ORIGIN, json={
                "operation": "generation_schedule", "payload": dict(PAYLOAD)})
            assert resp2.status_code == 404
            assert resp2.json()["detail"] == NOT_FOUND
        assert await _cards(env, env.proj) == []
    finally:
        await env.engine.dispose()


# ============================ 建卡：輸入 fail-closed ============================

async def test_create_invalid_operation_rejected(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch)
    try:
        async with _make_client(env) as client:
            resp = await client.post(_create_url(env.proj), headers=ORIGIN, json={
                "operation": "bogus_operation", "payload": dict(PAYLOAD)})
            assert resp.status_code == 400
            assert resp.json()["detail"]["code"] == "INVALID_OPERATION"
            # pydantic 層：空 operation 直接 422，不进 service。
            resp2 = await client.post(_create_url(env.proj), headers=ORIGIN, json={
                "operation": "", "payload": dict(PAYLOAD)})
            assert resp2.status_code == 422
        assert await _cards(env, env.proj) == []
    finally:
        await env.engine.dispose()


@pytest.mark.parametrize("expires", [0, -5, 99_999])
async def test_create_expires_out_of_range_rejected(tmp_path, monkeypatch, expires):
    env = await _setup(tmp_path, monkeypatch)
    try:
        async with _make_client(env) as client:
            resp = await client.post(_create_url(env.proj), headers=ORIGIN, json={
                "operation": "generation_schedule", "payload": dict(PAYLOAD),
                "expires_in_sec": expires})
            assert resp.status_code == 400
            assert resp.json()["detail"]["code"] == "INVALID_EXPIRES_IN_SEC"
    finally:
        await env.engine.dispose()


async def test_create_deep_payload_rejected(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch)
    try:
        deep: object = "leaf"
        for _ in range(25):  # > MAX_PAYLOAD_DEPTH(20)
            deep = {"n": deep}
        async with _make_client(env) as client:
            resp = await client.post(_create_url(env.proj), headers=ORIGIN, json={
                "operation": "generation_schedule", "payload": deep})
            assert resp.status_code == 400
        assert await _cards(env, env.proj) == []
    finally:
        await env.engine.dispose()


async def test_create_nan_payload_rejected_at_parse_layer(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch)
    try:
        body = ('{"operation": "generation_schedule", '
                '"payload": {"character_id": 7, "seed": NaN}}').encode()
        async with _make_client(env) as client:
            resp = await client.post(
                _create_url(env.proj), headers={**ORIGIN, "Content-Type": "application/json"},
                content=body)
            # JSON 解析層即拒（NaN 非合法 JSON→400 malformed），不進 service、不落庫。
            assert resp.status_code == 400
        assert await _cards(env, env.proj) == []
    finally:
        await env.engine.dispose()


# ============================ 建卡：idempotency ============================

async def test_create_idempotency_replay_and_conflict(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch)
    try:
        async with _make_client(env) as client:
            first = await client.post(_create_url(env.proj), headers=ORIGIN, json={
                "operation": "generation_schedule", "payload": dict(PAYLOAD),
                "idempotency_key": "g3-key-1"})
            assert first.status_code == 200, first.text
            replay = await client.post(_create_url(env.proj), headers=ORIGIN, json={
                "operation": "generation_schedule", "payload": dict(PAYLOAD),
                "idempotency_key": "g3-key-1"})
            assert replay.status_code == 200
            assert replay.json()["replayed"] is True
            assert replay.json()["card_id"] == first.json()["card_id"]
            conflict = await client.post(_create_url(env.proj), headers=ORIGIN, json={
                "operation": "generation_schedule",
                "payload": {**PAYLOAD, "seed": 42}, "idempotency_key": "g3-key-1"})
            assert conflict.status_code == 400
            assert conflict.json()["detail"]["code"] == "IDEMPOTENCY_KEY_REUSED"
        assert len(await _cards(env, env.proj)) == 1
    finally:
        await env.engine.dispose()


# ============================ 建卡：Agent token 一律拒 ============================

async def _register_agent_token(env, raw="g3-agent-token-1", *, revoked=False):
    async with env.Session() as db:
        db.add(AgentServiceToken(
            name="bot", token_hash=hash_agent_token(raw), allowed_project_ids=[env.proj],
            scopes=["read", "write", "generate"],
            revoked_at=datetime.now(timezone.utc) if revoked else None))
        await db.commit()
    return raw


@pytest.mark.parametrize("revoked", [False, True])
async def test_agent_service_token_can_never_create_card(tmp_path, monkeypatch, revoked):
    env = await _setup(tmp_path, monkeypatch)
    try:
        raw = await _register_agent_token(env, revoked=revoked)
        async with _make_client(env) as client:
            for scheme in ("Bearer", "bearer"):
                resp = await client.post(_create_url(env.proj),
                                         headers={"Authorization": f"{scheme} {raw}", **ORIGIN},
                                         json={"operation": "generation_schedule",
                                               "payload": dict(PAYLOAD)})
                assert resp.status_code == 403, (scheme, revoked, resp.text)
                assert resp.json()["detail"]["code"] == "AGENT_TOKEN_NOT_ALLOWED"
        assert await _cards(env, env.proj) == []
    finally:
        await env.engine.dispose()


# ============================ 建卡：solo 模式瀏覽器來源閘門 ============================

async def test_solo_mode_requires_browser_origin_for_create(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch, solo=True)
    try:
        async with _make_client(env) as client:
            denied = await client.post(_create_url(env.proj), json={
                "operation": "generation_schedule", "payload": dict(PAYLOAD)})
            assert denied.status_code == 403
            assert denied.json()["detail"]["code"] == "SOLO_BROWSER_ORIGIN_REQUIRED"
            allowed = await client.post(_create_url(env.proj), headers=ORIGIN, json={
                "operation": "generation_schedule", "payload": dict(PAYLOAD)})
            assert allowed.status_code == 200, allowed.text
        assert len(await _cards(env, env.proj)) == 1
    finally:
        await env.engine.dispose()


# ============================ 端到端：建卡→核准→consume→task ============================

async def test_e2e_create_approve_consume_returns_task_id(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch)
    try:
        async with _make_client(env) as client:
            created = await client.post(_create_url(env.proj), headers=ORIGIN, json={
                "operation": "generation_schedule", "payload": dict(PAYLOAD)})
            assert created.status_code == 200, created.text
            card_id = created.json()["card_id"]

            approved = await client.post(_approve_url(env.proj, card_id))
            assert approved.status_code == 200, approved.text
            assert approved.headers["cache-control"] == "no-store"
            token = approved.json()["approval_token"]
            assert token

            req = await client.post(_request_url(env.proj), headers=ORIGIN, json={
                **PAYLOAD, "approval_token": token})
            assert req.status_code == 200, req.text
            body = req.json()
            assert body["status"] == "queued"
            assert body["task_id"]
            assert len(body["prompt_ids"]) == 3
            assert body["project_id"] == env.proj
            assert body["character_id"] == PAYLOAD["character_id"]
            # ComfyUI mock 收到三視圖提交（絕不真實生成）。
            assert len(env.comfy_calls) == 3
            assert {call[1] for call in env.comfy_calls} == {"turnaround"}

            # 重放同 token 必拒（一次性 consume）。consume 成功即把 token 雜湊清空，
            # 故順序重放與未知 token 同碼 APPROVAL_TOKEN_INVALID（FP3-C1 D7 钉死之契約；
            # ALREADY_CONSUMED 僅存在於並發條件 UPDATE 失敗路徑）。
            replay = await client.post(_request_url(env.proj), headers=ORIGIN, json={
                **PAYLOAD, "approval_token": token})
            assert replay.status_code == 422
            assert replay.json()["detail"]["code"] == "APPROVAL_TOKEN_INVALID"

            # 竄改 prompt（payload 雜湊不符）必拒——需新卡新 token。
            created2 = await client.post(_create_url(env.proj), headers=ORIGIN, json={
                "operation": "generation_schedule", "payload": dict(PAYLOAD)})
            approved2 = await client.post(_approve_url(env.proj, created2.json()["card_id"]))
            token2 = approved2.json()["approval_token"]
            tampered = await client.post(_request_url(env.proj), headers=ORIGIN, json={
                **PAYLOAD, "prompt": "tampered", "approval_token": token2})
            assert tampered.status_code == 422
            assert tampered.json()["detail"]["code"] == "APPROVAL_TOKEN_INVALID"
    finally:
        await env.engine.dispose()


async def test_e2e_cross_project_token_rejected_same_shape(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch)
    try:
        # A 專案建卡＋核准；B 專案 owner 用同 token 呼叫自己的 request 端點。
        async with _make_client(env) as client:
            created = await client.post(_create_url(env.proj), headers=ORIGIN, json={
                "operation": "generation_schedule", "payload": dict(PAYLOAD)})
            token = (await client.post(_approve_url(env.proj, created.json()["card_id"]))).json()[
                "approval_token"]
        # B 專案没有卡；用 A 的 token 對 B 的 request 端點→與未知 token 同碼同訊息。
        async with _make_client(env, user="other") as client:
            # other 不擁有 proj2 之外的任何專案；先確認 B owner 自己的流程：
            created_b = await client.post(_create_url(env.proj2), headers=ORIGIN, json={
                "operation": "generation_schedule", "payload": dict(PAYLOAD)})
            assert created_b.status_code == 200
            unknown = await client.post(_request_url(env.proj2), headers=ORIGIN, json={
                **PAYLOAD, "approval_token": "never-issued"})
            cross = await client.post(_request_url(env.proj2), headers=ORIGIN, json={
                **PAYLOAD, "approval_token": token})
            assert unknown.status_code == 422
            assert cross.status_code == 422
            assert cross.json()["detail"] == unknown.json()["detail"]
            assert cross.json()["detail"]["code"] == "APPROVAL_TOKEN_INVALID"
        # A 專案的卡仍未被消費（狀態 approved，token 仍可被 A 使用——但此處只驗邊界）。
        async with env.Session() as db:
            row = (await db.execute(select(ConfirmationCard).where(
                ConfirmationCard.id == created.json()["card_id"]))).scalar_one()
            assert row.status == "approved"
    finally:
        await env.engine.dispose()