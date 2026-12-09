"""独立团队停用后的现行合同（efbafa9）：团队空间一律 410，成员不得代发任务，费用只归发起人。

旧的团队协作用例（成员代发、团队钱包、编辑锁、团队空间隔离）断言的是已下线行为，
它们被显式标记为 skip 并指向本文件；这里覆盖停用后仍必须成立的边界。
"""
import httpx
import pytest
from fastapi import FastAPI

from app.api import tasks
from app.api.retired_teams import router as retired_router
from app.deps import get_current_user
from app.models import User
from app.models_drama import DramaAsset, DramaProject
from app.schemas_tasks import TaskCreateRequest
from app.services.tasks.service import _validate_task_scope
from conftest import make_user


@pytest.mark.asyncio
@pytest.mark.parametrize("method,path", [
    ("GET", "/teams"), ("POST", "/teams"), ("GET", "/teams/1/members"),
    ("DELETE", "/teams/1"), ("GET", "/team-invitations"), ("POST", "/team-invitations/abc/accept"),
])
async def test_team_routes_are_gone_for_authenticated_users(method, path):
    app = FastAPI()
    app.include_router(retired_router)
    app.dependency_overrides[get_current_user] = lambda: User(id=1)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        response = await client.request(method, path)
    assert response.status_code == 410
    assert "独立团队已停用" in response.json()["detail"]


@pytest.mark.asyncio
async def test_team_routes_still_require_login():
    app = FastAPI()
    app.include_router(retired_router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        assert (await client.get("/teams")).status_code in {401, 403}


@pytest.mark.asyncio
@pytest.mark.parametrize("path,headers", [
    ("/tasks/generations?team_id=5", {}), ("/tasks/generations", {"X-Team-Id": "5"}),
])
async def test_generation_history_rejects_team_workspace(path, headers):
    app = FastAPI()
    app.include_router(tasks.router)
    app.dependency_overrides[get_current_user] = lambda: User(id=1)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
        assert (await client.get(path, headers=headers)).status_code == 410


@pytest.mark.asyncio
async def test_task_scope_owner_ok_member_and_explicit_team_rejected(db_session):
    owner = await make_user(db_session)
    other = await make_user(db_session)
    project = DramaProject(user_id=owner.id, title="Owned")
    db_session.add(project)
    await db_session.flush()
    asset = DramaAsset(project_id=project.id, name="角色", type="character")
    db_session.add(asset)
    await db_session.flush()

    body = TaskCreateRequest(task_type="asset_image", asset_id=asset.id)
    await _validate_task_scope(db_session, owner, body)
    assert body.drama_project_id == project.id and body.team_id is None

    with pytest.raises(ValueError, match="无权限"):
        await _validate_task_scope(db_session, other, TaskCreateRequest(task_type="asset_image", asset_id=asset.id))
    with pytest.raises(ValueError, match="独立团队已停用"):
        await _validate_task_scope(db_session, owner, TaskCreateRequest(task_type="asset_image", asset_id=asset.id, team_id=1))
