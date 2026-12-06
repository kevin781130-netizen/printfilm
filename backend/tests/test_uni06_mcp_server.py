"""Tests for UNI-06 MCP Server permissions, project scope, model discovery, and 4-stage control."""
from __future__ import annotations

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
