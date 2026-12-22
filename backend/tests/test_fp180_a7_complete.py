"""FP180-A7-COMPLETE：REST 兩階段與 MCP 確認閘的整合測試（只追加）。

使用真實 AsyncSession（aiosqlite 檔案庫）與既有路由測試慣例（httpx.ASGITransport +
dependency_overrides），不以假物件代替 DB。涵蓋：
1) plan 預覽不寫庫（DramaScript 零新增）
2) commit 寫庫並讀回片段總長 ≥ 181
3) 重複 commit → 409 PREPROD_PLAN_ALREADY_EXISTS
4) 並發 commit 僅一個成功、其餘 409 且回滾
5) LLM 失敗 → 422 LLM_CALL_FAILED 且不洩漏內部訊息
6) 非 owner／非 team member → 403 且不得進入 plan／commit 邏輯
7) MCP preprod_commit 缺 confirm=true 被拒
"""
from __future__ import annotations

import asyncio
import json

import httpx
from fastapi import FastAPI
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import Settings
from app.database import Base, get_db
import app.models_agent_mcp  # noqa: F401
import app.models_drama  # noqa: F401
import app.models_printfilm_studio  # noqa: F401
import app.models_teams  # noqa: F401
from app.models import User
from app.models_drama import DramaProject, DramaScript
from app.printfilm_studio.production_routes import router as prod_router

_DUMMY_HASH = "bcrypt$$dummy-not-verified"
MIN_TOTAL = 181


def _plan(total: int = MIN_TOTAL + 1, fmt: str = "short_drama") -> dict:
    half = total // 2
    shots = [
        {"order": 1, "duration_sec": half, "dialogue": "甲：你好"},
        {"order": 2, "duration_sec": total - half, "dialogue": "乙：안녕"},
    ]
    return {
        "title": "測試計畫",
        "characters": [{"name": "甲", "role": "主角", "voice_requirement": ""}],
        "scenes": [{"name": "場景一", "description": "室内"}],
        "shots": shots,
    }


async def _setup(tmp_path, monkeypatch, owner: User, other: User | None = None):
    from app.deps import get_current_user

    monkeypatch.setattr(
        "app.printfilm_studio.get_settings",
        lambda: Settings(_env_file=None, printfilm_studio_enabled=True),
    )
    db_file = tmp_path / "a7_complete.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}", future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    async with SessionLocal() as db:
        db.add(owner)
        if other is not None:
            db.add(other)
        await db.flush()
        proj = DramaProject(user_id=owner.id, title="A7 Complete Project")
        db.add(proj)
        await db.flush()
        proj_id = proj.id
        await db.commit()

    app = FastAPI()
    app.include_router(prod_router, prefix="/api")

    async def _override_get_db():
        async with SessionLocal() as session:
            yield session

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_current_user] = lambda: owner
    return engine, app, proj_id, SessionLocal


async def _count_scripts(SessionLocal, proj_id: int) -> int:
    async with SessionLocal() as db:
        return int(await db.scalar(
            select(func.count()).select_from(DramaScript).where(DramaScript.project_id == proj_id)
        ) or 0)


async def _fragment_total(SessionLocal, proj_id: int) -> int:
    from app.models_drama import DramaEpisode, DramaEpisodeFragment

    async with SessionLocal() as db:
        total = await db.scalar(
            select(func.coalesce(func.sum(DramaEpisodeFragment.duration_sec), 0))
            .join(DramaEpisode, DramaEpisodeFragment.episode_id == DramaEpisode.id)
            .where(DramaEpisode.project_id == proj_id)
        )
        return int(total or 0)


def _patch_llm(monkeypatch, *, reply: str | None = None, error: Exception | None = None):
    from app.services import llm_client

    async def _fake(*args, **kwargs):
        if error is not None:
            raise error
        return reply if reply is not None else json.dumps(_plan(), ensure_ascii=False)

    monkeypatch.setattr(llm_client, "chat_completions", _fake)


async def test_preview_does_not_write(tmp_path, monkeypatch):
    owner = User(email="a7-owner@example.com", hashed_password=_DUMMY_HASH, role="user")
    engine, app, proj_id, SessionLocal = await _setup(tmp_path, monkeypatch, owner)
    try:
        _patch_llm(monkeypatch)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(
                f"/api/printfilm-studio/projects/{proj_id}/preprod/plan",
                json={"idea": "一句構想", "format": "short_drama"},
            )
            assert resp.status_code == 200, resp.text
            body = resp.json()
            assert body["status"] == "ok"
            assert body["plan"]["shots"]
            assert await _count_scripts(SessionLocal, proj_id) == 0
    finally:
        await engine.dispose()


async def test_commit_writes_and_persists(tmp_path, monkeypatch):
    owner = User(email="a7-owner2@example.com", hashed_password=_DUMMY_HASH, role="user")
    engine, app, proj_id, SessionLocal = await _setup(tmp_path, monkeypatch, owner)
    try:
        _patch_llm(monkeypatch)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            preview = await client.post(
                f"/api/printfilm-studio/projects/{proj_id}/preprod/plan",
                json={"idea": "一句構想", "format": "short_drama"},
            )
            plan = preview.json()["plan"]
            resp = await client.post(
                f"/api/printfilm-studio/projects/{proj_id}/preprod/plan/commit",
                json={"plan": plan},
            )
            assert resp.status_code == 200, resp.text
            body = resp.json()
            assert body["status"] == "committed"
            assert body["total_sec"] >= MIN_TOTAL
            assert await _count_scripts(SessionLocal, proj_id) == 1
            assert await _fragment_total(SessionLocal, proj_id) >= MIN_TOTAL
    finally:
        await engine.dispose()


async def test_duplicate_commit_returns_409(tmp_path, monkeypatch):
    owner = User(email="a7-owner3@example.com", hashed_password=_DUMMY_HASH, role="user")
    engine, app, proj_id, SessionLocal = await _setup(tmp_path, monkeypatch, owner)
    try:
        _patch_llm(monkeypatch)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            plan = (await client.post(
                f"/api/printfilm-studio/projects/{proj_id}/preprod/plan",
                json={"idea": "一句構想", "format": "short_drama"},
            )).json()["plan"]
            first = await client.post(
                f"/api/printfilm-studio/projects/{proj_id}/preprod/plan/commit", json={"plan": plan}
            )
            assert first.status_code == 200
            second = await client.post(
                f"/api/printfilm-studio/projects/{proj_id}/preprod/plan/commit", json={"plan": plan}
            )
            assert second.status_code == 409
            assert second.json()["detail"]["code"] == "PREPROD_PLAN_ALREADY_EXISTS"
            assert await _count_scripts(SessionLocal, proj_id) == 1
    finally:
        await engine.dispose()


async def test_concurrent_commit_one_success_others_409(tmp_path, monkeypatch):
    owner = User(email="a7-owner4@example.com", hashed_password=_DUMMY_HASH, role="user")
    engine, app, proj_id, SessionLocal = await _setup(tmp_path, monkeypatch, owner)
    try:
        _patch_llm(monkeypatch)
        transport = httpx.ASGITransport(app=app)
        plan = dict(_plan(), format="short_drama", format_label="短劇", aspect_ratio="16:9")
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            results = await asyncio.gather(
                client.post(f"/api/printfilm-studio/projects/{proj_id}/preprod/plan/commit",
                            json={"plan": plan}),
                client.post(f"/api/printfilm-studio/projects/{proj_id}/preprod/plan/commit",
                            json={"plan": plan}),
            )
            codes = sorted(r.status_code for r in results)
            assert codes[0] == 200, [r.text for r in results]
            assert codes[1] == 409, [r.text for r in results]
            # 失敗的一方必須已 rollback：計畫只寫入一次
            assert await _count_scripts(SessionLocal, proj_id) == 1
    finally:
        await engine.dispose()


async def test_llm_failure_returns_generic_code(tmp_path, monkeypatch):
    owner = User(email="a7-owner5@example.com", hashed_password=_DUMMY_HASH, role="user")
    engine, app, proj_id, SessionLocal = await _setup(tmp_path, monkeypatch, owner)
    try:
        _patch_llm(monkeypatch, error=RuntimeError("SECRET_INTERNAL_DETAIL_123"))
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post(
                f"/api/printfilm-studio/projects/{proj_id}/preprod/plan",
                json={"idea": "一句構想", "format": "short_drama"},
            )
            assert resp.status_code == 422
            detail = resp.json()["detail"]
            assert detail["code"] == "LLM_CALL_FAILED"
            assert "SECRET_INTERNAL_DETAIL_123" not in json.dumps(detail, ensure_ascii=False)
    finally:
        await engine.dispose()


async def test_unauthorized_cannot_preview_or_commit(tmp_path, monkeypatch):
    owner = User(email="a7-owner6@example.com", hashed_password=_DUMMY_HASH, role="user")
    other = User(email="a7-other@example.com", hashed_password=_DUMMY_HASH, role="user")
    engine, app, proj_id, SessionLocal = await _setup(tmp_path, monkeypatch, owner, other)
    try:
        _patch_llm(monkeypatch)
        from app.deps import get_current_user

        app.dependency_overrides[get_current_user] = lambda: other
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            preview = await client.post(
                f"/api/printfilm-studio/projects/{proj_id}/preprod/plan",
                json={"idea": "一句構想", "format": "short_drama"},
            )
            assert preview.status_code in (403, 404)
            commit = await client.post(
                f"/api/printfilm-studio/projects/{proj_id}/preprod/plan/commit",
                json={"plan": _plan()},
            )
            assert commit.status_code in (403, 404)
        assert await _count_scripts(SessionLocal, proj_id) == 0
    finally:
        await engine.dispose()


async def test_mcp_commit_requires_confirm():
    from app.printfilm_studio.mcp_server import UniversalDirectorMcpServer

    class _Auth:
        def require_write(self, name):  # noqa: D401
            return None

        def require_generate(self, name):  # noqa: D401
            return None

        def require_project(self, project_id):  # noqa: D401
            return None

    async def _service(action, args):
        return {"action": action, "args": args}

    server = UniversalDirectorMcpServer(lambda project_id: _raise(), project_data_service=_service)
    try:
        await server.call_tool(_Auth(), "preprod_commit",
                              {"project_id": 1, "plan": _plan(), "confirm": False})
        raise AssertionError("confirm=False 應被拒")
    except ValueError as exc:
        assert "CONFIRM_REQUIRED" in str(exc)
    # confirm=true 才轉派（驗證 routing，不假裝宿主已實作）
    result = await server.call_tool(_Auth(), "preprod_commit",
                                   {"project_id": 1, "plan": _plan(), "confirm": True})
    assert result["action"] == "preprod_commit"


async def _raise(project_id):
    raise AssertionError("canvas_resolver 不應在此被呼叫")