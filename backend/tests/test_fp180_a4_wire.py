"""FP180-A4-WIRE：preprod_budget 接入 assemble-episode 送審閘門（只追加）。

涵蓋：總長足夠放行（200，誠實 rendered=false+missing_assets）、不足拒絕且訊息含缺口、
缺 duration 拒絕（PREPROD_TOTAL_LENGTH_INVALID）、render_mp4=False 不觸發閘門。
"""
from __future__ import annotations

import httpx
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import Settings
from app.database import Base, get_db
import app.models_agent_mcp  # noqa: F401
import app.models_printfilm_studio  # noqa: F401
from app.models import User
from app.models_drama import DramaProject
from app.models_printfilm_studio import PrintfilmStudioCanvasDocument
from app.printfilm_studio.canvas.codec import encode_canvas_document

# 本環境 passlib/bcrypt backend 不可用（4step 測試同因失敗，見 FP180_A4_WIRE.md）；
# 測試以常數雜湊字串建 User（get_current_user 已 override，不驗密碼）。
_DUMMY_HASH = "bcrypt$$dummy-not-verified"

MIN_TOTAL = 181


def _doc(shots: dict) -> dict:
    return {
        "version": 1, "toonflowCanvas": True, "nodes": [], "edges": [],
        "viewport": {"x": 0, "y": 0, "zoom": 1},
        "production": {"shots": shots},
    }


def _shot(shot_id: str, order: int, duration=None, **extra) -> dict:
    shot = {
        "shot_id": shot_id, "order": order, "title": f"鏡{order}",
        "prompt": "測試", "asset_ids": ["asset-dummy-01"], "execution_mode": "video",
        "approval_status": "approved",
    }
    if duration is not None:
        shot["duration"] = duration
    shot.update(extra)
    return shot


async def _setup(tmp_path, monkeypatch, shots: dict):
    from app.api.admin import router as admin_router
    from app.deps import get_current_user
    from app.printfilm_studio.production_routes import router as prod_router

    enabled_settings = Settings(_env_file=None, printfilm_studio_enabled=True)
    monkeypatch.setattr("app.printfilm_studio.get_settings", lambda: enabled_settings)

    db_file = tmp_path / "a4_wire.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}", future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    async with SessionLocal() as db:
        owner = User(email="a4wire-owner@example.com", hashed_password=_DUMMY_HASH, role="user")
        db.add(owner)
        await db.flush()
        proj = DramaProject(user_id=owner.id, title="A4 Wire Project")
        db.add(proj)
        await db.flush()
        row = PrintfilmStudioCanvasDocument(
            project_id=proj.id, document=encode_canvas_document(_doc(shots)),
            document_version=1, created_by=owner.id, updated_by=owner.id,
        )
        db.add(row)
        await db.commit()
        proj_id = proj.id

    app = FastAPI()
    app.include_router(admin_router, prefix="/api")
    app.include_router(prod_router, prefix="/api")

    async def _override_get_db():
        async with SessionLocal() as session:
            yield session

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_current_user] = lambda: owner
    return engine, app, proj_id


async def test_wire_gate_passes_when_total_sufficient(tmp_path, monkeypatch):
    shots = {"shot-01": _shot("shot-01", 1, 90.5), "shot-02": _shot("shot-02", 2, 90.5)}
    engine, app, proj_id = await _setup(tmp_path, monkeypatch, shots)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(
                f"/api/printfilm-studio/projects/{proj_id}/production/assemble-episode",
                json={"render_mp4": True},
            )
            assert resp.status_code == 200
            body = resp.json()
            assert body["rendered"] is False  # 無素材檔 → 誠實回報，不偽造渲染
            assert body["missing_assets"]
            assert body.get("pin_id")
    finally:
        await engine.dispose()


async def test_wire_gate_rejects_insufficient_total_with_gap(tmp_path, monkeypatch):
    shots = {"shot-01": _shot("shot-01", 1, 5), "shot-02": _shot("shot-02", 2, 5)}
    engine, app, proj_id = await _setup(tmp_path, monkeypatch, shots)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(
                f"/api/printfilm-studio/projects/{proj_id}/production/assemble-episode",
                json={"render_mp4": True},
            )
            assert resp.status_code == 422
            detail = resp.json()["detail"]
            assert detail["code"] == "PREPROD_TOTAL_LENGTH_INSUFFICIENT"
            assert "171" in detail["message"]  # 181 - (5+5) = 171 秒缺口
            assert "fail-closed" in detail["message"]
    finally:
        await engine.dispose()


async def test_wire_gate_rejects_missing_duration(tmp_path, monkeypatch):
    shots = {"shot-01": _shot("shot-01", 1, None)}
    engine, app, proj_id = await _setup(tmp_path, monkeypatch, shots)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(
                f"/api/printfilm-studio/projects/{proj_id}/production/assemble-episode",
                json={"render_mp4": True},
            )
            assert resp.status_code == 422
            assert resp.json()["detail"]["code"] == "PREPROD_TOTAL_LENGTH_INVALID"
    finally:
        await engine.dispose()


async def test_wire_gate_not_applied_without_render_mp4(tmp_path, monkeypatch):
    # render_mp4=False＝時間軸 pin/plan 準備，非送審 → 閘門不觸發（既有成功路徑不變）
    shots = {"shot-01": _shot("shot-01", 1, 5)}
    engine, app, proj_id = await _setup(tmp_path, monkeypatch, shots)
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(
                f"/api/printfilm-studio/projects/{proj_id}/production/assemble-episode",
                json={"render_mp4": False},
            )
            assert resp.status_code == 200
            body = resp.json()
            assert body["rendered"] is False
            assert body.get("pin_id")
    finally:
        await engine.dispose()
