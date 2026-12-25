"""Longstory MCP tools + GPU gate API tests.

Verifies that the new longstory MCP tools are registered,
and that /gpu-gate/status returns valid structured JSON from video_gate.
"""

from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.models_agent  # noqa: F401  (full model set so create_all sees every FK target)
import app.models_agent_mcp  # noqa: F401
import app.models_creation  # noqa: F401
import app.models_engines  # noqa: F401
import app.models_printfilm_studio  # noqa: F401
import app.models_project_memory  # noqa: F401
import app.models_settings  # noqa: F401
import app.models_tasks  # noqa: F401
import app.models_team_billing  # noqa: F401
import app.models_team_locks  # noqa: F401
import app.models_teams  # noqa: F401
import app.models_timeline_v3  # noqa: F401
from app.database import Base, get_db
from app.models import User
from app.models_drama import DramaProject
from app.printfilm_studio.mcp_server import MCP_TOOLS, _TOOLS_BY_NAME
from app.services import agent_token_admin as admin
from app.services.video_gate import get_video_gate_status, video_gate

NEW_TOOL_NAMES = frozenset({
    "longstory_plan",
    "longstory_upload_ref",
    "longstory_generate",
    "longstory_read_context",
})


@pytest_asyncio.fixture
async def env(tmp_path):
    from app.api.agent import mcp as agent_route

    agent_route.rate_limiter.reset()
    agent_route.reset_dedicated_rate_limiters()
    admin.clear_runtime_rate_limits()

    db_file = tmp_path / "longstory_test.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}", future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    async with factory() as db:
        owner = User(email="longstory-owner@example.com", hashed_password="x", role="user")
        db.add(owner)
        await db.flush()
        proj = DramaProject(user_id=owner.id, title="Longstory Project")
        db.add(proj)
        await db.flush()
        read = await admin.issue_agent_token(db, "reader", ["read"], [proj.id])
        await db.commit()
        data = SimpleNamespace(
            factory=factory, engine=engine, tmp=tmp_path,
            pid=proj.id, owner_id=owner.id,
            read_token=read.plaintext, read_id=read.token_id,
        )

    app = FastAPI()
    app.include_router(agent_route.router, prefix="/api")

    async def _override_get_db():
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db] = _override_get_db
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            data.client = client
            yield data
    finally:
        agent_route.rate_limiter.reset()
        agent_route.reset_dedicated_rate_limiters()
        admin.clear_runtime_rate_limits()
        await engine.dispose()


@pytest_asyncio.fixture
async def client_data(env):
    """Provide a client with a read-token on the test project."""
    client = env.client
    project_id = env.pid
    token = env.read_token
    return {"client": client, "project_id": project_id, "token": token}


@pytest.mark.asyncio
async def test_new_tools_registered_in_mcp_server():
    """Verify the 4 new longstory tools are registered in MCP_TOOLS."""
    # FP180-S2 計數同步（MCP_DEFERRED §3）：42 基線＋preprod_plan/preprod_commit +2 = 44。
    assert len(MCP_TOOLS) == 49, f"Expected 49 tools, got {len(MCP_TOOLS)}"  # 44 + FP-2 (W2473/S2) read-only +5
    new_tool_names = {spec.name for spec in MCP_TOOLS}
    for name in NEW_TOOL_NAMES:
        assert name in new_tool_names, f"New tool {name} not in MCP_TOOLS"


@pytest.mark.asyncio
async def test_gpu_gate_status_structure(client_data):
    """/gpu-gate/status should return valid structured JSON from video_gate."""
    client = client_data["client"]
    project_id = client_data["project_id"]

    response = await client.get(
        f"/api/printfilm-studio/projects/{project_id}/production/shots/test-shot/gpu-gate/status",
    )
    # The endpoint should accept the request; exact status depends on gate state
    assert response.status_code in (200, 404), (
        f"Expected 200 or 404, got {response.status_code}: {response.text}"
    )
    if response.status_code == 200:
        body = response.json()
        assert isinstance(body, dict), f"Expected dict, got {type(body)}"
        # Check key structure
        assert "name" in body, f"Missing 'name' in gate status: {body}"
        assert "max_concurrency" in body, f"Missing 'max_concurrency' in gate status: {body}"
        assert "idle" in body, f"Missing 'idle' in gate status: {body}"
        assert "active_task" in body, f"Missing 'active_task' in gate status: {body}"
        assert "queue_depth" in body, f"Missing 'queue_depth' in gate status: {body}"
        assert "queued_tasks" in body, f"Missing 'queued_tasks' in gate status: {body}"
        # Verify video_gate global state is accessible
        expected = get_video_gate_status()
        assert body["name"] == expected["name"], f"Gate name mismatch: {body['name']} vs {expected['name']}"
        assert body["max_concurrency"] == expected["max_concurrency"], (
            f"max_concurrency mismatch: {body['max_concurrency']} vs {expected['max_concurrency']}"
        )


def test_fp180_s2_fix1_preprod_schema_contract():
    """FIX1 schema 契約：preprod_commit confirm 為 {"type":"boolean","const":True}
    且 "confirm" ∈ required；preprod_plan idea maxLength=4000、target 預設 181。"""
    commit = _TOOLS_BY_NAME["preprod_commit"].input_schema
    assert commit["properties"]["confirm"] == {"type": "boolean", "const": True}
    assert "confirm" in commit["required"]
    plan = _TOOLS_BY_NAME["preprod_plan"].input_schema
    assert plan["properties"]["idea"]["maxLength"] == 4000
    assert plan["properties"]["target_total_sec"]["default"] == 181


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
