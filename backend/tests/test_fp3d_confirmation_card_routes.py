"""FP3-D 人類核准 REST（確認卡 approve／查看）測試。

重點：身分只由 session 推導（body／query 夾帶一律無效）、Agent 服務 token 一律拒、
跨專案／非擁有者／未知卡同形 404、token 只回一次、solo 來源閘門、錯誤不洩漏。
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.models_agent_mcp  # noqa: F401
import app.models_approval  # noqa: F401
import app.models_confirmation_card  # noqa: F401
import app.models_drama  # noqa: F401
import app.models_generation_schedule  # noqa: F401
from app.api.drama.confirmation_card_routes import router as card_router
from app.database import Base, get_db
from app.deps import get_current_user
from app.models import User
from app.models_agent_mcp import AgentServiceToken
from app.models_confirmation_card import ConfirmationCard
from app.models_drama import DramaProject
from app.services import confirmation_card as cc
from app.services import generation_schedule as gs
from app.services.agent_mcp_auth import hash_agent_token
from app.services.auth import create_access_token

_HASH = "bcrypt$$dummy-not-verified"
_CHIEF_EMAIL = "chief-live@filmprint.app"  # deps._SOLO_EMAIL
ORIGIN = {"Origin": "http://localhost:5173"}
SCHEDULE = {"shot_ids": [1], "plan_ref": "p", "shots": [{"duration": 100}, {"duration": 90}]}
NOT_FOUND = {"code": "CONFIRMATION_CARD_NOT_FOUND", "message": "confirmation card not found"}


class Env:
    pass


async def _setup(tmp_path, monkeypatch, *, solo: bool, fake_user: str | None = None):
    if solo:
        monkeypatch.setenv("FILMPRINT_LOCAL_SOLO_MODE", "1")
    else:
        monkeypatch.delenv("FILMPRINT_LOCAL_SOLO_MODE", raising=False)
    engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'fp3d.db').as_posix()}", future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    env = Env()
    env.engine, env.Session = engine, Session
    async with Session() as db:
        owner = User(email=_CHIEF_EMAIL if solo else "owner@example.com", hashed_password=_HASH, role="user")
        other = User(email="other@example.com", hashed_password=_HASH, role="user")
        db.add_all([owner, other])
        await db.flush()
        p_owner = DramaProject(user_id=owner.id, title="mine")
        p_owner2 = DramaProject(user_id=owner.id, title="mine2")
        p_other = DramaProject(user_id=other.id, title="theirs")
        db.add_all([p_owner, p_owner2, p_other])
        await db.commit()
        env.owner_id, env.other_id = owner.id, other.id
        env.p_owner, env.p_owner2, env.p_other = p_owner.id, p_owner2.id, p_other.id
    app = FastAPI()
    app.include_router(card_router, prefix="/api/drama")

    async def _db():
        async with Session() as session:
            yield session

    app.dependency_overrides[get_db] = _db
    if fake_user is not None:
        async def _user():
            async with Session() as session:
                return await session.get(User, env.owner_id if fake_user == "owner" else env.other_id)
        app.dependency_overrides[get_current_user] = _user
    env.app = app
    return env


def _client(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def _card(env, project_id, payload=None, **kw):
    async with env.Session() as db:
        return await cc.request_card(db, project_id=project_id, operation="generation_schedule",
                                     payload=dict(payload or SCHEDULE), **kw)


def _url(project_id, card_id, tail="/approve"):
    return f"/api/drama/projects/{project_id}/confirmation-cards/{card_id}{tail}"


async def _row(env, card_id) -> ConfirmationCard:
    async with env.Session() as db:
        return (await db.execute(select(ConfirmationCard).where(ConfirmationCard.id == card_id))).scalar_one()


# ============================ 成功路徑與身分推導 ============================

async def test_owner_approves_and_token_issued_once(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch, solo=False, fake_user="owner")
    try:
        card = await _card(env, env.p_owner)
        async with _client(env.app) as client:
            resp = await client.post(_url(env.p_owner, card["card_id"]))
            assert resp.status_code == 200, resp.text
            assert resp.headers["cache-control"] == "no-store"
            body = resp.json()
            token = body["approval_token"]
            assert body["status"] == "approved"
            assert body["approver_id"] == f"user:{env.owner_id}"
            row = await _row(env, card["card_id"])
            assert row.approval_token_hash == hashlib.sha256(token.encode()).hexdigest()
            assert row.approver_role == "human"
            # 第二次核准：409、不再簽發 token。
            again = await client.post(_url(env.p_owner, card["card_id"]))
            assert again.status_code == 409
            assert again.json()["detail"]["code"] == "CARD_NOT_PENDING"
            assert "approval_token" not in again.text
            # GET 不回 token（亦不含其雜湊）。
            view = await client.get(_url(env.p_owner, card["card_id"], ""))
            assert view.status_code == 200
            assert token not in view.text and "approval_token" not in view.text
            assert row.approval_token_hash not in view.text
            assert view.json()["payload"] == SCHEDULE
            assert view.json()["status"] == "approved"
    finally:
        await env.engine.dispose()


async def test_body_and_query_cannot_inject_role_approver_or_now(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch, solo=False, fake_user="owner")
    try:
        card = await _card(env, env.p_owner)
        sneak = {"approver_role": "bot", "approver_id": "evil", "now": "2000-01-01T00:00:00+00:00",
                 "role": "bot", "status": "consumed", "card_expires_at": "2000-01-01T00:00:00+00:00"}
        async with _client(env.app) as client:
            resp = await client.post(
                _url(env.p_owner, card["card_id"]) + "?approver_role=bot&approver_id=evil&now=2000-01-01T00:00:00Z",
                json=sneak,
            )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["approver_id"] == f"user:{env.owner_id}"
        row = await _row(env, card["card_id"])
        assert row.approver_role == "human" and row.approver_id == f"user:{env.owner_id}"
        assert row.status == "approved"
        approved_at = row.approved_at if row.approved_at.tzinfo else row.approved_at.replace(tzinfo=timezone.utc)
        assert approved_at > datetime(2026, 1, 1, tzinfo=timezone.utc)  # 伺服器時鐘，非夾帶的 2000 年
    finally:
        await env.engine.dispose()


async def test_approved_token_works_end_to_end_with_schedule_service(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch, solo=False, fake_user="owner")
    try:
        card = await _card(env, env.p_owner)
        async with _client(env.app) as client:
            token = (await client.post(_url(env.p_owner, card["card_id"]))).json()["approval_token"]
        async with env.Session() as db:
            out = await gs.create_schedule(db, project_id=env.p_owner, schedule=dict(SCHEDULE),
                                           approval_token=token, confirm=True, allow_generate=True)
        assert out["status"] == "pending" and out["replayed"] is False
    finally:
        await env.engine.dispose()


# ============================ 失敗路徑 ============================

async def test_expired_card_rejected_410(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch, solo=False, fake_user="owner")
    try:
        old = datetime(2020, 1, 1, tzinfo=timezone.utc)
        card = await _card(env, env.p_owner, now=old, expires_in_sec=60)
        async with _client(env.app) as client:
            resp = await client.post(_url(env.p_owner, card["card_id"]))
        assert resp.status_code == 410
        assert resp.json()["detail"]["code"] == "CARD_EXPIRED"
        assert (await _row(env, card["card_id"])).status == "pending"
    finally:
        await env.engine.dispose()


async def test_cross_project_non_owner_and_unknown_card_share_one_404(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch, solo=False, fake_user="owner")
    try:
        mine = await _card(env, env.p_owner)
        theirs = await _card(env, env.p_other)
        async with _client(env.app) as client:
            cases = {
                "unknown card": (env.p_owner, "no-such-card"),
                "card of another project (own project path)": (env.p_owner2, mine["card_id"]),
                "foreign project": (env.p_other, theirs["card_id"]),
                "foreign project unknown card": (env.p_other, "no-such-card"),
                "nonexistent project": (999999, "no-such-card"),
            }
            for label, (pid, cid) in cases.items():
                for method, tail in (("POST", "/approve"), ("GET", "")):
                    resp = await client.request(method, _url(pid, cid, tail))
                    assert resp.status_code == 404, (label, method, resp.text)
                    assert resp.json() == {"detail": NOT_FOUND}, (label, method)
        # 他人卡未被核准。
        assert (await _row(env, theirs["card_id"])).status == "pending"
        assert (await _row(env, mine["card_id"])).status == "pending"
    finally:
        await env.engine.dispose()


async def test_other_user_cannot_approve_owners_card(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch, solo=False, fake_user="other")
    try:
        card = await _card(env, env.p_owner)
        async with _client(env.app) as client:
            resp = await client.post(_url(env.p_owner, card["card_id"]))
            view = await client.get(_url(env.p_owner, card["card_id"], ""))
        assert resp.status_code == 404 and view.status_code == 404
        assert resp.json() == {"detail": NOT_FOUND}
        assert (await _row(env, card["card_id"])).status == "pending"
    finally:
        await env.engine.dispose()


async def test_unauthenticated_requests_rejected_non_solo(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch, solo=False)
    try:
        card = await _card(env, env.p_owner)
        async with _client(env.app) as client:
            for headers in ({}, {"Authorization": "Bearer junk-not-a-jwt"}):
                resp = await client.post(_url(env.p_owner, card["card_id"]), headers=headers)
                assert resp.status_code == 401, (headers, resp.text)
                view = await client.get(_url(env.p_owner, card["card_id"], ""), headers=headers)
                assert view.status_code == 401
        assert (await _row(env, card["card_id"])).status == "pending"
    finally:
        await env.engine.dispose()


async def test_valid_jwt_owner_can_approve_non_solo(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch, solo=False)
    try:
        card = await _card(env, env.p_owner)
        jwt = create_access_token(str(env.owner_id))
        async with _client(env.app) as client:
            resp = await client.post(_url(env.p_owner, card["card_id"]),
                                     headers={"Authorization": f"Bearer {jwt}"})
        assert resp.status_code == 200, resp.text
        assert resp.json()["approver_id"] == f"user:{env.owner_id}"
    finally:
        await env.engine.dispose()


# ============================ Agent 服務 token 一律不得核准 ============================

async def _register_agent_token(env, raw="agent-secret-token-1", *, revoked=False):
    async with env.Session() as db:
        db.add(AgentServiceToken(
            name="bot", token_hash=hash_agent_token(raw), allowed_project_ids=[env.p_owner],
            scopes=["read", "write", "generate"],
            revoked_at=datetime.now(timezone.utc) if revoked else None))
        await db.commit()
    return raw


@pytest.mark.parametrize("solo,extra,revoked", [
    (False, {}, False),
    (True, ORIGIN, False),           # solo＋合法 Origin 也不行
    (True, {**ORIGIN, "Referer": "http://localhost:5173/"}, False),
    (False, {}, True),               # 已撤銷的 token 亦拒
    (True, ORIGIN, True),
])
async def test_agent_service_token_can_never_approve(tmp_path, monkeypatch, solo, extra, revoked):
    env = await _setup(tmp_path, monkeypatch, solo=solo)
    try:
        raw = await _register_agent_token(env, revoked=revoked)
        card = await _card(env, env.p_owner)
        async with _client(env.app) as client:
            for scheme in ("Bearer", "bearer", "BEARER"):
                resp = await client.post(_url(env.p_owner, card["card_id"]),
                                         headers={"Authorization": f"{scheme} {raw}", **extra})
                assert resp.status_code == 403, (scheme, resp.text)
                assert resp.json()["detail"]["code"] == "AGENT_TOKEN_NOT_ALLOWED"
        row = await _row(env, card["card_id"])
        assert row.status == "pending" and row.approval_token_hash is None
    finally:
        await env.engine.dispose()


# FP3-D R2：Neon P2-1——Authorization 以空白／Tab／全角空白等變形夾帶 Agent token 不得放行。
_RAW = "agent-secret-token-1"
_BYPASS_AUTH = [
    f" Bearer {_RAW}",             # 前導空白（Neon 重現）
    f"Bearer\t{_RAW}",            # Tab 分隔（Neon 重現）
    f"Bearer   {_RAW}",           # 多空白
    f"Bearer {_RAW} ",            # 尾端空白
    f"\tBearer\t \t{_RAW}\t",   # 混合
    f"Bearer\u3000{_RAW}",        # 全角空白
    f"\u3000Bearer {_RAW}",
    f"BeArEr {_RAW}",             # scheme 大小寫
    f"Bearer\u00a0{_RAW}",        # NBSP
    _RAW,                         # 無 scheme 純 token
    f"Basic {_RAW}",              # 錯 scheme 仍夾帶 token
    f"Token {_RAW} extra",
]


def _wire(value: str, enc: str = "utf-8") -> bytes:
    """以原始位元組送出（httpx 不接受非 ASCII str 標頭）；Unicode 空白以 utf-8 上線。"""
    return value.encode(enc)


@pytest.mark.parametrize("auth", _BYPASS_AUTH)
@pytest.mark.parametrize("solo,extra", [(True, ORIGIN), (False, {})])
async def test_r2_agent_token_whitespace_variants_never_approve(tmp_path, monkeypatch, auth, solo, extra):
    env = await _setup(tmp_path, monkeypatch, solo=solo)
    try:
        await _register_agent_token(env, _RAW)
        card = await _card(env, env.p_owner)
        async with _client(env.app) as client:
            resp = await client.post(_url(env.p_owner, card["card_id"]),
                                     headers={"Authorization": _wire(auth), **extra})
            assert resp.status_code == 403, (auth, resp.text)
            assert resp.json()["detail"]["code"] == "AGENT_TOKEN_NOT_ALLOWED"
            assert "approval_token" not in resp.text
        row = await _row(env, card["card_id"])
        assert row.status == "pending" and row.approval_token_hash is None
    finally:
        await env.engine.dispose()


@pytest.mark.parametrize("hdr", ["X-API-Key", "X-Agent-Token", "Proxy-Authorization", "Api-Key"])
async def test_r2_agent_token_in_other_credential_headers_rejected(tmp_path, monkeypatch, hdr):
    env = await _setup(tmp_path, monkeypatch, solo=True)
    try:
        await _register_agent_token(env, _RAW)
        card = await _card(env, env.p_owner)
        async with _client(env.app) as client:
            resp = await client.post(_url(env.p_owner, card["card_id"]), headers={hdr: _RAW, **ORIGIN})
            assert resp.status_code == 403 and resp.json()["detail"]["code"] == "AGENT_TOKEN_NOT_ALLOWED"
            # 雙標頭：Authorization 放無害值、token 藏在 X-API-Key
            resp = await client.post(_url(env.p_owner, card["card_id"]),
                                     headers={"Authorization": "Bearer not-a-real-token", hdr: f" {_RAW}", **ORIGIN})
            assert resp.status_code == 403
        assert (await _row(env, card["card_id"])).status == "pending"
    finally:
        await env.engine.dispose()


async def test_r2_agent_token_in_second_authorization_header_and_revoked(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch, solo=True)
    try:
        await _register_agent_token(env, _RAW, revoked=True)
        card = await _card(env, env.p_owner)
        async with _client(env.app) as client:
            resp = await client.post(
                _url(env.p_owner, card["card_id"]),
                headers=[("Authorization", "Bearer decoy"), ("Authorization", f"\tBearer {_RAW}"),
                         ("Origin", "http://localhost:5173")])
        assert resp.status_code == 403 and resp.json()["detail"]["code"] == "AGENT_TOKEN_NOT_ALLOWED"
        assert (await _row(env, card["card_id"])).status == "pending"
    finally:
        await env.engine.dispose()


async def test_r2_unregistered_or_garbage_credentials_do_not_trip_gate(tmp_path, monkeypatch):
    """閘門只攔已登記 token：人類在 solo 下帶無害標頭仍可核准（無誤殺）。"""
    env = await _setup(tmp_path, monkeypatch, solo=True)
    try:
        await _register_agent_token(env, _RAW)
        card = await _card(env, env.p_owner)
        async with _client(env.app) as client:
            resp = await client.post(_url(env.p_owner, card["card_id"]),
                                     headers={"Authorization": "Bearer something-else x", "X-API-Key": "nope", **ORIGIN})
        assert resp.status_code == 200 and resp.json().get("approval_token")
    finally:
        await env.engine.dispose()


@pytest.mark.parametrize("solo,extra", [(True, ORIGIN), (True, {}), (False, {})])
@pytest.mark.parametrize("auth", [f"Bearer {_RAW}", f" Bearer {_RAW}", f"Bearer\t{_RAW}", _RAW])
async def test_r2_get_endpoint_also_rejects_agent_token(tmp_path, monkeypatch, solo, extra, auth):
    env = await _setup(tmp_path, monkeypatch, solo=solo)
    try:
        await _register_agent_token(env, _RAW)
        card = await _card(env, env.p_owner)
        async with _client(env.app) as client:
            resp = await client.get(_url(env.p_owner, card["card_id"], ""), headers={"Authorization": auth, **extra})
        assert resp.status_code == 403, resp.text
        assert resp.json()["detail"]["code"] == "AGENT_TOKEN_NOT_ALLOWED"
        assert "payload" not in resp.text
    finally:
        await env.engine.dispose()


async def test_r2_get_sets_no_store_for_owner(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch, solo=True)
    try:
        card = await _card(env, env.p_owner)
        async with _client(env.app) as client:
            resp = await client.get(_url(env.p_owner, card["card_id"], ""))
        assert resp.status_code == 200
        assert resp.headers.get("cache-control") == "no-store"
    finally:
        await env.engine.dispose()


# ============================ solo 模式（沿用 approval_routes 閘門） ============================

async def test_solo_requires_browser_origin_for_approve(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch, solo=True)
    try:
        card = await _card(env, env.p_owner)
        async with _client(env.app) as client:
            for headers in ({}, {"Authorization": "Bearer junk"}, {"Origin": "http://evil.example"},
                            {"Origin": "http://localhost:9999"}, {"Referer": "http://evil.example/"}):
                resp = await client.post(_url(env.p_owner, card["card_id"]), headers=headers)
                assert resp.status_code == 403, (headers, resp.text)
                assert resp.json()["detail"]["code"] == "SOLO_BROWSER_ORIGIN_REQUIRED"
            assert (await _row(env, card["card_id"])).status == "pending"
            ok = await client.post(_url(env.p_owner, card["card_id"]), headers=ORIGIN)
            assert ok.status_code == 200, ok.text
            assert ok.json()["approver_id"] == f"user:{env.owner_id}"
    finally:
        await env.engine.dispose()


async def test_solo_get_needs_owner_but_no_origin(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch, solo=True)
    try:
        mine = await _card(env, env.p_owner)
        theirs = await _card(env, env.p_other)
        async with _client(env.app) as client:
            assert (await client.get(_url(env.p_owner, mine["card_id"], ""))).status_code == 200
            foreign = await client.get(_url(env.p_other, theirs["card_id"], ""))
        assert foreign.status_code == 404 and foreign.json() == {"detail": NOT_FOUND}
    finally:
        await env.engine.dispose()


# ============================ 錯誤不洩漏／路由面 ============================

async def test_service_error_exposes_only_stable_code(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch, solo=False, fake_user="owner")
    try:
        card = await _card(env, env.p_owner)

        async def boom(*a, **k):
            raise cc.ConfirmationCardError("SOMETHING_ODD", "password=hunter2 host=10.0.0.5")

        monkeypatch.setattr(cc, "approve_card", boom)
        async with _client(env.app) as client:
            resp = await client.post(_url(env.p_owner, card["card_id"]))
        assert resp.status_code == 400
        assert resp.json()["detail"] == {"code": "SOMETHING_ODD", "message": "request rejected"}
        assert "hunter2" not in resp.text and "10.0.0.5" not in resp.text
    finally:
        await env.engine.dispose()


async def test_no_reject_endpoint_and_registered_in_drama_router(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch, solo=False, fake_user="owner")
    try:
        card = await _card(env, env.p_owner)
        async with _client(env.app) as client:
            resp = await client.post(_url(env.p_owner, card["card_id"], "/reject"))
        assert resp.status_code in (404, 405)
        from app.api.drama import router as drama_router
        full = FastAPI()
        full.include_router(drama_router, prefix="/api")
        paths = full.openapi()["paths"]  # 以 OpenAPI 取路徑，避免依賴 FastAPI 版本的 routes 內部型別
        approve = "/api/drama/projects/{project_id}/confirmation-cards/{card_id}/approve"
        view = "/api/drama/projects/{project_id}/confirmation-cards/{card_id}"
        assert "post" in paths[approve] and "get" in paths[view]
        assert not any(p.endswith("/reject") and "confirmation-cards" in p for p in paths)
    finally:
        await env.engine.dispose()


async def test_approve_through_real_drama_router_dependencies(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch, solo=False, fake_user="owner")
    try:
        from app.api.drama import router as drama_router
        app = FastAPI()
        app.include_router(drama_router, prefix="/api")
        app.dependency_overrides.update(env.app.dependency_overrides)
        card = await _card(env, env.p_owner)
        async with _client(app) as client:
            resp = await client.post(_url(env.p_owner, card["card_id"]))
        assert resp.status_code == 200, resp.text
        assert "approval_token" in resp.json()
    finally:
        await env.engine.dispose()


async def test_r2_latin1_wire_unicode_whitespace_rejected(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch, solo=True)
    try:
        await _register_agent_token(env, _RAW)
        card = await _card(env, env.p_owner)
        async with _client(env.app) as client:
            resp = await client.post(_url(env.p_owner, card["card_id"]),
                                     headers={"Authorization": f"Bearer\u00a0{_RAW}".encode("latin-1"), **ORIGIN})
        assert resp.status_code == 403
        assert (await _row(env, card["card_id"])).status == "pending"
    finally:
        await env.engine.dispose()


async def test_r2_agent_token_hidden_among_many_fragments_still_rejected(tmp_path, monkeypatch):
    """片段數超過單批查詢上限（100）時，命中不論落在哪一批都必須被拒。"""
    env = await _setup(tmp_path, monkeypatch, solo=True)
    try:
        await _register_agent_token(env, _RAW)
        card = await _card(env, env.p_owner)
        decoys = " ".join(f"decoy{i:04d}" for i in range(350))
        async with _client(env.app) as client:
            resp = await client.post(_url(env.p_owner, card["card_id"]),
                                     headers={"Authorization": f"{decoys} {_RAW}", **ORIGIN})
        assert resp.status_code == 403
        assert (await _row(env, card["card_id"])).status == "pending"
    finally:
        await env.engine.dispose()
