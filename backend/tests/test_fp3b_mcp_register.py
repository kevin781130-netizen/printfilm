"""FP3-B：確認卡／生成排程 4 支 MCP 工具的「註冊」測試（handler 由 FP3-C 提供）。

覆蓋：三處註冊一致（spec／risk／project-data）、標注與 writePermitted、write／generate
閘門（-32003）、inputSchema（必填／additionalProperties=false／confirm const True／
無 render_mp4）、confirm 嚴格 True、跨專案、未實作 action 的 fail-closed，以及既有 49 工具
（spec／generate／冪等／action／output schema）以凍結雜湊證明零變動。
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

import pytest

from app.api.agent.mcp import _build_agent_mcp_server
from app.printfilm_studio.mcp_server import (
    GENERATE_TOOLS,
    MCP_TOOLS,
    _IDEMPOTENT_TOOLS,
    _PROJECT_DATA_ACTIONS,
    _TOOL_OUTPUT_SCHEMAS,
    _TOOL_RISK_LEVELS,
    _TOOLS_BY_NAME,
    RISK_EDIT,
    RISK_READ_ONLY,
    McpAuthContext,
    UniversalDirectorMcpServer,
)

NEW_TOOLS = ["confirm_card_request", "confirm_card_status",
             "generation_schedule_create", "generation_schedule_list"]
NEW_WRITE = ["confirm_card_request", "generation_schedule_create"]
NEW_READ = ["confirm_card_status", "generation_schedule_list"]
# G6（FP）：MV／對嘴唯讀工具（疊於基底之上；凍結雜湊排除這些「基底以外」的新工具，
# 使 old 仍為基底 49 支、BASE_*_SHA 不變——非弱化：基底 49 支零變動断言完整保留）。
G6_TOOLS = ["mv_plan_shots", "lipsync_build_schedule"]

# 基底（fp3a @324727a）49 工具的凍結雜湊：由基底程式實算，非本片產物自證。
BASE_TOOLS_SHA = "2e0a215a6225cee8a92ea200236ae41cb66d6788d9f7026f387553134dd654fa"
BASE_GENERATE_SHA = "cd65200c2dd512e9d6df23e844593a42caf02ca944162500741aa458d4ab982f"
BASE_IDEMPOTENT_SHA = "7e3d7056cb398ba6a7e5a35d3a6d7628105b8dc3071eb950ecc84d0adc78b37f"
BASE_ACTIONS_SHA = "a3079a3a58cab2e148035544c395b7bbcfb5626ca0bde65a2ce8bae5a3effa6a"
BASE_OUTPUT_SHA = "3289aae5b7747ffcd4bf1768679a10dd9e838bd3b6121a9cdd5072d8ed189c4b"


def _sha(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


class _Rec:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def __call__(self, action: str, args: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((action, dict(args)))
        return {"recorded": action}


def _auth(*, allow_write=True, allow_generate=None, projects=frozenset({101})):
    return McpAuthContext(principal_id="fp3b", allowed_project_ids=projects,
                          allow_write=allow_write, allow_generate=allow_generate)


def _server():
    rec = _Rec()

    async def resolver(project_id: int):
        raise AssertionError("canvas resolver must not be called")

    return UniversalDirectorMcpServer(resolver, project_data_service=rec), rec


async def _call(server, auth, name, args, req_id=1):
    return await server.handle_jsonrpc(
        auth, {"jsonrpc": "2.0", "id": req_id, "method": "tools/call",
               "params": {"name": name, "arguments": args}})


def _ok_args(name: str) -> dict[str, Any]:
    return {
        "confirm_card_request": {"project_id": 101, "operation": "generation_schedule",
                                 "payload": {"shot_ids": [1]}},
        "confirm_card_status": {"project_id": 101, "card_id": "c-1"},
        "generation_schedule_create": {"project_id": 101, "schedule": {"shot_ids": [1]},
                                       "approval_token": "tok", "confirm": True},
        "generation_schedule_list": {"project_id": 101},
    }[name]


# ============================ A. 註冊一致 ============================

def test_count_and_three_registrations_agree():
    assert len(MCP_TOOLS) == 55  # 53 + G6 +2（計數同步，非弱化）
    assert len({s.name for s in MCP_TOOLS}) == 55
    for name in NEW_TOOLS:
        assert name in _TOOLS_BY_NAME
        assert name in _TOOL_RISK_LEVELS
        assert _PROJECT_DATA_ACTIONS[name] == name
        assert name in _TOOL_OUTPUT_SCHEMAS
        assert _TOOLS_BY_NAME[name].risk_level == _TOOL_RISK_LEVELS[name]
        assert _TOOLS_BY_NAME[name].project_scoped is True


def test_mutating_risk_idempotent_generate_classification():
    for name in NEW_WRITE:
        assert _TOOLS_BY_NAME[name].mutating is True
        assert _TOOL_RISK_LEVELS[name] == RISK_EDIT
        assert name not in _IDEMPOTENT_TOOLS
    for name in NEW_READ:
        assert _TOOLS_BY_NAME[name].mutating is False
        assert _TOOL_RISK_LEVELS[name] == RISK_READ_ONLY
        assert name in _IDEMPOTENT_TOOLS
    # 只有排程入列屬 generate 閘門；request/status/list 不是。
    assert (set(NEW_TOOLS) & GENERATE_TOOLS) == {"generation_schedule_create"}


def test_existing_49_tools_unchanged_by_frozen_hash():
    # 排除 FP3-B 與 G6 各自新增的工具；old 仍為基底（fp3a @324727a）49 支。
    later = set(NEW_TOOLS) | set(G6_TOOLS)
    old = sorted(([s.name, s.mutating, s.project_scoped, s.risk_level, s.input_schema, s.description]
                  for s in MCP_TOOLS if s.name not in later), key=lambda r: r[0])
    assert len(old) == 49
    assert _sha(old) == BASE_TOOLS_SHA
    assert _sha(sorted(GENERATE_TOOLS - {"generation_schedule_create"})) == BASE_GENERATE_SHA
    assert _sha(sorted(_IDEMPOTENT_TOOLS - set(NEW_READ) - set(G6_TOOLS))) == BASE_IDEMPOTENT_SHA
    assert _sha(sorted((k, v) for k, v in _PROJECT_DATA_ACTIONS.items() if k not in later)) \
        == BASE_ACTIONS_SHA
    assert _sha(sorted((k, v) for k, v in _TOOL_OUTPUT_SCHEMAS.items() if k not in later)) \
        == BASE_OUTPUT_SHA


# ============================ B. inputSchema ============================

@pytest.mark.parametrize("name,required", [
    ("confirm_card_request", {"project_id", "operation", "payload"}),
    ("confirm_card_status", {"project_id", "card_id"}),
    ("generation_schedule_create", {"project_id", "schedule", "approval_token", "confirm"}),
    ("generation_schedule_list", {"project_id"}),
])
def test_input_schema_required_and_closed(name, required):
    schema = _TOOLS_BY_NAME[name].input_schema
    assert set(schema["required"]) == required
    assert schema["additionalProperties"] is False
    assert required <= set(schema["properties"])


def test_confirm_is_const_true_and_expiry_bounded():
    create = _TOOLS_BY_NAME["generation_schedule_create"].input_schema["properties"]["confirm"]
    assert create == {"type": "boolean", "const": True}
    expiry = _TOOLS_BY_NAME["confirm_card_request"].input_schema["properties"]["expires_in_sec"]
    assert expiry["minimum"] == 1 and expiry["maximum"] == 3600


def test_no_render_option_exposed_anywhere():
    for name in NEW_TOOLS:
        spec = _TOOLS_BY_NAME[name]
        blob = json.dumps(spec.input_schema).lower() + spec.description.lower()
        assert "render_mp4" not in blob
        assert "render_mp4" not in spec.input_schema["properties"]


@pytest.mark.parametrize("name", NEW_TOOLS)
async def test_unknown_argument_including_render_mp4_rejected(name):
    server, rec = _server()
    args = {**_ok_args(name), "render_mp4": True}
    resp = await _call(server, _auth(allow_generate=True), name, args)
    assert resp["error"]["code"] == -32602
    assert "UNKNOWN_ARGUMENT" in resp["error"]["message"]
    assert rec.calls == []


@pytest.mark.parametrize("name", NEW_TOOLS)
async def test_missing_required_argument_is_invalid_params(name):
    server, rec = _server()
    for key in _TOOLS_BY_NAME[name].input_schema["required"]:
        if key == "project_id":
            continue
        args = {k: v for k, v in _ok_args(name).items() if k != key}
        resp = await _call(server, _auth(allow_generate=True), name, args)
        assert resp["error"]["code"] == -32602, (name, key)
    assert rec.calls == []


# ============================ C. 閘門（-32003） ============================

@pytest.mark.parametrize("name", NEW_WRITE)
async def test_write_tools_forbidden_for_read_only_token(name):
    server, rec = _server()
    resp = await _call(server, _auth(allow_write=False, allow_generate=True), name, _ok_args(name))
    assert resp["error"]["code"] == -32003
    assert resp["error"]["data"]["code"] == "MCP_WRITE_FORBIDDEN"
    assert rec.calls == []


async def test_schedule_create_requires_generate_scope():
    server, rec = _server()
    resp = await _call(server, _auth(allow_write=True, allow_generate=False),
                       "generation_schedule_create", _ok_args("generation_schedule_create"))
    assert resp["error"]["code"] == -32003
    assert resp["error"]["data"]["code"] == "MCP_GENERATE_FORBIDDEN"
    assert rec.calls == []


async def test_card_request_is_not_behind_generate_gate():
    # 建 pending 卡不是生成：generate 被明確拒絕時仍可（只要有 write）。
    server, rec = _server()
    resp = await _call(server, _auth(allow_write=True, allow_generate=False),
                       "confirm_card_request", _ok_args("confirm_card_request"))
    assert "error" not in resp
    assert rec.calls[0][0] == "confirm_card_request"


@pytest.mark.parametrize("name", NEW_READ)
async def test_read_tools_work_for_read_only_token(name):
    server, rec = _server()
    resp = await _call(server, _auth(allow_write=False, allow_generate=False), name, _ok_args(name))
    assert "error" not in resp
    assert rec.calls[0][0] == name


@pytest.mark.parametrize("name", NEW_TOOLS)
async def test_cross_project_forbidden(name):
    server, rec = _server()
    args = {**_ok_args(name), "project_id": 202}
    resp = await _call(server, _auth(allow_generate=True), name, args)
    assert resp["error"]["code"] == -32003
    assert resp["error"]["data"]["code"] == "MCP_PROJECT_FORBIDDEN"
    assert rec.calls == []


async def test_tools_list_write_permitted_flags():
    server, _ = _server()

    async def flags(auth):
        resp = await server.handle_jsonrpc(auth, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        return {t["name"]: t["annotations"] for t in resp["result"]["tools"] if t["name"] in NEW_TOOLS}

    ro = await flags(_auth(allow_write=False))
    assert ro["confirm_card_request"]["writePermitted"] is False
    assert ro["generation_schedule_create"]["writePermitted"] is False
    assert ro["confirm_card_status"]["writePermitted"] is True
    assert ro["generation_schedule_list"]["readOnlyHint"] is True

    no_gen = await flags(_auth(allow_write=True, allow_generate=False))
    assert no_gen["confirm_card_request"]["writePermitted"] is True
    assert no_gen["generation_schedule_create"]["writePermitted"] is False

    full = await flags(_auth(allow_write=True, allow_generate=True))
    assert full["generation_schedule_create"]["writePermitted"] is True
    assert full["generation_schedule_create"]["readOnlyHint"] is False
    assert full["confirm_card_status"]["idempotentHint"] is True
    assert full["generation_schedule_create"]["idempotentHint"] is False


# ============================ D. confirm 嚴格 True ============================

@pytest.mark.parametrize("bad", [False, "true", "True", 1, 0, None, [], {}])
async def test_schedule_create_confirm_must_be_strict_true(bad):
    server, rec = _server()
    args = {**_ok_args("generation_schedule_create"), "confirm": bad}
    resp = await _call(server, _auth(allow_generate=True), "generation_schedule_create", args)
    assert resp["error"]["code"] == -32602
    assert rec.calls == []


async def test_schedule_create_passes_through_when_all_gates_ok():
    server, rec = _server()
    resp = await _call(server, _auth(allow_generate=True), "generation_schedule_create",
                       _ok_args("generation_schedule_create"))
    assert "error" not in resp
    action, args = rec.calls[0]
    assert action == "generation_schedule_create"
    assert args["confirm"] is True and args["project_id"] == 101


async def test_preprod_commit_confirm_message_unchanged():
    server, _ = _server()
    resp = await _call(server, _auth(), "preprod_commit",
                       {"project_id": 101, "plan": {}, "confirm": "true"})
    assert resp["error"]["code"] == -32602
    assert "CONFIRM_REQUIRED: preprod_commit requires confirm=True" in resp["error"]["message"]


# ============================ E. 宿主未實作 → fail-closed ============================

@pytest.mark.parametrize("name", NEW_TOOLS)
async def test_without_project_data_service_fails_closed(name):
    async def resolver(project_id: int):
        raise AssertionError("no canvas")

    server = UniversalDirectorMcpServer(resolver)  # 無 project_data_service
    resp = await _call(server, _auth(allow_generate=True), name, _ok_args(name))
    assert resp["error"]["code"] == -32602
    assert "PROJECT_DATA_SERVICE_UNAVAILABLE" in resp["error"]["message"]


@pytest.mark.parametrize("name", NEW_TOOLS)
async def test_agent_host_without_handler_returns_unknown_action(name):
    class _Db:
        async def get(self, *a, **k):
            return None

        async def rollback(self):
            pass

        def add(self, *a, **k):
            pass

        async def commit(self):
            pass

        async def flush(self):
            pass

    server = _build_agent_mcp_server(_Db(), frozenset({101}), actor_id=7)
    resp = await _call(server, _auth(allow_generate=True), name, _ok_args(name))
    assert resp["error"]["code"] == -32602
    assert "UNKNOWN_PROJECT_DATA_ACTION" in resp["error"]["message"]
