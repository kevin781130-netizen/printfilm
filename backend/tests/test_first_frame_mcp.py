"""G3-S5：MCP 首幀工具／binding／trusted 接線。全程記憶體 canvas 與假服務，不碰 GPU/DB。"""
from __future__ import annotations

import inspect
from copy import deepcopy
from types import SimpleNamespace
from typing import Any

import pytest

import app.printfilm_studio.mcp_server as ms
from app.printfilm_studio.mcp_server import McpAuthContext, UniversalDirectorMcpServer

SHA = "a" * 64
SHA2 = "b" * 64
PID, SID = 101, "shot-01"


class Canvas:
    def __init__(self, first_frame="default"):
        ff = {"sha256": SHA, "media_url": "/static/x.png", "width": 64, "height": 36, "artifact_path": "SERVER/SECRET.png",
              "approval_state": "pending", "approved_sha256": None, "approver": None, "stale": False,
              "stale_reason": "", "generated_at": 1.0}
        shot = {"revision": 2, "prompt": "p", "previs": {"sha256": "p" * 64, "stale": False}}
        if first_frame == "default":
            shot["first_frame"] = ff
        elif first_frame is not None:
            shot["first_frame"] = first_frame
        self.doc = {"version": 1, "toonflowCanvas": True, "nodes": [], "edges": [],
                    "production": {"schema_version": 1, "project_id": PID, "assets": {}, "shots": {SID: shot}}}
        self.version, self.saves = 1, []

    async def load(self):
        return deepcopy(self.doc), self.version

    async def save(self, document, *, trusted_first_frame_write: bool = False):
        self.saves.append({"trusted": trusted_first_frame_write})
        self.doc, self.version = deepcopy(document), self.version + 1
        return self.version


@pytest.fixture
def setup(monkeypatch):
    canvas = Canvas()
    services = []

    async def resolver(pid):
        return canvas

    async def production_service(action, args):
        services.append((action, args))
        return {"ok": True}

    monkeypatch.setattr(ms, "prepare_video_generation",
                        lambda doc, **kw: {"previs_sha256": "p" * 64, "storyboard_revision": 2, "model_id": kw["model_id"]})
    server = UniversalDirectorMcpServer(resolver, production_service=production_service)
    auth = McpAuthContext(principal_id="bot-1", allowed_project_ids=frozenset({PID}), allow_write=True, allow_generate=True)
    return SimpleNamespace(server=server, auth=auth, canvas=canvas, services=services)


async def call(s, tool, **args):
    return await s.server.call_tool(s.auth, tool, {"project_id": PID, **args})


def approve_in_doc(canvas, sha=SHA):
    ff = canvas.doc["production"]["shots"][SID]["first_frame"]
    ff["approval_state"], ff["approved_sha256"] = "approved", sha


def test_new_tool_registered_with_risk_edit_and_import_ok():
    spec = ms._TOOLS_BY_NAME["production_request_first_frame_approval"]
    assert spec.risk_level == ms.RISK_EDIT and spec.mutating is True
    assert ms._TOOL_RISK_LEVELS["production_request_first_frame_approval"] == ms.RISK_EDIT
    assert set(ms._TOOL_RISK_LEVELS) == {t.name for t in ms.MCP_TOOLS}
    assert "expected_first_frame_sha256" in spec.input_schema["required"]


@pytest.mark.asyncio
async def test_request_approval_requires_expected_sha(setup):
    with pytest.raises(ValueError, match="MISSING_REQUIRED_ARGUMENT"):
        await call(setup, "production_request_first_frame_approval", shot_id=SID)
    with pytest.raises(ValueError, match="MISSING_REQUIRED_ARGUMENT"):
        await call(setup, "production_request_first_frame_approval", shot_id=SID, expected_first_frame_sha256="")


@pytest.mark.asyncio
async def test_request_approval_stale_sha_rejected_and_no_write(setup):
    with pytest.raises(ValueError, match="STALE_FIRST_FRAME"):
        await call(setup, "production_request_first_frame_approval", shot_id=SID, expected_first_frame_sha256=SHA2)
    assert setup.canvas.saves == []


@pytest.mark.asyncio
async def test_request_approval_returns_public_card_without_server_path_and_does_not_write(setup):
    out = await call(setup, "production_request_first_frame_approval", shot_id=SID, expected_first_frame_sha256=SHA)
    card = out["approval_card"]
    assert card["sha256"] == SHA and card["approval_state"] == "pending" and out["ready_for_dispatch"] is False
    assert "artifact_path" not in card and "approver" not in card and "SECRET" not in repr(out)
    assert setup.canvas.saves == []                       # 只回卡片，不寫入


@pytest.mark.asyncio
async def test_bot_can_never_approve_on_behalf_of_user(setup):
    with pytest.raises(ValueError, match="FIRST_FRAME_APPROVAL_REQUIRES_USER"):
        await call(setup, "production_request_first_frame_approval", shot_id=SID,
                   expected_first_frame_sha256=SHA, decision="approved")
    with pytest.raises(ValueError, match="FIRST_FRAME_APPROVAL_REQUIRES_USER"):
        await call(setup, "production_request_first_frame_approval", shot_id=SID,
                   expected_first_frame_sha256=SHA, decision="whatever")
    assert setup.canvas.saves == []
    assert setup.canvas.doc["production"]["shots"][SID]["first_frame"]["approval_state"] == "pending"


@pytest.mark.asyncio
async def test_reject_goes_through_s2_pure_function_with_trusted_write_only_here(setup):
    approve_in_doc(setup.canvas)
    out = await call(setup, "production_request_first_frame_approval", shot_id=SID,
                     expected_first_frame_sha256=SHA, decision="rejected")
    assert setup.canvas.saves == [{"trusted": True}]
    ff = setup.canvas.doc["production"]["shots"][SID]["first_frame"]
    assert ff["approval_state"] == "rejected" and ff["approved_sha256"] is None and ff["approver"] == "mcp:bot-1"
    assert out["ready_for_dispatch"] is False


@pytest.mark.asyncio
async def test_generic_write_tools_never_pass_trusted(setup):
    await call(setup, "production_upsert_asset", asset_id="char-1", kind="character", name="A", media_url="http://x/a.png")
    await call(setup, "production_confirm_asset", asset_id="char-1")
    assert setup.canvas.saves and all(s["trusted"] is False for s in setup.canvas.saves)


def test_only_one_trusted_true_call_site_in_mcp_server():
    src = inspect.getsource(ms)
    assert src.count("trusted_first_frame_write=True") == 1


@pytest.mark.asyncio
async def test_prepare_video_binding_blocked_until_user_approves(setup):
    out = await call(setup, "production_prepare_video", shot_id=SID, model_id="m")
    b = out["binding"]
    assert b["first_frame_required"] is True and b["first_frame_ready"] is False
    assert b["blockers"] == ["FIRST_FRAME_NOT_APPROVED"] and b["expected_first_frame_sha256"] == SHA
    assert b["expected_previs_sha256"] == "p" * 64 and b["expected_storyboard_revision"] == 2
    assert "SECRET" not in repr(out)
    approve_in_doc(setup.canvas)                           # 用戶核准（模擬 REST 路徑寫入）
    b2 = (await call(setup, "production_prepare_video", shot_id=SID, model_id="m"))["binding"]
    assert b2["first_frame_ready"] is True and b2["blockers"] == []


@pytest.mark.asyncio
async def test_prepare_video_stale_first_frame_blocker(setup):
    setup.canvas.doc["production"]["shots"][SID]["first_frame"]["stale"] = True
    b = (await call(setup, "production_prepare_video", shot_id=SID, model_id="m"))["binding"]
    assert b["blockers"] == ["STALE_FIRST_FRAME"] and b["first_frame_ready"] is False
    assert b["expected_first_frame_sha256"] is None


@pytest.mark.asyncio
async def test_prepare_video_without_first_frame_legacy_behaviour(monkeypatch):
    canvas = Canvas(first_frame=None)

    async def resolver(pid):
        return canvas
    monkeypatch.setattr(ms, "prepare_video_generation",
                        lambda doc, **kw: {"previs_sha256": "p" * 64, "storyboard_revision": 2})
    server = UniversalDirectorMcpServer(resolver)
    auth = McpAuthContext(principal_id="x", allowed_project_ids=frozenset({PID}))
    out = await server.call_tool(auth, "production_prepare_video", {"project_id": PID, "shot_id": SID, "model_id": "m"})
    assert out["previs_sha256"] == "p" * 64 and out["storyboard_revision"] == 2        # 原欄位不變
    b = out["binding"]
    assert b["first_frame_required"] is False and b["blockers"] == [] and b["expected_first_frame_sha256"] is None


@pytest.mark.asyncio
async def test_dispatch_forwards_optional_expected_first_frame_sha_and_old_calls_unchanged(setup):
    base = dict(shot_id=SID, model_id="m", expected_previs_sha256="p" * 64, expected_storyboard_revision=2)
    await call(setup, "production_dispatch_video", **base)                                   # 舊呼叫：不帶新欄位
    await call(setup, "production_dispatch_video", **base, expected_first_frame_sha256=SHA)
    (a1, args1), (a2, args2) = setup.services
    assert a1 == a2 == "dispatch" and "expected_first_frame_sha256" not in args1
    assert args2["expected_first_frame_sha256"] == SHA
    assert "expected_first_frame_sha256" in ms._TOOLS_BY_NAME["production_dispatch_video"].input_schema["properties"]
    assert "expected_first_frame_sha256" not in ms._TOOLS_BY_NAME["production_dispatch_video"].input_schema["required"]


@pytest.mark.asyncio
async def test_record_first_frame_sha_mismatch_is_stale_and_absent_param_unchanged(setup, monkeypatch):
    setup.canvas.doc["production"]["shots"][SID]["video_task"] = {"task_id": "t", "first_frame_sha256": SHA}
    called = []
    monkeypatch.setattr(ms.UniversalDirectorMcpServer, "_resolve_media_file", lambda self, pid, f: (_ for _ in ()).throw(RuntimeError("reached media")))
    args = dict(shot_id=SID, task_id="t", model_id="m", media_file="x.mp4", expected_previs_sha256="p" * 64, expected_storyboard_revision=2)
    with pytest.raises(ValueError, match="STALE_FIRST_FRAME"):
        await call(setup, "production_record_video", **args, expected_first_frame_sha256=SHA2)
    with pytest.raises(RuntimeError, match="reached media"):                    # 相符／未帶 → 進入原流程
        await call(setup, "production_record_video", **args, expected_first_frame_sha256=SHA)
    with pytest.raises(RuntimeError, match="reached media"):
        await call(setup, "production_record_video", **args)


# ---- 宿主端：api/admin|agent 的 port 與 service ----

class FakeDB:
    async def get(self, model, ident, **kw):
        return SimpleNamespace(id=1, user_id=1, closed_at=None)

    async def commit(self): pass
    async def rollback(self): pass


@pytest.mark.asyncio
@pytest.mark.parametrize("which", ["admin", "agent"])
async def test_ports_pass_trusted_flag_default_false(which, monkeypatch):
    seen = []

    async def fake_save(db, project, user, document, version, **kw):
        seen.append(kw)
        return SimpleNamespace(document_version=version + 1)
    import app.printfilm_studio.canvas.service as cs
    monkeypatch.setattr(cs, "save", fake_save)
    if which == "admin":
        import app.api.admin.mcp as m
        async def fake_get_project(db, pid, user): return SimpleNamespace(id=1)
        monkeypatch.setattr(cs, "get_project", fake_get_project)
        port = m._DbCanvasPort(FakeDB(), 1, SimpleNamespace(id=1))
    else:
        import app.api.agent.mcp as m
        port = m._AgentCanvasPort(FakeDB(), 1)
    await port.save({"nodes": []})
    await port.save({"nodes": []}, trusted_first_frame_write=True)
    assert seen == [{"trusted_first_frame_write": False}, {"trusted_first_frame_write": True}]


@pytest.mark.asyncio
async def test_admin_service_forwards_first_frame_sha_to_dispatch_and_retry(monkeypatch):
    import app.api.admin.mcp as m
    import app.printfilm_studio.production_dispatch as pd
    got = {}

    async def fake_dispatch(db, **kw):
        got.update(kw)
        return {"task_id": "t"}
    monkeypatch.setattr(pd, "dispatch_production_video", fake_dispatch)
    server = m._build_mcp_server(FakeDB(), SimpleNamespace(id=1))
    base = {"project_id": 1, "shot_id": SID, "model_id": "m", "expected_previs_sha256": "p", "expected_storyboard_revision": 2}
    await server._production_service("dispatch", {**base, "expected_first_frame_sha256": SHA})
    assert got["expected_first_frame_sha256"] == SHA
    got.clear()
    await server._production_service("dispatch", base)
    assert got["expected_first_frame_sha256"] is None                         # 舊呼叫：None
    import app.printfilm_studio.production_lifecycle as lc
    rgot = {}

    async def fake_retry(db, **kw):
        rgot.update(kw)
        return {"task_id": "t2"}
    monkeypatch.setattr(lc, "retry_production_video", fake_retry)
    await server._production_service("retry", {**base, "expected_first_frame_sha256": SHA, "retry_of": "task-1"})
    assert rgot["expected_first_frame_sha256"] == SHA and rgot["retry_of"] == "task-1"
    rgot.clear()
    await server._production_service("retry", {**base, "retry_of": "task-1"})
    assert rgot["expected_first_frame_sha256"] is None                       # 無首幀：舊行為
