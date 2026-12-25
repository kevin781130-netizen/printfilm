"""Phase 1 MCP protocol tests: instructions, resources empty lists, annotations/outputSchema, Generate Scope.

驗證範圍（W199 / Task P1-B）：
- initialize 回傳 SERVER_INSTRUCTIONS（utf-8 bytes < 8192）與 resources capability；
- resources/list、resources/templates/list、prompts/list 回合法空列表（不再 -32601）；
- 18/18 工具皆含 4 項標準 annotations 與合法 outputSchema；
- allow_generate=False 時一般寫入允許、5 個生成類工具（含 DESTRUCTIVE 的 production_cancel_video）一律 -32003；
- allow_generate=None（預設）向後相容既有 allow_write 行為。
"""
from __future__ import annotations

from copy import deepcopy
from typing import Any

from app.printfilm_studio.mcp_server import (
    GENERATE_TOOLS,
    MCP_TOOLS,
    SERVER_INSTRUCTIONS,
    McpAuthContext,
    UniversalDirectorMcpServer,
)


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


def _make_server(tmp_path):
    store = {101: _InMemoryCanvas()}

    async def resolver(project_id: int):
        return store[project_id]

    return UniversalDirectorMcpServer(resolver, previs_output_dir=tmp_path)


async def _rpc(server, auth, req_id, method, params=None):
    payload: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        payload["params"] = params
    return await server.handle_jsonrpc(auth, payload)


async def test_initialize_returns_instructions_and_resources_capability(tmp_path):
    server = _make_server(tmp_path)
    auth = McpAuthContext(principal_id="phase1-client", allowed_project_ids=frozenset({101}))

    init = await _rpc(server, auth, 1, "initialize", {"protocolVersion": "2025-06-18"})
    result = init["result"]

    instructions = result["instructions"]
    assert instructions == SERVER_INSTRUCTIONS
    assert len(instructions.encode("utf-8")) < 8192  # DSH 0.3.0-rc.2 maxInstructionBytes=32768，Phase 1 守則更嚴 <6KB 設計
    assert len(SERVER_INSTRUCTIONS.encode("utf-8")) < 6144

    assert result["capabilities"]["resources"] == {"listChanged": False}
    assert result["capabilities"]["tools"] == {"listChanged": False}  # 既有能力宣告不變
    assert result["protocolVersion"] == "2025-06-18"


async def test_resources_return_real_catalog_and_prompts_stay_empty(tmp_path):
    # KNIFE-08 取代 Phase 1 空列表：11 支真實 Resources + 2 模板；prompts 維持空列表。
    server = _make_server(tmp_path)
    auth = McpAuthContext(principal_id="phase1-client", allowed_project_ids=frozenset({101}))

    resources = await _rpc(server, auth, 2, "resources/list")
    assert "error" not in resources  # 不以 -32601 拒絕探索
    uris = {row["uri"] for row in resources["result"]["resources"]}
    assert len(uris) == 11 and "filmprint://qc/policy" in uris

    templates = await _rpc(server, auth, 3, "resources/templates/list")
    assert "error" not in templates
    template_uris = {row["uriTemplate"] for row in templates["result"]["resourceTemplates"]}
    assert template_uris == {
        "filmprint://projects/{project_id}/snapshot",
        "filmprint://runs/{run_id}/snapshot",
    }

    prompts = await _rpc(server, auth, 4, "prompts/list")
    assert "error" not in prompts
    assert prompts["result"] == {"prompts": []}


async def test_all_tools_have_standard_annotations_and_output_schema(tmp_path):
    server = _make_server(tmp_path)
    auth = McpAuthContext(
        principal_id="phase1-client",
        allowed_project_ids=frozenset({101}),
        allow_write=True,
        allow_generate=False,
    )

    listed = await _rpc(server, auth, 5, "tools/list")
    tools = listed["result"]["tools"]
    # COMMERCIAL-SPRINT-1：18 既有 + 8 新（Memory/Timeline/Assembly）+ 3 新 Drama (W296) = 29；
    # PORT-S3：+ 4 支 longstory 工具（plan/upload_ref/generate/read_context）= 33；
    # SHUZHIDAOYAN-PORT-20261217（FP-INT-01 整併基準）：+ 6 支 turnaround/identity = 39；
    # FP-INT-01：+ 1 支 export_preview_board（圖片預覽看板匯出）= 40。
    assert len(tools) == 53 == len(MCP_TOOLS)  # 44 + FP-2 read-only +5 + FP3-B +4（turnaround status/timeline_get_cut/timeline_list_cuts/get_phase_estimate/mv_audio_timeline_plan）
    assert {t["name"] for t in tools} == {spec.name for spec in MCP_TOOLS}

    for tool in tools:
        annotations = tool["annotations"]
        for hint in ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"):
            assert hint in annotations and isinstance(annotations[hint], bool), (tool["name"], hint)
        assert "writePermitted" in annotations  # 保留既有相容欄位

        output_schema = tool["outputSchema"]
        assert isinstance(output_schema, dict) and output_schema.get("type") == "object", tool["name"]

    by_name = {t["name"]: t for t in tools}
    # Generate Scope 拒絕時，生成類工具 writePermitted=False；一般寫入工具仍 True。
    for name in GENERATE_TOOLS:
        assert by_name[name]["annotations"]["writePermitted"] is False
        assert by_name[name]["annotations"]["readOnlyHint"] is False
    assert by_name["production_upsert_asset"]["annotations"]["writePermitted"] is True
    assert by_name["discover_models"]["annotations"]["readOnlyHint"] is True
    assert by_name["production_cancel_video"]["annotations"]["idempotentHint"] is True
    # FIX-KNIFE07-001：cancel 為唯一 DESTRUCTIVE 工具，destructiveHint 必須與 risk_level 一致為 True。
    assert by_name["production_cancel_video"]["risk_level"] == "DESTRUCTIVE"
    assert by_name["production_cancel_video"]["annotations"]["destructiveHint"] is True
    assert by_name["production_cancel_video"]["annotations"]["writePermitted"] is False  # 受 generate 閘門拒絕
    for other_name, other in by_name.items():
        if other_name != "production_cancel_video":
            assert other["annotations"]["destructiveHint"] is False, other_name
    assert by_name["discover_models"]["annotations"]["openWorldHint"] is True


async def test_allow_generate_false_blocks_generation_tools_but_allows_writes(tmp_path):
    server = _make_server(tmp_path)
    auth = McpAuthContext(
        principal_id="phase1-agent",
        allowed_project_ids=frozenset({101}),
        allow_write=True,
        allow_generate=False,
    )

    # 一般寫入工具（非生成類）在 allow_write=True 時照常允許。
    upsert = await _rpc(
        server,
        auth,
        10,
        "tools/call",
        {
            "name": "production_upsert_asset",
            "arguments": {
                "project_id": 101,
                "asset_id": "char-phase1",
                "kind": "character",
                "name": "Phase1 Hero",
                "media_url": "http://127.0.0.1:8000/static/phase1.png",
            },
        },
    )
    assert upsert["result"]["isError"] is False
    assert upsert["result"]["structuredContent"]["asset"]["asset_id"] == "char-phase1"

    # 5 個生成類工具（含 production_cancel_video）即便參數齊全、allow_write=True，一律 -32003 fail-closed。
    generate_calls = [
        (
            "production_dispatch_video",
            {"project_id": 101, "shot_id": "shot-1", "model_id": "any-model", "expected_previs_sha256": "x", "expected_storyboard_revision": 1},
        ),
        (
            "production_retry_video",
            {"project_id": 101, "shot_id": "shot-1", "model_id": "any-model", "expected_previs_sha256": "x", "expected_storyboard_revision": 1},
        ),
        ("production_render_previs_3d", {"project_id": 101, "shot_id": "shot-1"}),
        ("production_targeted_retake", {"project_id": 101, "shot_id": "shot-1", "reason": "phase1-probe"}),
        ("production_cancel_video", {"project_id": 101, "shot_id": "shot-1"}),
        ("drama_request_character_turnaround", {"project_id": 101, "character_name": "Phase1 Hero", "style_prompt": "3D render"}),
        ("longstory_generate", {"project_id": 101, "content_type": "scene"}),
        # FP3-B：排程入列同屬 generate 閘門（參數齊全仍 -32003）。
        ("generation_schedule_create", {"project_id": 101, "schedule": {"shot_ids": [1]}, "approval_token": "t", "confirm": True}),
    ]
    assert {name for name, _ in generate_calls} == set(GENERATE_TOOLS)
    for req_id, (tool_name, arguments) in enumerate(generate_calls, start=20):
        resp = await _rpc(server, auth, req_id, "tools/call", {"name": tool_name, "arguments": arguments})
        assert resp["error"]["code"] == -32003, (tool_name, resp)
        assert resp["error"]["data"]["code"] == "MCP_GENERATE_FORBIDDEN", (tool_name, resp)


async def test_allow_generate_default_none_preserves_legacy_write_behavior(tmp_path):
    server = _make_server(tmp_path)
    # 未顯式傳入 allow_generate 時預設 None：生成類工具僅受 allow_write 約束（向後相容）。
    legacy_auth = McpAuthContext(
        principal_id="legacy-client",
        allowed_project_ids=frozenset({101}),
        allow_write=True,
    )
    assert legacy_auth.allow_generate is None

    await server.call_tool(
        legacy_auth,
        "production_upsert_asset",
        {
            "project_id": 101,
            "asset_id": "char-legacy",
            "kind": "character",
            "name": "Legacy Hero",
            "media_url": "http://127.0.0.1:8000/static/legacy.png",
        },
    )
    await server.call_tool(
        legacy_auth,
        "production_confirm_asset",
        {"project_id": 101, "asset_id": "char-legacy"},
    )
    await server.call_tool(
        legacy_auth,
        "production_create_shot",
        {
            "project_id": 101,
            "shot_id": "shot-legacy",
            "order": 1,
            "title": "Legacy Shot",
            "prompt": "legacy",
            "asset_ids": ["char-legacy"],
        },
    )
    # render_previs_3d 為生成類工具：在預設 None 下仍依 allow_write 放行（既有 UNI-06 行為）。
    previs = await server.call_tool(
        legacy_auth,
        "production_render_previs_3d",
        {"project_id": 101, "shot_id": "shot-legacy"},
    )
    assert previs["previs"]["size_bytes"] > 500


async def test_cancel_video_generate_scope_gate(tmp_path):
    """FIX-KNIFE07-001：cancel 納入 GENERATE_TOOLS — 無 generate scope 拒絕、有則放行至正式服務。"""
    store = {101: _InMemoryCanvas()}

    async def resolver(project_id: int):
        return store[project_id]

    async def _stub_service(action: str, args: dict[str, Any]) -> dict[str, Any]:
        assert action == "cancel"
        return {"status": "cancelled", "shot_id": args["shot_id"]}

    server = UniversalDirectorMcpServer(resolver, previs_output_dir=tmp_path, production_service=_stub_service)

    # read+write（無 generate）：-32003 MCP_GENERATE_FORBIDDEN，正式服務不被呼叫。
    denied = await _rpc(
        server,
        McpAuthContext(principal_id="writer-only", allowed_project_ids=frozenset({101}), allow_write=True, allow_generate=False),
        40,
        "tools/call",
        {"name": "production_cancel_video", "arguments": {"project_id": 101, "shot_id": "shot-1"}},
    )
    assert denied["error"]["code"] == -32003
    assert denied["error"]["data"]["code"] == "MCP_GENERATE_FORBIDDEN"

    # 具備 generate scope：通過權限閘門並委派正式服務。
    allowed = await server.call_tool(
        McpAuthContext(principal_id="generator", allowed_project_ids=frozenset({101}), allow_write=True, allow_generate=True),
        "production_cancel_video",
        {"project_id": 101, "shot_id": "shot-1"},
    )
    assert allowed == {"status": "cancelled", "shot_id": "shot-1"}
