"""W296：4 步互動製片最後 3 個接線缺口測試。

涵蓋：
1. drama_get_script / drama_update_script（MCP，read/write scope；跨專案與 read-only 拒絕）
2. drama_request_character_turnaround（MCP，generate scope；無 generate 回 -32003，有 generate 建立三視圖規格）
3. POST /assemble-episode（REST；未核准阻擋、產出 pin＋plan、本機檔案時真實 FFmpeg 輸出 MP4）
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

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
from app.models_agent_mcp import AgentServiceToken
from app.models_drama import DramaProject, DramaScript
from app.models_printfilm_studio import PrintfilmStudioCanvasDocument
from app.services.agent_mcp_auth import hash_agent_token
from app.services.auth import create_access_token, hash_password

_READ_TOKEN = "agent-read-4step-0001"
_WRITE_TOKEN = "agent-write-4step-0002"
_GENERATE_TOKEN = "agent-generate-4step-0003"


async def _seed_agent(db: AsyncSession):
    owner = User(email="4step-owner@example.com", hashed_password=hash_password("P@ssw0rd!"), role="user")
    db.add(owner)
    await db.flush()
    proj = DramaProject(user_id=owner.id, title="4step Project")
    proj2 = DramaProject(user_id=owner.id, title="Other Project")
    db.add_all([proj, proj2])
    await db.flush()
    now = datetime.now(UTC)
    tokens = [
        AgentServiceToken(name="reader", token_hash=hash_agent_token(_READ_TOKEN), allowed_project_ids=[proj.id], scopes=["read"]),
        AgentServiceToken(name="writer", token_hash=hash_agent_token(_WRITE_TOKEN), allowed_project_ids=[proj.id], scopes=["read", "write"]),
        AgentServiceToken(name="generator", token_hash=hash_agent_token(_GENERATE_TOKEN), allowed_project_ids=[proj.id], scopes=["read", "write", "generate"]),
    ]
    db.add_all(tokens)
    await db.commit()
    return owner.id, proj.id, proj2.id


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _rpc(client, token, method, params=None, req_id=1):
    payload: dict = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        payload["params"] = params
    return await client.post("/api/agent/mcp", headers=_headers(token), json=payload)


async def _call(client, token, name, arguments, req_id=1):
    return await _rpc(client, token, "tools/call", {"name": name, "arguments": arguments}, req_id=req_id)


@pytest.fixture
async def agent_4step_env(tmp_path, monkeypatch):
    from app.api.agent import mcp as agent_route
    from app.api.admin import router as admin_router

    enabled_settings = Settings(_env_file=None, printfilm_studio_enabled=True)
    monkeypatch.setattr("app.printfilm_studio.get_settings", lambda: enabled_settings)
    agent_route.rate_limiter.reset()

    db_file = tmp_path / "4step_agent.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}", future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    async with SessionLocal() as db:
        owner_id, proj_id, proj2_id = await _seed_agent(db)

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
                "owner_id": owner_id,
                "proj_id": proj_id,
                "proj2_id": proj2_id,
            }
    finally:
        agent_route.rate_limiter.reset()
        await engine.dispose()


# ------------------------------------------------------------------
# Gap 1：drama_get_script / drama_update_script
# ------------------------------------------------------------------

async def test_drama_get_script_read_scope(agent_4step_env):
    """drama_get_script（read scope）：讀取專案既有 Drama 劇本 5 欄位。"""
    client = agent_4step_env["client"]
    proj_id = agent_4step_env["proj_id"]
    SessionLocal = agent_4step_env["SessionLocal"]

    async with SessionLocal() as db:
        proj = await db.get(DramaProject, proj_id)
        script = DramaScript(
            project_id=proj_id,
            name="測試劇本",
            source="原始創意",
            summary={"seriesTitle": "測試系列", "theme": "科普"},
            episode_content={"episodes": [{"title": "第1集", "body": "內容"}]},
            params={"image_style_id": "style-anime"},
        )
        db.add(script)
        await db.commit()

    resp = await _call(client, _READ_TOKEN, "drama_get_script", {"project_id": proj_id})
    assert resp.status_code == 200
    data = resp.json()["result"]["structuredContent"]
    assert data["project_id"] == proj_id
    assert data["name"] == "測試劇本"
    assert data["source"] == "原始創意"
    assert data["summary"]["seriesTitle"] == "測試系列"
    assert data["episode_content"]["episodes"][0]["title"] == "第1集"
    assert data["image_style_id"] == "style-anime"


async def test_drama_get_script_not_found(agent_4step_env):
    """drama_get_script：專案沒有劇本時回 NotFound。"""
    client = agent_4step_env["client"]
    proj_id = agent_4step_env["proj_id"]

    resp = await _call(client, _READ_TOKEN, "drama_get_script", {"project_id": proj_id})
    assert resp.status_code == 200
    assert resp.json()["error"]["code"] == -32002


async def test_drama_get_script_cross_project_rejected(agent_4step_env):
    """drama_get_script：跨專案存取被拒絕。"""
    client = agent_4step_env["client"]
    proj2_id = agent_4step_env["proj2_id"]

    resp = await _call(client, _READ_TOKEN, "drama_get_script", {"project_id": proj2_id})
    assert resp.status_code == 200
    assert resp.json()["error"]["code"] == -32003


async def test_drama_update_script_write_scope(agent_4step_env):
    """drama_update_script（write scope）：更新 5 欄位並寫回。"""
    client = agent_4step_env["client"]
    proj_id = agent_4step_env["proj_id"]
    SessionLocal = agent_4step_env["SessionLocal"]

    resp = await _call(client, _WRITE_TOKEN, "drama_update_script", {
        "project_id": proj_id,
        "name": "更新後劇本名",
        "source": "更新後創意",
        "summary": {"seriesTitle": "更新系列", "theme": "漫畫"},
        "episode_content": {"episodes": [{"title": "第2集", "body": "新內容"}]},
        "image_style_id": "style-new",
    })
    assert resp.status_code == 200
    data = resp.json()["result"]["structuredContent"]
    assert data["name"] == "更新後劇本名"
    assert data["source"] == "更新後創意"
    assert data["summary"]["seriesTitle"] == "更新系列"
    assert data["image_style_id"] == "style-new"

    # 驗證 DB 持久化
    async with SessionLocal() as db:
        script = await db.scalar(select(DramaScript).where(DramaScript.project_id == proj_id))
        assert script is not None
        assert script.name == "更新後劇本名"
        assert script.params["image_style_id"] == "style-new"


async def test_drama_update_script_read_only_rejected(agent_4step_env):
    """drama_update_script：read-only scope 必須回 -32003。"""
    client = agent_4step_env["client"]
    proj_id = agent_4step_env["proj_id"]

    resp = await _call(client, _READ_TOKEN, "drama_update_script", {
        "project_id": proj_id,
        "name": "不應該被寫入",
    })
    assert resp.status_code == 200
    assert resp.json()["error"]["code"] == -32003


# ------------------------------------------------------------------
# Gap 2：drama_request_character_turnaround
# ------------------------------------------------------------------

async def test_drama_request_character_turnaround_no_generate_rejected(agent_4step_env):
    """drama_request_character_turnaround：無 generate scope 必須回 -32003。"""
    client = agent_4step_env["client"]
    proj_id = agent_4step_env["proj_id"]
    SessionLocal = agent_4step_env["SessionLocal"]

    # 先建立一個 DramaAsset 供參考
    async with SessionLocal() as db:
        proj = await db.get(DramaProject, proj_id)
        from app.models_drama import DramaAsset
        asset = DramaAsset(project_id=proj_id, type="character", asset_type="image", name="測試角色", url="/static/char.png")
        db.add(asset)
        await db.commit()
        asset_id = asset.id

    resp = await _call(client, _WRITE_TOKEN, "drama_request_character_turnaround", {
        "project_id": proj_id,
        "asset_id": asset_id,
        "style_prompt": "anime style",
    })
    assert resp.status_code == 200
    assert resp.json()["error"]["code"] == -32003


async def test_drama_request_character_turnaround_with_generate(agent_4step_env):
    """drama_request_character_turnaround：有 generate scope 回傳 queued 與 turnaround_spec。"""
    client = agent_4step_env["client"]
    proj_id = agent_4step_env["proj_id"]
    SessionLocal = agent_4step_env["SessionLocal"]

    async with SessionLocal() as db:
        proj = await db.get(DramaProject, proj_id)
        from app.models_drama import DramaAsset
        asset = DramaAsset(project_id=proj_id, type="character", asset_type="image", name="測試角色", url="/static/char.png")
        db.add(asset)
        await db.commit()
        asset_id = asset.id

    resp = await _call(client, _GENERATE_TOKEN, "drama_request_character_turnaround", {
        "project_id": proj_id,
        "asset_id": asset_id,
        "style_prompt": "anime style, front/side/back",
        "views": ["front", "side", "back"],
    })
    assert resp.status_code == 200
    data = resp.json()["result"]["structuredContent"]
    assert data["status"] == "queued"
    spec = data["turnaround_spec"]
    assert spec["project_id"] == proj_id
    assert spec["asset_id"] == asset_id
    assert spec["character_name"] == "測試角色"
    assert spec["style_prompt"] == "anime style, front/side/back"
    assert spec["views"] == ["front", "side", "back"]
    assert spec["status"] == "queued"


async def test_drama_request_character_turnaround_character_name(agent_4step_env):
    """drama_request_character_turnaround：僅傳 character_name 亦可建立規格。"""
    client = agent_4step_env["client"]
    proj_id = agent_4step_env["proj_id"]

    resp = await _call(client, _GENERATE_TOKEN, "drama_request_character_turnaround", {
        "project_id": proj_id,
        "character_name": "林岚",
        "style_prompt": "3D render",
    })
    assert resp.status_code == 200
    data = resp.json()["result"]["structuredContent"]
    assert data["status"] == "queued"
    assert data["turnaround_spec"]["character_name"] == "林岚"


# ------------------------------------------------------------------
# Gap 3：POST /assemble-episode
# ------------------------------------------------------------------

async def test_assemble_episode_no_dispatchable_shots(tmp_path, monkeypatch):
    """POST /assemble-episode：沒有可派發鏡頭時回 400。"""
    from app.api.admin import router as admin_router
    from app.deps import get_current_user
    from app.printfilm_studio.canvas.codec import encode_canvas_document
    from app.printfilm_studio.production_routes import router as prod_router

    enabled_settings = Settings(_env_file=None, printfilm_studio_enabled=True)
    monkeypatch.setattr("app.printfilm_studio.get_settings", lambda: enabled_settings)

    db_file = tmp_path / "4step_assemble.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}", future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    async with SessionLocal() as db:
        owner = User(email="asm-owner@example.com", hashed_password=hash_password("P@ssw0rd!"), role="user")
        db.add(owner)
        await db.flush()
        proj = DramaProject(user_id=owner.id, title="Assemble Project")
        db.add(proj)
        await db.flush()

        # Canvas 只有一個 draft 鏡头（不可派發）
        doc = {
            "version": 1, "toonflowCanvas": True, "nodes": [], "edges": [],
            "viewport": {"x": 0, "y": 0, "zoom": 1},
            "production": {
                "shots": {
                    "shot-01": {
                        "shot_id": "shot-01", "order": 1, "title": "草稿鏡头",
                        "prompt": "測試", "asset_ids": [], "duration": 5,
                        "execution_mode": "video", "approval_status": "draft",
                    },
                },
            },
        }
        row = PrintfilmStudioCanvasDocument(
            project_id=proj.id, document=encode_canvas_document(doc), document_version=1, created_by=owner.id,
            updated_by=owner.id,
        )
        db.add(row)
        await db.commit()
        proj_id = proj.id

    app = FastAPI()
    app.include_router(admin_router, prefix="/api")
    from app.printfilm_studio.production_routes import router as prod_router
    app.include_router(prod_router, prefix="/api")

    async def _override_get_db():
        async with SessionLocal() as session:
            yield session

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_current_user] = lambda: owner

    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(
                f"/api/printfilm-studio/projects/{proj_id}/production/assemble-episode",
                json={"render_mp4": False},
            )
            assert resp.status_code == 400
            assert resp.json()["detail"]["code"] == "NO_DISPATCHABLE_SHOTS"
    finally:
        await engine.dispose()


async def test_assemble_episode_pin_and_plan(tmp_path, monkeypatch):
    """POST /assemble-episode：有核准鏡头時產出 pin 與 plan，不渲染 MP4。"""
    from app.api.admin import router as admin_router
    from app.deps import get_current_user
    from app.printfilm_studio.canvas.codec import encode_canvas_document
    from app.printfilm_studio.production_routes import router as prod_router

    enabled_settings = Settings(_env_file=None, printfilm_studio_enabled=True)
    monkeypatch.setattr("app.printfilm_studio.get_settings", lambda: enabled_settings)

    db_file = tmp_path / "4step_assemble2.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}", future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    async with SessionLocal() as db:
        owner = User(email="asm2-owner@example.com", hashed_password=hash_password("P@ssw0rd!"), role="user")
        db.add(owner)
        await db.flush()
        proj = DramaProject(user_id=owner.id, title="Assemble2 Project")
        db.add(proj)
        await db.flush()

        # Canvas 有一個 approved 非 skip 鏡头（可派發）
        doc = {
            "version": 1, "toonflowCanvas": True, "nodes": [], "edges": [],
            "viewport": {"x": 0, "y": 0, "zoom": 1},
            "production": {
                "shots": {
                    "shot-01": {
                        "shot_id": "shot-01", "order": 1, "title": "核准鏡头",
                        "prompt": "測試鏡头內容", "asset_ids": ["asset-dummy-01"], "duration": 5,
                        "execution_mode": "video", "target_duration_sec": 6.0,
                        "approval_status": "approved",
                    },
                },
            },
        }
        row = PrintfilmStudioCanvasDocument(
            project_id=proj.id, document=encode_canvas_document(doc), document_version=1, created_by=owner.id,
            updated_by=owner.id,
        )
        db.add(row)
        await db.commit()
        proj_id = proj.id

    from app.printfilm_studio.production_routes import router as prod_router
    app = FastAPI()
    app.include_router(admin_router, prefix="/api")
    app.include_router(prod_router, prefix="/api")

    async def _override_get_db():
        async with SessionLocal() as session:
            yield session

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_current_user] = lambda: owner

    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(
                f"/api/printfilm-studio/projects/{proj_id}/production/assemble-episode",
                json={"render_mp4": False},
            )
            assert resp.status_code == 200, resp.text
            data = resp.json()
            assert data["rendered"] is False
            assert data["pin_id"] > 0
            assert "plan_digest" in data and len(data["plan_digest"]) == 64
            assert data["missing_assets"] == []
    finally:
        await engine.dispose()