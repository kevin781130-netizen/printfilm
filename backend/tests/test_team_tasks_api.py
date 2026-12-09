"""The unified task list honors the central frontend workspace header."""
from unittest.mock import AsyncMock
import httpx
import pytest
from fastapi import FastAPI
from app.api import tasks
from app.database import get_db
from app.deps import get_current_user
from app.models import User


@pytest.mark.asyncio
@pytest.mark.parametrize("query,header,expected", [("", "91", 410), ("?team_id=91", None, 410), ("", None, 200)])
async def test_task_list_resolves_workspace_header(monkeypatch, query, header, expected):
    """独立团队已停用：带团队空间头/参数一律 410，个人空间照常列出。"""
    app = FastAPI()
    app.include_router(tasks.router)
    async def db():
        yield object()
    app.dependency_overrides[get_db] = db
    app.dependency_overrides[get_current_user] = lambda: User(id=1)
    listing = AsyncMock(return_value=([], 0))
    monkeypatch.setattr(tasks, "list_tasks_for_user", listing)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        response = await client.get("/tasks" + query, headers={"X-Team-Id": header} if header else {})
    assert response.status_code == expected
    if expected == 200:
        assert listing.await_args.kwargs["team_id"] is None
    else:
        listing.assert_not_awaited()


@pytest.mark.asyncio
async def test_task_list_rejects_inconsistent_workspace(monkeypatch):
    app = FastAPI()
    app.include_router(tasks.router)
    async def db():
        yield object()
    app.dependency_overrides[get_db] = db
    app.dependency_overrides[get_current_user] = lambda: User(id=1)
    listing = AsyncMock(return_value=([], 0))
    monkeypatch.setattr(tasks, "list_tasks_for_user", listing)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        response = await client.get("/tasks?team_id=92", headers={"X-Team-Id": "91"})
    assert response.status_code == 410  # 团队空间整体停用，不再区分头与参数是否一致
    listing.assert_not_awaited()
