"""Tests for UNI-06 MCP Server permissions, project scope, model discovery, and 4-stage control."""
from __future__ import annotations

import json

from copy import deepcopy
from typing import Any

import pytest

from app.printfilm_studio.mcp_server import McpAuthContext, UniversalDirectorMcpServer
from app.services.media_models import LocalVideoStrategy, MediaModelAdapter, register_architecture_adapter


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


async def test_mcp_defaults_to_readonly_and_enforces_project_scope(tmp_path):
    store = {101: _InMemoryCanvas(), 202: _InMemoryCanvas()}

    async def resolver(project_id: int):
        return store[project_id]

    server = UniversalDirectorMcpServer(resolver, previs_output_dir=tmp_path)

    # Read-only default context for project 101
    ro_auth = McpAuthContext(principal_id="external-client", allowed_project_ids=frozenset({101}))
    init = await server.handle_jsonrpc(ro_auth, {"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    assert init["result"]["serverInfo"]["name"] == "printfilm-universal-director"

    tools = await server.handle_jsonrpc(ro_auth, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert any(t["name"] == "discover_models" for t in tools["result"]["tools"])

    # Read-only call on allowed project succeeds
    status = await server.handle_jsonrpc(
        ro_auth,
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "get_production_status", "arguments": {"project_id": 101}},
        },
    )
    assert status["result"]["isError"] is False

    # Write call without explicit write permission must fail closed
    denied_write = await server.handle_jsonrpc(
        ro_auth,
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "production_upsert_asset",
                "arguments": {
                    "project_id": 101,
                    "asset_id": "char-1",
                    "kind": "character",
                    "name": "Hero",
                    "media_url": "http://127.0.0.1:8000/static/h.png",
                },
            },
        },
    )
    assert denied_write["error"]["data"]["code"] == "MCP_WRITE_FORBIDDEN"

    # Cross-project access must fail closed even with write permission
    rw_auth = McpAuthContext(principal_id="external-client", allowed_project_ids=frozenset({101}), allow_write=True)
    denied_project = await server.handle_jsonrpc(
        rw_auth,
        {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {"name": "get_production_status", "arguments": {"project_id": 202}},
        },
    )
    assert denied_project["error"]["data"]["code"] == "MCP_PROJECT_FORBIDDEN"


async def test_mcp_external_client_runs_four_stage_workflow_and_checks_unknown_adapters(tmp_path, monkeypatch):
    from app.services.media_models import registry as reg

    monkeypatch.setattr(reg._DEFAULT_REGISTRY, "_adapters_by_id", dict(reg._DEFAULT_REGISTRY._adapters_by_id))
    monkeypatch.setattr(
        reg._DEFAULT_REGISTRY,
        "_adapters_by_architecture",
        dict(reg._DEFAULT_REGISTRY._adapters_by_architecture),
    )

    store = {55: _InMemoryCanvas()}

    async def resolver(project_id: int):
        return store[project_id]

    server = UniversalDirectorMcpServer(resolver, previs_output_dir=tmp_path)
    rw_auth = McpAuthContext(principal_id="mcp-director", allowed_project_ids=frozenset({55}), allow_write=True)

    # Unknown model architecture must explicitly report ADAPTER_REQUIRED
    unknown = await server.call_tool(
        rw_auth,
        "check_model_adapter",
        {"architecture": "minimax.h4.unregistered", "capabilities": ["video"]},
    )
    assert unknown["status"] == "ADAPTER_REQUIRED"

    # Registering a second compatible video architecture requires zero canvas/core workflow rewrite
    class _SecondVideoAdapter(MediaModelAdapter):
        adapter_id = "future.h4.video.v1"
        architectures = ("minimax.h4.video",)
        capabilities = ("video",)

        def create_strategy(self, *, model_id, capability, manifest):
            return LocalVideoStrategy(model_id)

    register_architecture_adapter(_SecondVideoAdapter())
    supported = await server.call_tool(
        rw_auth,
        "check_model_adapter",
        {"architecture": "minimax.h4.video", "capabilities": ["video"]},
    )
    assert supported["status"] == "SUPPORTED"
    assert supported["adapter_id"] == "future.h4.video.v1"
    assert supported["runtime_compatibility"] == "NOT_VERIFIED"

    # External MCP client drives Asset -> Confirm -> Storyboard -> 3D Previs -> Continuity Audit -> Retake
    await server.call_tool(
        rw_auth,
        "production_upsert_asset",
        {
            "project_id": 55,
            "asset_id": "char-protag",
            "kind": "character",
            "name": "主角",
            "media_url": "http://127.0.0.1:8000/static/protag.png",
        },
    )
    await server.call_tool(rw_auth, "production_confirm_asset", {"project_id": 55, "asset_id": "char-protag"})
    await server.call_tool(
        rw_auth,
        "production_create_shot",
        {
            "project_id": 55,
            "shot_id": "shot-01",
            "order": 1,
            "title": "开场镜头",
            "prompt": "主角在雨中抬头",
            "asset_ids": ["char-protag"],
            "duration": 5,
        },
    )
    previs = await server.call_tool(
        rw_auth,
        "production_render_previs_3d",
        {"project_id": 55, "shot_id": "shot-01"},
    )
    assert previs["previs"]["size_bytes"] > 500

    audit = await server.call_tool(rw_auth, "audit_continuity", {"project_id": 55})
    assert audit["passed"] is True

    status = await server.call_tool(rw_auth, "get_production_status", {"project_id": 55})
    assert status["needs_video"] == ["shot-01"]

    # Credentials never appear in discover_models output
    discovered = await server.call_tool(rw_auth, "discover_models", {})
    assert "api_key" not in str(discovered).lower()


async def test_admin_mcp_http_route_auth_scope_errors_and_db_backed_write(tmp_path, monkeypatch):
    """Verify POST /api/admin/mcp HTTP transport: auth, admin role, write guard, project scope, JSON-RPC errors, DB failure, and real DB-backed read/write."""
    import httpx
    from fastapi import FastAPI
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

    from app.api.admin import router as admin_router
    from app.config import Settings
    from app.database import Base, get_db
    import app.models_printfilm_studio  # noqa: F401
    from app.models import User
    from app.models_drama import DramaProject
    from app.services.auth import create_access_token, hash_password

    enabled_settings = Settings(_env_file=None, printfilm_studio_enabled=True)
    monkeypatch.setattr("app.printfilm_studio.get_settings", lambda: enabled_settings)

    db_file = tmp_path / "mcp_http.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}", future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    SessionLocal = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    async with SessionLocal() as db:
        admin_user = User(
            email="mcp-admin@example.com",
            hashed_password=hash_password("AdminPass123!"),
            role="admin",
        )
        normal_user = User(
            email="mcp-user@example.com",
            hashed_password=hash_password("UserPass123!"),
            role="user",
        )
        db.add_all([admin_user, normal_user])
        await db.flush()
        proj = DramaProject(user_id=admin_user.id, title="MCP Test Drama")
        db.add(proj)
        await db.commit()
        admin_id, user_id, proj_id = admin_user.id, normal_user.id, proj.id

    admin_token = create_access_token(str(admin_id))
    user_token = create_access_token(str(user_id))

    test_app = FastAPI()
    test_app.include_router(admin_router, prefix="/api")

    async def _override_get_db():
        async with SessionLocal() as session:
            yield session

    test_app.dependency_overrides[get_db] = _override_get_db

    try:
        transport = httpx.ASGITransport(app=test_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # 1) Unauthenticated -> 401/403
            r_no_auth = await client.post("/api/admin/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
            assert r_no_auth.status_code in {401, 403}

            # 2) Non-admin user -> 403
            r_non_admin = await client.post(
                "/api/admin/mcp",
                headers={"Authorization": f"Bearer {user_token}"},
                json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
            )
            assert r_non_admin.status_code == 403

            admin_headers = {"Authorization": f"Bearer {admin_token}"}

            # 3) Invalid JSON-RPC version -> 422
            r_bad_rpc = await client.post(
                "/api/admin/mcp",
                headers=admin_headers,
                json={"jsonrpc": "1.0", "id": 1, "method": "initialize"},
            )
            assert r_bad_rpc.status_code == 422

            # 3b) 通知（無 id，如 notifications/initialized）→ 202 無 body；真實 MCP client 握手必送
            r_notify = await client.post(
                "/api/admin/mcp",
                headers=admin_headers,
                json={"jsonrpc": "2.0", "method": "notifications/initialized"},
            )
            assert r_notify.status_code == 202 and r_notify.content == b""
            r_init = await client.post(
                "/api/admin/mcp",
                headers=admin_headers,
                json={"jsonrpc": "2.0", "id": 21, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
            )
            assert r_init.status_code == 200 and r_init.json()["result"]["protocolVersion"] == "2025-06-18"

            # 4) Unknown method -> 400 (-32601)
            r_bad_method = await client.post(
                "/api/admin/mcp",
                headers=admin_headers,
                json={"jsonrpc": "2.0", "id": 2, "method": "bogus/method"},
            )
            assert r_bad_method.status_code == 400
            assert r_bad_method.json()["detail"]["code"] == -32601
            envelope = r_bad_method.json()  # 正式 MCP Client 讀取的標準 JSON-RPC error 信封
            assert envelope["jsonrpc"] == "2.0" and envelope["error"]["code"] == -32601 and "id" in envelope

            # 5) Unknown tool -> 400 (-32602)
            r_bad_tool = await client.post(
                "/api/admin/mcp",
                headers=admin_headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "nonexistent_tool", "arguments": {}},
                },
            )
            assert r_bad_tool.status_code == 400
            assert "UNKNOWN_TOOL" in r_bad_tool.json()["detail"]["message"]

            # 6) Unknown model -> ADAPTER_REQUIRED (200 JSON-RPC 2.0 envelope)
            r_unknown_model = await client.post(
                "/api/admin/mcp",
                headers=admin_headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {
                        "name": "check_model_adapter",
                        "arguments": {"architecture": "unknown.future.arch", "capabilities": ["video"]},
                    },
                },
            )
            assert r_unknown_model.status_code == 200
            payload_u = r_unknown_model.json()
            assert payload_u["jsonrpc"] == "2.0" and payload_u["id"] == 4
            assert payload_u["result"]["structuredContent"]["status"] == "ADAPTER_REQUIRED"

            # 7) Unauthorized write (default allow_write=false) -> 403
            r_ro_write = await client.post(
                f"/api/admin/mcp?project_id={proj_id}",
                headers=admin_headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {
                        "name": "production_upsert_asset",
                        "arguments": {
                            "project_id": proj_id,
                            "asset_id": "char-1",
                            "kind": "character",
                            "name": "Hero",
                            "media_url": "http://127.0.0.1:8000/static/h.png",
                        },
                    },
                },
            )
            assert r_ro_write.status_code == 403
            assert r_ro_write.json()["detail"]["data"]["code"] == "MCP_WRITE_FORBIDDEN"
            assert r_ro_write.json()["error"]["data"]["code"] == "MCP_WRITE_FORBIDDEN"

            # 8) Project scope mismatch -> 403
            r_wrong_proj = await client.post(
                f"/api/admin/mcp?project_id={proj_id}&allow_write=true",
                headers=admin_headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 6,
                    "method": "tools/call",
                    "params": {"name": "get_production_status", "arguments": {"project_id": proj_id + 999}},
                },
            )
            assert r_wrong_proj.status_code == 403
            assert r_wrong_proj.json()["detail"]["data"]["code"] == "MCP_PROJECT_FORBIDDEN"

            # 9) Authorized DB-backed write -> 200 and persisted in SQLite canvas document!
            r_write = await client.post(
                f"/api/admin/mcp?project_id={proj_id}&allow_write=true",
                headers=admin_headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 7,
                    "method": "tools/call",
                    "params": {
                        "name": "production_upsert_asset",
                        "arguments": {
                            "project_id": proj_id,
                            "asset_id": "char-db-1",
                            "kind": "character",
                            "name": "DB Hero",
                            "media_url": "http://127.0.0.1:8000/static/db_hero.png",
                        },
                    },
                },
            )
            assert r_write.status_code == 200, r_write.text
            assert r_write.json()["result"]["structuredContent"]["asset"]["asset_id"] == "char-db-1"

            # 10) Authorized DB-backed read observes persisted asset
            r_read = await client.post(
                f"/api/admin/mcp?project_id={proj_id}",
                headers=admin_headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 8,
                    "method": "tools/call",
                    "params": {"name": "get_production_status", "arguments": {"project_id": proj_id}},
                },
            )
            assert r_read.status_code == 200
            assert "char-db-1" in r_read.json()["result"]["structuredContent"]["unconfirmed_assets"]

            # 11) DB failure -> 500 without leaking credentials
            from app.api.admin import mcp as mcp_route

            async def _boom_load(self):
                raise RuntimeError("postgresql://admin:super_secret_pw@127.0.0.1:5432/printfilm connection lost")

            monkeypatch.setattr(mcp_route._DbCanvasPort, "load", _boom_load)
            r_db_err = await client.post(
                f"/api/admin/mcp?project_id={proj_id}",
                headers=admin_headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 9,
                    "method": "tools/call",
                    "params": {"name": "get_production_status", "arguments": {"project_id": proj_id}},
                },
            )
            assert r_db_err.status_code == 500
            assert "super_secret_pw" not in r_db_err.text
    finally:
        await engine.dispose()


async def test_p5_mcp_missing_required_args_returns_32602_and_evaluate_shot_qc_and_runtime_status(
    tmp_path, monkeypatch
):
    """P-5 & N-2: Missing required args return -32602 (never KeyError 500), standard text+structuredContent returned, and /api/capabilities/runtime-status exposes authoritative state."""
    import httpx
    from fastapi import FastAPI

    from app.api.capabilities import router as capabilities_router

    store = {77: _InMemoryCanvas()}

    async def resolver(project_id: int):
        return store[project_id]

    server = UniversalDirectorMcpServer(resolver, previs_output_dir=tmp_path)
    rw_auth = McpAuthContext(principal_id="mcp-p5", allowed_project_ids=frozenset({77}), allow_write=True)

    # Missing required 'asset_id', 'kind', 'name', 'media_url' -> -32602 (NOT KeyError!)
    missing = await server.handle_jsonrpc(
        rw_auth,
        {
            "jsonrpc": "2.0",
            "id": 101,
            "method": "tools/call",
            "params": {"name": "production_upsert_asset", "arguments": {"project_id": 77}},
        },
    )
    assert missing["error"]["code"] == -32602
    assert "MISSING_REQUIRED_ARGUMENT" in missing["error"]["message"]

    # Valid call returns both JSON content, standard MCP text content, and structuredContent
    ok_call = await server.handle_jsonrpc(
        rw_auth,
        {
            "jsonrpc": "2.0",
            "id": 102,
            "method": "tools/call",
            "params": {
                "name": "production_upsert_asset",
                "arguments": {
                    "project_id": 77,
                    "asset_id": "char-qc",
                    "kind": "character",
                    "name": "QC Hero",
                    "media_url": "http://127.0.0.1:8000/static/qc.png",
                },
            },
        },
    )
    assert ok_call["result"]["isError"] is False
    assert ok_call["result"]["structuredContent"]["asset"]["asset_id"] == "char-qc"
    assert any(c.get("type") == "text" for c in ok_call["result"]["content"])
    # 2024-11-05 / 2025-06-18 規範僅允許 text/image/resource 內容區塊，不得出現 type=json
    assert {c.get("type") for c in ok_call["result"]["content"]} == {"text"}
    assert json.loads(ok_call["result"]["content"][0]["text"]) == ok_call["result"]["structuredContent"]

    # 握手：版本協商、ping、notifications/initialized（無 id 通知不得回錯誤）
    init_new = await server.handle_jsonrpc(rw_auth, {"jsonrpc": "2.0", "id": 90, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}})
    assert init_new["result"]["protocolVersion"] == "2024-11-05"
    init_unknown = await server.handle_jsonrpc(rw_auth, {"jsonrpc": "2.0", "id": 91, "method": "initialize", "params": {"protocolVersion": "1999-01-01"}})
    assert init_unknown["result"]["protocolVersion"] == server.PROTOCOL_VERSION
    assert (await server.handle_jsonrpc(rw_auth, {"jsonrpc": "2.0", "id": 92, "method": "ping"}))["result"] == {}
    assert await server.handle_jsonrpc(rw_auth, {"jsonrpc": "2.0", "method": "notifications/initialized"}) is None

    # Create confirmed asset -> shot -> previs -> evaluate_shot_qc returns PASS for previs image & FAIL for missing video
    await server.call_tool(rw_auth, "production_confirm_asset", {"project_id": 77, "asset_id": "char-qc"})
    await server.call_tool(
        rw_auth,
        "production_create_shot",
        {
            "project_id": 77,
            "shot_id": "shot-qc-1",
            "order": 1,
            "title": "QC Shot",
            "prompt": "test shot",
            "asset_ids": ["char-qc"],
        },
    )
    await server.call_tool(rw_auth, "production_render_previs_3d", {"project_id": 77, "shot_id": "shot-qc-1"})
    img_qc = await server.call_tool(
        rw_auth,
        "evaluate_shot_qc",
        {"project_id": 77, "shot_id": "shot-qc-1", "expected_kind": "image"},
    )
    assert img_qc["status"] == "PASS"
    assert img_qc["passed"] is True

    vid_qc = await server.call_tool(
        rw_auth,
        "evaluate_shot_qc",
        {"project_id": 77, "shot_id": "shot-qc-1", "expected_kind": "video"},
    )
    assert vid_qc["status"] == "FAIL"
    assert vid_qc["passed"] is False

    # Verify /api/capabilities/runtime-status endpoint
    app = FastAPI()
    app.include_router(capabilities_router, prefix="/api")
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/capabilities/runtime-status")
        assert resp.status_code == 200
        body = resp.json()
        assert "engine_hooks" in body
        assert "gpu" in body
        assert "local_providers" in body
        assert body["mcp"]["default_readonly"] is True
        assert body["mcp"]["tool_count"] >= 12
        assert "api_key" not in resp.text.lower()
