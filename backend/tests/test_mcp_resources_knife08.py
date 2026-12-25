"""KNIFE-08 MCP Resources tests: 11 static + 2 templates, converged constants, scope + audit.

驗證：
- resources/list 精確 11 支靜態 URI；templates/list 精確 2 支參數化模板；
- 每支靜態資源可讀且含 generated_at/evidence_as_of freshness；
- qc/policy 由 continuity_qc import 收斂（MAX_TARGETED_RETAKES 單一來源）；
- errors/catalog 含 permission/production 碼與 classify_failure 探測分類；
- projects/runs snapshot 套用專案集合綁定（跨專案必拒）；
- 經 /api/agent/mcp 的 resources/read 寫入 audit log 且空 scope token 被拒。
"""
from __future__ import annotations

import json
from copy import deepcopy
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.database import Base, get_db
import app.models_agent_mcp  # noqa: F401
import app.models_printfilm_studio  # noqa: F401
from app.models import User
import app.models_teams  # noqa: F401  (Base.metadata FK 完整性：usage_events -> teams)
import app.models_team_billing  # noqa: F401
import app.models_team_locks  # noqa: F401
from app.models_agent_mcp import AgentAuditLog, AgentServiceToken
from app.models_drama import DramaProject
from app.models_tasks import TaskRun
from app.printfilm_studio.continuity_qc import MAX_TARGETED_RETAKES
from app.printfilm_studio.mcp_server import MCP_TOOLS, McpAuthContext, UniversalDirectorMcpServer
from app.services.agent_mcp_auth import hash_agent_token
from app.services.auth import hash_password

EXPECTED_STATIC_URIS = {
    "filmprint://system/overview",
    "filmprint://capabilities",
    "filmprint://models/catalog",
    "filmprint://engines/registry",
    "filmprint://engines/routes",
    "filmprint://workflows/catalog",
    "filmprint://tasks/lifecycle",
    "filmprint://qc/policy",
    "filmprint://execution/policy",
    "filmprint://errors/catalog",
    "filmprint://artifacts/contract",
}

EXPECTED_TEMPLATES = {
    "filmprint://projects/{project_id}/snapshot",
    "filmprint://runs/{run_id}/snapshot",
}


class _InMemoryCanvas:
    def __init__(self) -> None:
        self.doc: dict[str, Any] = {
            "version": 1,
            "toonflowCanvas": True,
            "nodes": [],
            "edges": [],
            "viewport": {"x": 0, "y": 0, "zoom": 1},
        }
        self.version = 1

    async def load(self) -> tuple[dict[str, Any], int]:
        return deepcopy(self.doc), self.version

    async def save(self, document: dict[str, Any]) -> int:
        self.doc = deepcopy(document)
        self.version += 1
        return self.version


def _server(tmp_path, **kwargs):
    store = {101: _InMemoryCanvas(), 202: _InMemoryCanvas()}

    async def resolver(project_id: int):
        return store[project_id]

    return UniversalDirectorMcpServer(resolver, previs_output_dir=tmp_path, **kwargs)


def _read_auth() -> McpAuthContext:
    return McpAuthContext(principal_id="resource-reader", allowed_project_ids=frozenset({101}))


async def _rpc(server, auth, req_id, method, params=None):
    payload: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        payload["params"] = params
    return await server.handle_jsonrpc(auth, payload)


async def _read_text(server, auth, uri, req_id=50):
    resp = await _rpc(server, auth, req_id, "resources/read", {"uri": uri})
    assert "error" not in resp, (uri, resp)
    contents = resp["result"]["contents"]
    assert len(contents) == 1 and contents[0]["uri"] == uri
    assert contents[0]["mimeType"] == "application/json"
    return json.loads(contents[0]["text"])


async def test_resources_list_and_templates_are_exactly_the_knife08_set(tmp_path):
    server = _server(tmp_path)
    auth = _read_auth()

    listed = await _rpc(server, auth, 1, "resources/list")
    uris = {row["uri"] for row in listed["result"]["resources"]}
    assert uris == EXPECTED_STATIC_URIS
    for row in listed["result"]["resources"]:
        assert row["name"] and row["description"] and row["mimeType"] == "application/json"

    templates = await _rpc(server, auth, 2, "resources/templates/list")
    template_uris = {row["uriTemplate"] for row in templates["result"]["resourceTemplates"]}
    assert template_uris == EXPECTED_TEMPLATES


async def test_every_static_resource_reads_with_freshness(tmp_path):
    server = _server(tmp_path)
    auth = _read_auth()

    for uri in sorted(EXPECTED_STATIC_URIS):
        payload = await _read_text(server, auth, uri)
        assert payload["generated_at"] and payload["evidence_as_of"], uri


async def test_qc_policy_is_converged_from_continuity_qc_constants(tmp_path):
    server = _server(tmp_path)
    payload = await _read_text(server, _read_auth(), "filmprint://qc/policy")
    policy = payload["policy"]
    assert policy["max_targeted_retakes"] == MAX_TARGETED_RETAKES == 5
    assert policy["not_run_is_pass"] is False
    assert "NOT_RUN" in policy["statuses"] and "PASS" in policy["statuses"]
    assert policy["visual_qc"] == "NOT_IMPLEMENTED"


async def test_errors_catalog_covers_permission_production_and_failure_taxonomy(tmp_path):
    server = _server(tmp_path)
    payload = await _read_text(server, _read_auth(), "filmprint://errors/catalog")
    catalog = payload["catalog"]

    permission_codes = {row["code"] for row in catalog["permission_codes"]}
    assert {"MCP_WRITE_FORBIDDEN", "MCP_GENERATE_FORBIDDEN", "MCP_PROJECT_FORBIDDEN"} <= permission_codes

    production_codes = {row["code"] for row in catalog["production_codes"]}
    assert {"STALE_VIDEO_TASK", "STALE_VIDEO_OUTPUT", "INCOMPLETE_BINDING", "BILLING_OWNER_UNRESOLVED"} <= production_codes

    jsonrpc_codes = {row["code"] for row in catalog["jsonrpc_errors"]}
    assert {-32700, -32601, -32602, -32603, -32002, -32003} <= jsonrpc_codes

    categories = {row["category"]: row for row in catalog["failure_categories"]}
    assert set(categories) == {
        "qc_failed", "cancelled", "rate_limited", "provider_5xx", "billing",
        "upstream_timeout", "worker_lost", "gpu_lease", "transient", "permanent", "unknown",
    }
    assert categories["permanent"]["retryable"] is False
    assert all(row["auto_retry"] is False for row in categories.values())


async def test_capabilities_models_engines_workflows_lifecycle_payloads(tmp_path):
    server = _server(tmp_path)
    auth = _read_auth()

    caps = await _read_text(server, auth, "filmprint://capabilities")
    assert {row["name"] for row in caps["tools"]} == {spec.name for spec in MCP_TOOLS}
    # 工具數隨註冊表擴充：以 len(caps["tools"]) == len(MCP_TOOLS) 為準（merge-safe，
    # 不硬釘現值——FP-2 增為 49 後仍綠）；工具誤刪／誤增時上方 set 相等斷言與本行都會變紅。
    assert len(caps["tools"]) == len(MCP_TOOLS)

    models = await _read_text(server, auth, "filmprint://models/catalog")
    assert isinstance(models["logical_models"], list)
    assert "api_key" not in json.dumps(models).lower()

    routes = await _read_text(server, auth, "filmprint://engines/routes")
    assert isinstance(routes["channels"], list) and "defaults" in routes
    assert "api_key" not in json.dumps(routes).lower()

    engines = await _read_text(server, auth, "filmprint://engines/registry")
    assert isinstance(engines["engines"], list)
    for row in engines["engines"]:
        assert "compatibility" in row and "adapter_id" in row
    # Track3 P2：VRAM 應讀 manifest.hardware（FL2VA manifest 明定 min 24 / recommended 32）。
    fl2va = next(r for r in engines["engines"] if r["manifest_id"] == "minimax-h3-fl2va")
    assert fl2va["min_vram_gb"] == 24 and fl2va["recommended_vram_gb"] == 32

    workflows = await _read_text(server, auth, "filmprint://workflows/catalog")
    assert isinstance(workflows["workflows"], list)

    lifecycle = await _read_text(server, auth, "filmprint://tasks/lifecycle")
    assert lifecycle["terminal_statuses"] == ["succeeded", "failed", "cancelled"]
    assert lifecycle["auto_retry"] is False

    execution = await _read_text(server, auth, "filmprint://execution/policy")
    assert execution["policy"]["billing_owner"] == "project_owner"
    assert execution["policy"]["auto_retry"] is False

    artifacts = await _read_text(server, auth, "filmprint://artifacts/contract")
    assert "sha256" in artifacts["contract"]["previs"]["fields"]


async def test_projects_snapshot_enforces_project_scope(tmp_path):
    server = _server(tmp_path)

    ok = await _read_text(server, _read_auth(), "filmprint://projects/101/snapshot")
    assert ok["project_id"] == 101 and "production" in ok

    outsider = McpAuthContext(principal_id="outsider", allowed_project_ids=frozenset({202}))
    denied = await _rpc(server, outsider, 9, "resources/read", {"uri": "filmprint://projects/101/snapshot"})
    assert denied["error"]["code"] == -32003
    assert denied["error"]["data"]["code"] == "MCP_PROJECT_FORBIDDEN"

    malformed = await _rpc(server, _read_auth(), 10, "resources/read", {"uri": "filmprint://projects/abc/snapshot"})
    assert malformed["error"]["code"] == -32002


async def test_runs_snapshot_resolver_contract(tmp_path):
    auth = _read_auth()

    bare = _server(tmp_path)
    unavailable = await _rpc(bare, auth, 11, "resources/read", {"uri": "filmprint://runs/task-42/snapshot"})
    assert unavailable["error"]["code"] == -32602
    assert "RUN_SNAPSHOT_UNAVAILABLE" in unavailable["error"]["message"]

    async def fake_resolver(run_id: str):
        if run_id != "task-42":
            raise LookupError(f"RUN_NOT_FOUND: {run_id}")
        return {"uri": f"filmprint://runs/{run_id}/snapshot", "run_id": run_id, "status": "running"}

    wired = _server(tmp_path, run_snapshot_resolver=fake_resolver)
    payload = await _read_text(wired, auth, "filmprint://runs/task-42/snapshot")
    assert payload["status"] == "running"

    missing = await _rpc(wired, auth, 12, "resources/read", {"uri": "filmprint://runs/task-404/snapshot"})
    assert missing["error"]["code"] == -32002

    unknown = await _rpc(wired, auth, 13, "resources/read", {"uri": "filmprint://bogus/nope"})
    assert unknown["error"]["code"] == -32002


# ---------------------------------------------------------------------------
# HTTP via /api/agent/mcp: scope enforcement + audit for resources/read.
# ---------------------------------------------------------------------------

_READ_TOKEN = "knife08-read-token-for-tests-0001"
_GENERATE_TOKEN = "knife08-generate-token-for-tests-0003"
_EMPTY_TOKEN = "knife08-empty-token-for-tests-0006"


@pytest.fixture
async def agent_env(tmp_path):
    from app.api.agent import mcp as agent_route

    agent_route.rate_limiter.reset()
    db_file = tmp_path / "knife08.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}", future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    async with SessionLocal() as db:
        owner = User(email="knife08-owner@example.com", hashed_password=hash_password("OwnerPass123!"), role="user")
        db.add(owner)
        await db.flush()
        proj = DramaProject(user_id=owner.id, title="KNIFE08 Project")
        proj2 = DramaProject(user_id=owner.id, title="KNIFE08 Other")
        db.add_all([proj, proj2])
        await db.flush()
        db.add_all(
            [
                AgentServiceToken(name="k08-reader", token_hash=hash_agent_token(_READ_TOKEN), allowed_project_ids=[proj.id], scopes=["read"]),
                AgentServiceToken(name="k08-generator", token_hash=hash_agent_token(_GENERATE_TOKEN), allowed_project_ids=[proj.id], scopes=["read", "write", "generate"]),
                AgentServiceToken(name="k08-empty", token_hash=hash_agent_token(_EMPTY_TOKEN), allowed_project_ids=[proj.id], scopes=[]),
            ]
        )
        runs = [
            TaskRun(domain="studio", task_type="tool_video", status="running", requested_by=owner.id, drama_project_id=proj.id, payload={}),
            TaskRun(domain="studio", task_type="tool_video", status="failed", requested_by=owner.id, drama_project_id=proj2.id, payload={}, error_code="UPSTREAM", error_message="boom"),
        ]
        db.add_all(runs)
        await db.commit()
        run_id, other_run_id = runs[0].id, runs[1].id

    app = FastAPI()
    app.include_router(agent_route.router, prefix="/api")

    async def _override_get_db():
        async with SessionLocal() as session:
            yield session

    app.dependency_overrides[get_db] = _override_get_db
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield {"client": client, "SessionLocal": SessionLocal, "proj_id": proj.id, "proj2_id": proj2.id, "run_id": run_id, "other_run_id": other_run_id}
    finally:
        agent_route.rate_limiter.reset()
        await engine.dispose()


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _http_read(client, token, uri, req_id=1):
    return await client.post(
        "/api/agent/mcp",
        headers=_headers(token),
        json={"jsonrpc": "2.0", "id": req_id, "method": "resources/read", "params": {"uri": uri}},
    )


async def test_agent_endpoint_resources_scope_and_audit(agent_env):
    client = agent_env["client"]
    proj_id, proj2_id = agent_env["proj_id"], agent_env["proj2_id"]

    listed = await client.post("/api/agent/mcp", headers=_headers(_READ_TOKEN), json={"jsonrpc": "2.0", "id": 1, "method": "resources/list"})
    assert listed.status_code == 200
    assert {row["uri"] for row in listed.json()["result"]["resources"]} == EXPECTED_STATIC_URIS

    policy = await _http_read(client, _READ_TOKEN, "filmprint://qc/policy")
    assert policy.status_code == 200
    policy_text = policy.json()["result"]["contents"][0]["text"]
    assert json.loads(policy_text)["policy"]["max_targeted_retakes"] == MAX_TARGETED_RETAKES

    own = await _http_read(client, _READ_TOKEN, f"filmprint://projects/{proj_id}/snapshot")
    assert own.status_code == 200, own.text
    assert json.loads(own.json()["result"]["contents"][0]["text"])["project_id"] == proj_id

    other = await _http_read(client, _READ_TOKEN, f"filmprint://projects/{proj2_id}/snapshot")
    assert other.status_code == 200
    assert other.json()["error"]["code"] == -32003
    assert other.json()["error"]["data"]["code"] == "AGENT_SCOPE_DENIED"

    run_ok = await _http_read(client, _READ_TOKEN, f"filmprint://runs/{agent_env['run_id']}/snapshot")
    assert run_ok.status_code == 200, run_ok.text
    run_payload = json.loads(run_ok.json()["result"]["contents"][0]["text"])
    assert run_payload["task_id"] == agent_env["run_id"] and run_payload["status"] == "running"

    run_other = await _http_read(client, _READ_TOKEN, f"filmprint://runs/{agent_env['other_run_id']}/snapshot")
    assert run_other.json()["error"]["code"] == -32003
    assert run_other.json()["error"]["data"]["code"] == "MCP_PROJECT_FORBIDDEN"

    run_missing = await _http_read(client, _READ_TOKEN, "filmprint://runs/999999/snapshot")
    assert run_missing.json()["error"]["code"] == -32002

    empty = await client.post("/api/agent/mcp", headers=_headers(_EMPTY_TOKEN), json={"jsonrpc": "2.0", "id": 9, "method": "resources/list"})
    assert empty.json()["error"]["code"] == -32003
    assert empty.json()["error"]["data"]["code"] == "AGENT_SCOPE_REQUIRED"

    async with agent_env["SessionLocal"]() as db:
        rows = list((await db.scalars(select(AgentAuditLog).where(AgentAuditLog.method == "resources/read"))).all())
    assert rows, "resources/read must be audited"
    assert {row.decision for row in rows} == {"allow", "deny"}
    assert any(row.project_id == proj2_id for row in rows)
    for row in rows:
        assert _READ_TOKEN not in str(row.request_summary)
        assert _GENERATE_TOKEN not in str(row.request_summary)
