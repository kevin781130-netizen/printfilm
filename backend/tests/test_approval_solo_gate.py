"""FP180-S1-FIX1 solo 閘門：真實 get_current_user + FILMPRINT_LOCAL_SOLO_MODE=1。

不 override get_current_user（只 override get_db），驗證：
無憑證無 Origin→403、亂填 Bearer 無 Origin→403、合法 Origin→200、非擁有者 403。
"""
from __future__ import annotations

import httpx
from fastapi import FastAPI
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api.drama.approval_routes import router as approval_router
from app.database import Base, get_db
import app.models_approval  # noqa: F401
import app.models_drama  # noqa: F401
from app.models import User
from app.models_approval import ApprovalAuditEvent
from app.models_drama import DramaProject

_HASH = "bcrypt$$dummy-not-verified"
_CHIEF_EMAIL = "chief-live@filmprint.app"  # deps._SOLO_EMAIL


async def _setup(tmp_path, monkeypatch):
    monkeypatch.setenv("FILMPRINT_LOCAL_SOLO_MODE", "1")
    engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 's1-solo.db').as_posix()}", future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    async with SessionLocal() as db:
        chief = User(email=_CHIEF_EMAIL, hashed_password=_HASH, role="admin")
        other = User(email="solo-other@example.com", hashed_password=_HASH, role="user")
        db.add_all([chief, other])
        await db.flush()
        proj_chief = DramaProject(user_id=chief.id, title="Chief Project")
        proj_other = DramaProject(user_id=other.id, title="Other Project")
        db.add_all([proj_chief, proj_other])
        await db.commit()
        ids = (chief.id, other.id, proj_chief.id, proj_other.id)

    app = FastAPI()
    app.include_router(approval_router, prefix="/api/drama")

    async def _override_get_db():
        async with SessionLocal() as session:
            yield session

    app.dependency_overrides[get_db] = _override_get_db
    # 注意：不 override get_current_user，走真實認證路徑。
    return engine, SessionLocal, app, ids


def _client(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def _request_body(proj_id):
    return {"artifact_kind": "shot", "artifact_id": "shot-01", "version": 1}


async def test_solo_gate_no_credentials_no_origin_denied(tmp_path, monkeypatch):
    engine, SessionLocal, app, (_chief, _other, proj_chief, _po) = await _setup(tmp_path, monkeypatch)
    try:
        async with _client(app) as client:
            resp = await client.post(
                f"/api/drama/projects/{proj_chief}/approvals", json=await _request_body(proj_chief))
            assert resp.status_code == 403
            assert resp.json()["detail"]["code"] == "SOLO_BROWSER_ORIGIN_REQUIRED"
        async with SessionLocal() as db:
            count = await db.scalar(
                select(func.count()).select_from(ApprovalAuditEvent))
            assert count == 1
    finally:
        await engine.dispose()


async def test_solo_gate_junk_bearer_no_origin_denied(tmp_path, monkeypatch):
    engine, _SessionLocal, app, (_chief, _other, proj_chief, _po) = await _setup(tmp_path, monkeypatch)
    try:
        async with _client(app) as client:
            resp = await client.post(
                f"/api/drama/projects/{proj_chief}/approvals", json=await _request_body(proj_chief),
                headers={"Authorization": "Bearer junk-token-not-a-jwt"},
            )
            assert resp.status_code == 403
            assert resp.json()["detail"]["code"] == "SOLO_BROWSER_ORIGIN_REQUIRED"
    finally:
        await engine.dispose()


async def test_solo_gate_valid_origin_allowed(tmp_path, monkeypatch):
    engine, _SessionLocal, app, (_chief, _other, proj_chief, _po) = await _setup(tmp_path, monkeypatch)
    try:
        async with _client(app) as client:
            resp = await client.post(
                f"/api/drama/projects/{proj_chief}/approvals", json=await _request_body(proj_chief),
                headers={"Origin": "http://localhost:5173"},
            )
            assert resp.status_code == 200, resp.text
            assert resp.json()["approval_channel"] == "ui"
            assert resp.json()["actor_source"] == "browser"
    finally:
        await engine.dispose()


async def test_solo_gate_referer_only_allowed(tmp_path, monkeypatch):
    engine, _SessionLocal, app, (_chief, _other, proj_chief, _po) = await _setup(tmp_path, monkeypatch)
    try:
        async with _client(app) as client:
            resp = await client.post(
                f"/api/drama/projects/{proj_chief}/approvals", json=await _request_body(proj_chief),
                headers={"Referer": "http://127.0.0.1:5174/director"},
            )
            assert resp.status_code == 200, resp.text
    finally:
        await engine.dispose()


async def test_solo_gate_external_origin_denied(tmp_path, monkeypatch):
    engine, _SessionLocal, app, (_chief, _other, proj_chief, _po) = await _setup(tmp_path, monkeypatch)
    try:
        async with _client(app) as client:
            resp = await client.post(
                f"/api/drama/projects/{proj_chief}/approvals", json=await _request_body(proj_chief),
                headers={"Origin": "http://evil.example:5173"},
            )
            assert resp.status_code == 403
    finally:
        await engine.dispose()


async def test_solo_gate_non_owner_with_origin_forbidden(tmp_path, monkeypatch):
    engine, _SessionLocal, app, (_chief, _other, _pc, proj_other) = await _setup(tmp_path, monkeypatch)
    try:
        async with _client(app) as client:
            resp = await client.post(
                f"/api/drama/projects/{proj_other}/approvals", json=await _request_body(proj_other),
                headers={"Origin": "http://localhost:5173"},
            )
            assert resp.status_code == 403
            assert resp.json()["detail"]["code"] == "NOT_PROJECT_OWNER"
    finally:
        await engine.dispose()


async def test_solo_gate_approve_without_origin_denied(tmp_path, monkeypatch):
    engine, _SessionLocal, app, (_chief, _other, proj_chief, _po) = await _setup(tmp_path, monkeypatch)
    try:
        async with _client(app) as client:
            resp = await client.post(
                f"/api/drama/projects/{proj_chief}/approvals", json=await _request_body(proj_chief),
                headers={"Origin": "http://localhost:5173"},
            )
            assert resp.status_code == 200
            record = resp.json()
            resp = await client.post(
                f"/api/drama/projects/{proj_chief}/approvals/{record['id']}/approve",
                json={"current_version": 1},
            )
            assert resp.status_code == 403
            assert resp.json()["detail"]["code"] == "SOLO_BROWSER_ORIGIN_REQUIRED"
    finally:
        await engine.dispose()


BAD_ORIGIN_VALUES = [
    "localhost:abc",
    ":99999",
    ":-1",
    "5173.evil.com",
    "http://localhost:abc",
    "http://localhost:99999",
    "http://localhost:-1",
]


async def test_solo_gate_malformed_origin_values_denied(tmp_path, monkeypatch):
    """畸形 Origin／Referer 不外洩 500：應走審計後 403。"""
    engine, SessionLocal, app, (_c, _o, proj_chief, _p) = await _setup(tmp_path, monkeypatch)
    try:
        async with _client(app) as client:
            for value in BAD_ORIGIN_VALUES:
                resp = await client.post(
                    f"/api/drama/projects/{proj_chief}/approvals",
                    json=await _request_body(proj_chief),
                    headers={"Origin": value},
                )
                assert resp.status_code == 403, (value, resp.status_code, resp.text)
                assert resp.json()["detail"]["code"] == "SOLO_BROWSER_ORIGIN_REQUIRED", value
            # 無 Origin、畸形 Referer
            resp = await client.post(
                f"/api/drama/projects/{proj_chief}/approvals",
                json=await _request_body(proj_chief),
                headers={"Referer": "http://localhost:abc"},
            )
            assert resp.status_code == 403
            assert resp.json()["detail"]["code"] == "SOLO_BROWSER_ORIGIN_REQUIRED"
    finally:
        await engine.dispose()


async def test_solo_gate_bad_origin_with_good_referer_denied(tmp_path, monkeypatch):
    """Origin 存在時以 Origin 為準：壞 Origin 即使 Referer 合法也 403。"""
    engine, SessionLocal, app, (_c, _o, proj_chief, _p) = await _setup(tmp_path, monkeypatch)
    try:
        async with _client(app) as client:
            resp = await client.post(
                f"/api/drama/projects/{proj_chief}/approvals",
                json=await _request_body(proj_chief),
                headers={"Origin": "http://evil.example:5173", "Referer": "http://localhost:5173/d"},
            )
            assert resp.status_code == 403
            assert resp.json()["detail"]["code"] == "SOLO_BROWSER_ORIGIN_REQUIRED"
    finally:
        await engine.dispose()


async def test_solo_gate_referer_only_external_denied(tmp_path, monkeypatch):
    """Referer-only 外站：無 Origin 才看 Referer，外站 Referer 一律 403。"""
    engine, SessionLocal, app, (_c, _o, proj_chief, _p) = await _setup(tmp_path, monkeypatch)
    try:
        async with _client(app) as client:
            resp = await client.post(
                f"/api/drama/projects/{proj_chief}/approvals",
                json=await _request_body(proj_chief),
                headers={"Referer": "https://evil.com/"},
            )
            assert resp.status_code == 403
            assert resp.json()["detail"]["code"] == "SOLO_BROWSER_ORIGIN_REQUIRED"
    finally:
        await engine.dispose()


async def test_solo_gate_non_http_scheme_origin_denied(tmp_path, monkeypatch):
    """非 http/https scheme 的 Origin：即使 host/port 正確也不算瀏覽器來源。"""
    engine, SessionLocal, app, (_c, _o, proj_chief, _p) = await _setup(tmp_path, monkeypatch)
    try:
        async with _client(app) as client:
            resp = await client.post(
                f"/api/drama/projects/{proj_chief}/approvals",
                json=await _request_body(proj_chief),
                headers={"Origin": "ftp://localhost:5173"},
            )
            assert resp.status_code == 403
            assert resp.json()["detail"]["code"] == "SOLO_BROWSER_ORIGIN_REQUIRED"
    finally:
        await engine.dispose()


async def test_solo_gate_empty_or_null_origin_with_good_referer_denied(tmp_path, monkeypatch):
    """T3：空字串／'null' Origin 視為已帶 Origin（以 Origin 為準），
    即使 Referer 合法也 403，不得回落 Referer。"""
    engine, _SessionLocal, app, (_c, _o, proj_chief, _p) = await _setup(tmp_path, monkeypatch)
    try:
        async with _client(app) as client:
            for value in ("", "null"):
                resp = await client.post(
                    f"/api/drama/projects/{proj_chief}/approvals",
                    json=await _request_body(proj_chief),
                    headers={"Origin": value, "Referer": "http://localhost:5173/d"},
                )
                assert resp.status_code == 403, (value, resp.status_code, resp.text)
                assert resp.json()["detail"]["code"] == "SOLO_BROWSER_ORIGIN_REQUIRED", value
    finally:
        await engine.dispose()


async def test_solo_gate_audit_origin_truncated_to_512(tmp_path, monkeypatch):
    """審計表 origin 寫入前截斷至 512。"""
    engine, SessionLocal, app, (_c, _o, proj_chief, _p) = await _setup(tmp_path, monkeypatch)
    long_origin = "http://evil.example/" + "x" * 600
    try:
        async with _client(app) as client:
            resp = await client.post(
                f"/api/drama/projects/{proj_chief}/approvals",
                json=await _request_body(proj_chief),
                headers={"Origin": long_origin},
            )
            assert resp.status_code == 403
        async with SessionLocal() as db:
            count = await db.scalar(select(func.count()).select_from(ApprovalAuditEvent))
            assert count == 1
            events = (await db.scalars(select(ApprovalAuditEvent))).all()
            assert len(events) == 1
            assert events[0].origin == long_origin[:512]
    finally:
        await engine.dispose()
