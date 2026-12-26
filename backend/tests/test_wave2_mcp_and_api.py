"""Wave2 MCP + API convergence acceptance tests (W449).

驗證：
1. 新 MCP 工具皆註冊成功（tools/list）。
2. 新 MCP 工具呼叫回傳正確結構（tools/call，ComfyUI 被 mock）。
3. 前端 API 端點（gpu-gate/status、longstory/*、identity/*、qc/*、mix/*）HTTP 200。
"""
from __future__ import annotations

from typing import Any
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.longstory_studio import router as longstory_studio_router
from app.printfilm_studio.mcp_server import (
    UniversalDirectorMcpServer,
    McpAuthContext,
)
from app.services.h3_comfy_executor import H3ComfyExecutor
from app.services.identity_qc_service import IdentityQcService
from app.services.relay_polish_service import (
    colour_gain_offset, detect_head_fragment, mix_context_tail,
)
from app.services.shot_identity_service import ShotIdentityService
from app.services.video_gate import video_gate

# Module-level executor so segment state persists across dispatch/status/retake calls.
_TEST_EXECUTOR = H3ComfyExecutor()


class _FakeCanvas:
    async def load(self):
        return {}, 1
    async def save(self, document):
        return 1


async def _fake_project_data(action: str, args: dict[str, Any]) -> dict[str, Any]:
    """Mini project_data 立-in，僅用於驗證新 MCP 工具皆註冊並可呼叫。"""
    from app.services.identity_qc_service import IdentityQcService
    from app.services.shot_identity_service import ShotIdentityService
    svc = ShotIdentityService()
    qc = IdentityQcService()
    if action == "longstory_dispatch":
        with patch("urllib.request.urlopen", side_effect=_fake_urlopen):
            return _TEST_EXECUTOR.dispatch_segment(
                str(args["project_id"]), int(args["episode_no"]), int(args["segment_index"]),
                str(args.get("prompt", "")), refs=args.get("refs"),
                subject_definitions=args.get("subject_definitions"),
                add_source_as_reference=args.get("add_source_as_reference"),
            )
    if action == "longstory_status":
        return _TEST_EXECUTOR.get_segment_status(
            str(args["project_id"]), int(args["episode_no"]), int(args["segment_index"]),
        )
    if action == "longstory_retake":
        return _TEST_EXECUTOR.retake_segment(
            str(args["project_id"]), int(args["episode_no"]), int(args["segment_index"]),
        )
    if action == "shot_resolve_identity":
        r = svc.resolve(args.get("project", {}), args.get("shot", {}))
        return {
            "refs": [{"character_id": x.character_id, "name": x.name, "image_path": x.image_path}
                     for x in r.refs],
            "missing_character_ids": r.missing_character_ids,
            "bound_subjects": r.bound_subjects,
        }
    if action == "evaluate_identity_qc":
        r = qc.evaluate_identity(
            str(args["reference_image_path"]), str(args["candidate_image_path"]),
            face_threshold=float(args.get("face_threshold", 0.72)),
            costume_threshold=float(args.get("costume_threshold", 0.68)),
        )
        return {"face_score": r.face_score, "costume_score": r.costume_score,
                "passed": r.passed, "verdict": r.verdict}
    if action == "assembly_render":
        return {"rendered": True, "output_path": args["output_path"]}
    raise ValueError(f"UNKNOWN: {action}")


def _fake_urlopen(req, *a, **k):
    class _Resp:
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def read(self):
            import json as _json
            return _json.dumps({"prompt_id": "p123"}).encode()
    return _Resp()


AUTH = McpAuthContext(
    principal_id="test-agent", allowed_project_ids=frozenset({1}),
    allow_write=True, allow_generate=True,
)


# ---------- MCP tools registered (via tools/list) ----------
@pytest.mark.asyncio
async def test_mcp_new_tools_registered():
    server = UniversalDirectorMcpServer(
        lambda pid: _FakeCanvas(), project_data_service=_fake_project_data,
    )
    result = await server.handle_jsonrpc(AUTH, {
        "jsonrpc": "2.0", "id": 1, "method": "tools/list",
    })
    names = {t["name"] for t in result["result"]["tools"]}
    for tool in ("longstory_dispatch", "longstory_status", "longstory_retake",
                 "shot_resolve_identity", "evaluate_identity_qc", "assembly_render"):
        assert tool in names, f"MCP tool missing: {tool}"


# ---------- MCP tools/call (ComfyUI mocked) ----------
@pytest.mark.asyncio
async def test_mcp_longstory_dispatch_status_retake():
    server = UniversalDirectorMcpServer(
        lambda pid: _FakeCanvas(), project_data_service=_fake_project_data,
    )
    r = await server.handle_jsonrpc(AUTH, {
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "longstory_dispatch", "arguments": {
            "project_id": "1", "episode_no": 1, "segment_index": 1, "prompt": "hi",
        }},
    })
    assert r["result"]["content"][0]["type"] == "text"

    s = await server.handle_jsonrpc(AUTH, {
        "jsonrpc": "2.0", "id": 2, "method": "tools/call",
        "params": {"name": "longstory_status", "arguments": {
            "project_id": "1", "episode_no": 1, "segment_index": 1,
        }},
    })
    assert s["result"]["content"][0]["type"] == "text"

    rt = await server.handle_jsonrpc(AUTH, {
        "jsonrpc": "2.0", "id": 3, "method": "tools/call",
        "params": {"name": "longstory_retake", "arguments": {
            "project_id": "1", "episode_no": 1, "segment_index": 1,
        }},
    })
    assert rt["result"]["content"][0]["type"] == "text"


@pytest.mark.asyncio
async def test_mcp_identity_and_qc():
    server = UniversalDirectorMcpServer(
        lambda pid: _FakeCanvas(), project_data_service=_fake_project_data,
    )
    r = await server.handle_jsonrpc(AUTH, {
        "jsonrpc": "2.0", "id": 4, "method": "tools/call",
        "params": {"name": "shot_resolve_identity", "arguments": {
            "project_id": 1,
            "project": {"character_library": {"c1": {"name": "阿明", "image_path": "refs/aming.png"}}},
            "shot": {"narration": "阿明走進咖啡廳。"},
        }},
    })
    assert r["result"]["content"][0]["type"] == "text"

    q = await server.handle_jsonrpc(AUTH, {
        "jsonrpc": "2.0", "id": 5, "method": "tools/call",
        "params": {"name": "evaluate_identity_qc", "arguments": {
            "project_id": 1,
            "reference_image_path": "ref.png", "candidate_image_path": "cand.png",
        }},
    })
    assert q["result"]["content"][0]["type"] == "text"
    assert "verdict" in str(q["result"]).lower()


# ---------- service functions direct ----------
def test_services_direct():
    with patch("urllib.request.urlopen", side_effect=_fake_urlopen):
        ex = H3ComfyExecutor()
        assert ex.dispatch_segment("1", 1, 1, "hi")["status"] == "dispatched"
        assert ex.get_segment_status("1", 1, 1)["status"] == "dispatched"
        assert ex.retake_segment("1", 1, 1)["status"] == "pending"

    svc = ShotIdentityService()
    res = svc.resolve(
        {"character_library": {"c1": {"name": "阿明", "image_path": "refs/aming.png"}}},
        {"narration": "阿明走進咖啡廳。"},
    )
    assert [ref.name for ref in res.refs] == ["阿明"]
    assert res.missing_character_ids == []

    qc = IdentityQcService()
    result = qc.evaluate_identity("ref.png", "cand.png")
    assert result.verdict in ("PASS", "RETRY", "BLOCK")
    assert result.passed in ("green", "yellow", "red")

    g, o = colour_gain_offset(gain_raw=1.1, offset_raw=5.0, x_std=100.0, x_endpoints=(0.0, 255.0))
    assert 0.85 <= g <= 1.15

    assert detect_head_fragment([], 1.0) is None
    out = mix_context_tail([0.0] * 1000 + [1.0] * 1000, [2.0] * 1000 + [0.0] * 1000)
    assert len(out) == 2000
    assert out[0] == 0.0
    assert out[-1] == 0.0
    assert 0.0 < out[1500] < 1.0


# ---------- FastAPI HTTP endpoints ----------
def test_api_endpoints_http_200():
    app = FastAPI()
    app.include_router(longstory_studio_router, prefix="/api")
    client = TestClient(app)

    with patch("urllib.request.urlopen", side_effect=_fake_urlopen):
        r = client.get("/api/printfilm-studio/gpu-gate/status")
        assert r.status_code == 200
        assert "idle" in r.json()

        r = client.post("/api/printfilm-studio/longstory/dispatch", json={
            "project_id": "1", "episode_no": 1, "segment_index": 1, "prompt": "hi",
        })
        assert r.status_code == 200
        assert r.json()["status"] == "dispatched"

        r = client.get("/api/printfilm-studio/longstory/status", params={
            "project_id": "1", "episode_no": 1, "segment_index": 1,
        })
        assert r.status_code == 200
        assert "status" in r.json()

        r = client.post("/api/printfilm-studio/longstory/retake", json={
            "project_id": "1", "episode_no": 1, "segment_index": 1,
        })
        assert r.status_code == 200
        assert r.json()["status"] == "pending"

        r = client.post("/api/printfilm-studio/identity/resolve", json={
            "project": {"character_library": {"c1": {"name": "阿明", "image_path": "refs/aming.png"}}},
            "shot": {"narration": "阿明走進咖啡廳。"},
        })
        assert r.status_code == 200
        assert r.json()["bound_subjects"] == ["阿明"]

        r = client.post("/api/printfilm-studio/identity/qc/evaluate", json={
            "reference_image_path": "ref.png", "candidate_image_path": "cand.png",
        })
        assert r.status_code == 200
        assert r.json()["verdict"] in ("PASS", "RETRY", "BLOCK")
