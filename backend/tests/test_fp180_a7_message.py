"""FP180-A7-COMPLETE：assemble 送審閘門訊息的浮點顯示（只追加）。

判斷仍用精確總長；訊息只做 2 位四捨五入，避免 180.00000000000003 此類顯示雜訊。
"""
from __future__ import annotations

import httpx
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import Settings
from app.database import Base, get_db
import app.models_agent_mcp  # noqa: F401
import app.models_printfilm_studio  # noqa: F401
import app.models_teams  # noqa: F401  # N1：單檔執行需註冊 teams 表（Base FK 解析）
from app.models import User
from app.models_drama import DramaProject
from app.models_printfilm_studio import PrintfilmStudioCanvasDocument
from app.printfilm_studio.canvas.codec import encode_canvas_document
from app.printfilm_studio.production_routes import router as prod_router

_DUMMY_HASH = "bcrypt$$dummy-not-verified"


def _shot(shot_id: str, order: int, duration: float) -> dict:
    return {"shot_id": shot_id, "order": order, "title": f"鏡{order}", "prompt": "測試",
            "asset_ids": ["asset-dummy-01"], "execution_mode": "video",
            "approval_status": "approved", "duration": duration}


async def _setup(tmp_path, monkeypatch, shots: dict):
    from app.deps import get_current_user

    monkeypatch.setattr(
        "app.printfilm_studio.get_settings",
        lambda: Settings(_env_file=None, printfilm_studio_enabled=True),
    )
    engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'msg.db').as_posix()}", future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    async with SessionLocal() as db:
        owner = User(email="a7-msg-owner@example.com", hashed_password=_DUMMY_HASH, role="user")
        db.add(owner)
        await db.flush()
        proj = DramaProject(user_id=owner.id, title="A7 Message Project")
        db.add(proj)
        await db.flush()
        db.add(PrintfilmStudioCanvasDocument(
            project_id=proj.id,
            document=encode_canvas_document({"version": 1, "toonflowCanvas": True, "nodes": [],
                                            "edges": [], "viewport": {"x": 0, "y": 0, "zoom": 1},
                                            "production": {"shots": shots}}),
            document_version=1, created_by=owner.id, updated_by=owner.id,
        ))
        await db.commit()
        proj_id = proj.id

    app = FastAPI()
    app.include_router(prod_router, prefix="/api")

    async def _override_get_db():
        async with SessionLocal() as session:
            yield session

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_current_user] = lambda: owner
    return engine, app, proj_id


async def test_assemble_gap_message_rounds_float_noise(tmp_path, monkeypatch):
    shots = {
        "shot-01": _shot("shot-01", 1, 60),
        "shot-02": _shot("shot-02", 2, 60),
        "shot-03": _shot("shot-03", 3, 60.00000000000001),
    }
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
            message = detail["message"]
            assert "180.0" in message
            assert "1.0" in message
            # 浮點累加雜訊不得出現在訊息
            assert "180.00000000000003" not in message
            assert "1.4210854715202004e-14" not in message
    finally:
        await engine.dispose()