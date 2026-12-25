"""FP-2（W2473／S2）唯讀 MCP 工具測試：三視圖狀態／時間軸讀取／階段預算／MV 音訊節拍。

覆蓋：
- 註冊／協議：5 支新工具在 MCP_TOOLS／risk／idempotent／outputSchema／actions；
  tools/list 標注（readOnlyHint/writePermitted/idempotentHint/risk_level）；計數 49。
- 授權邊界（P1）：跨專案 -32003 MCP_PROJECT_FORBIDDEN；缺 project_id／必填參數 -32602；
  唯讀 token（allow_write=False）可呼叫讀工具。
- handler 薄包裝（P2）：timeline_get_cut（cut＋clips 序列化／不存在 -32002）、
  timeline_list_cuts（空列表合法）、get_phase_estimate（fen/yuan／專案不存在 -32002）、
  drama_get_turnaround_status（completed／unknown→pending／路徑過濾）、
  mv_audio_timeline_plan（真函式：beats/轉場/gap；壞 scenes -32602）。
- 安全（P1/P2）：輸出無本機路徑（image_paths basename 過濾）；惡意字串（控制字元/
  穿越 task_id、scenes 注入）不崩潰、不洩漏、被服務層拒止。
斷言僅用穩定錯誤碼／結構，不寫死 stdlib 訊息全文。
"""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from app.api.agent.mcp import _build_agent_mcp_server
from app.printfilm_studio.mcp_server import (
    MCP_TOOLS,
    _IDEMPOTENT_TOOLS,
    _PROJECT_DATA_ACTIONS,
    _TOOL_RISK_LEVELS,
    _TOOLS_BY_NAME,
    McpAuthContext,
    UniversalDirectorMcpServer,
)

NEW_READ_TOOLS = [
    "drama_get_turnaround_status",
    "timeline_get_cut",
    "timeline_list_cuts",
    "get_phase_estimate",
    "mv_audio_timeline_plan",
]


class _RecordingData:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def __call__(self, action: str, args: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((action, dict(args)))
        return {"recorded": action}


def _auth(projects=frozenset({101}), *, allow_write=False, allow_generate=None):
    return McpAuthContext(principal_id="fp2-test", allowed_project_ids=projects,
                          allow_write=allow_write, allow_generate=allow_generate)


def _make_recording_server():
    data = _RecordingData()

    async def resolver(project_id: int):
        raise AssertionError("canvas resolver must not be called by read tools")

    server = UniversalDirectorMcpServer(resolver, project_data_service=data)
    return server, data


class _FakeDb:
    def __init__(self, project: Any = None) -> None:
        self._project = project
        self.rollbacks = 0

    async def get(self, model, pk, **kw):
        return self._project

    async def rollback(self):
        self.rollbacks += 1


def _make_handler_server(project: Any = None):
    db = _FakeDb(project=project)
    server = _build_agent_mcp_server(db, frozenset({101}), actor_id=7)
    return server, db


async def _call(server, auth, name, arguments, req_id=1):
    return await server.handle_jsonrpc(
        auth, {"jsonrpc": "2.0", "id": req_id, "method": "tools/call",
               "params": {"name": name, "arguments": arguments}})


# ============================ A. 註冊／協議 ============================

def test_new_read_tools_registered():
    assert len(MCP_TOOLS) == 55  # 53 + G6 +2（計數同步，非弱化）
    for name in NEW_READ_TOOLS:
        spec = _TOOLS_BY_NAME[name]
        assert spec.mutating is False, name
        assert spec.project_scoped is True, name
        assert _TOOL_RISK_LEVELS[name] == "READ_ONLY", name
        assert name in _IDEMPOTENT_TOOLS, name
        assert _PROJECT_DATA_ACTIONS[name] == name, name


async def test_tools_list_annotations_for_new_read_tools():
    server, _ = _make_recording_server()
    listed = await server.handle_jsonrpc(
        _auth(), {"jsonrpc": "2.0", "id": 5, "method": "tools/list"})
    tools = {t["name"]: t for t in listed["result"]["tools"]}
    assert len(tools) == 55  # 53 + G6 +2（計數同步，非弱化）
    for name in NEW_READ_TOOLS:
        tool = tools[name]
        assert tool["risk_level"] == "READ_ONLY", name
        ann = tool["annotations"]
        assert ann["readOnlyHint"] is True, name
        assert ann["writePermitted"] is True, name   # 唯讀 token 即可用讀工具
        assert ann["idempotentHint"] is True, name
        assert ann["destructiveHint"] is False, name
        assert tool["outputSchema"]["type"] == "object", name


async def test_cross_project_forbidden():
    server, data = _make_recording_server()
    resp = await _call(server, _auth(frozenset({101})), "timeline_list_cuts",
                       {"project_id": 999})
    assert resp["error"]["code"] == -32003
    assert resp["error"]["data"]["code"] == "MCP_PROJECT_FORBIDDEN"
    assert data.calls == []          # 權限拒絕發生在委派之前


async def test_missing_project_id_rejected():
    server, data = _make_recording_server()
    for name in NEW_READ_TOOLS:
        resp = await _call(server, _auth(), name, {})
        assert resp["error"]["code"] == -32602, name
        assert "MISSING_PROJECT_ID" in resp["error"]["message"], name
    assert data.calls == []


@pytest.mark.parametrize("name,arguments", [
    ("drama_get_turnaround_status", {"project_id": 101}),
    ("timeline_get_cut", {"project_id": 101}),
    ("get_phase_estimate", {"project_id": 101}),
    ("mv_audio_timeline_plan", {"project_id": 101}),
])
async def test_missing_required_argument_rejected(name, arguments):
    server, data = _make_recording_server()
    resp = await _call(server, _auth(), name, arguments)
    assert resp["error"]["code"] == -32602, name
    assert "MISSING_REQUIRED_ARGUMENT" in resp["error"]["message"], name
    assert data.calls == []


async def test_read_token_can_call_reads_and_dispatch_reaches_service():
    server, data = _make_recording_server()
    auth = _auth(allow_write=False)     # 唯讀 token
    for name in NEW_READ_TOOLS:
        args = {"project_id": 101}
        if name == "drama_get_turnaround_status":
            args["task_id"] = "t1"
        elif name == "timeline_get_cut":
            args["cut_name"] = "rough_cut"
        elif name == "get_phase_estimate":
            args["phase"] = "videos"
        elif name == "mv_audio_timeline_plan":
            args["scenes"] = [{"scene_index": 1}]
        resp = await _call(server, auth, name, args)
        assert "error" not in resp, (name, resp)
        assert resp["result"]["isError"] is False, name
    actions = [action for action, _ in data.calls]
    assert actions == NEW_READ_TOOLS
    for _, args in data.calls:
        assert args["project_id"] == 101


# ==================== B. handler 薄包裝（fake db＋monkeypatch） ====================

def _fake_cut(**over):
    base = dict(id=5, project_id=101, name="rough_cut", title="Rough",
                description="", version=2, created_at=None, updated_at=None)
    base.update(over)
    return SimpleNamespace(**base)


def _fake_clip(**over):
    base = dict(id=9, cut_id=5, track_kind="video", track_index=1,
                media_ref="m.mp4", shot_ref="s1", clip_ref="c1",
                source_version="v1", source_in_ms=0, source_out_ms=3000,
                duration_ms=3000, timeline_start_ms=0, timeline_end_ms=3000,
                transition="fade", transition_duration_ms=500, label="",
                enabled=True, properties={}, created_at=None, updated_at=None)
    base.update(over)
    return SimpleNamespace(**base)


async def test_timeline_get_cut_wraps_service(monkeypatch):
    from app.services import timeline_v3 as tl

    async def fake_get_cut(db, pid, name):
        assert (pid, name) == (101, "rough_cut")
        return _fake_cut()

    async def fake_list_clips(db, pid, name, **kw):
        assert (pid, name) == (101, "rough_cut")
        return [_fake_clip(), _fake_clip(id=10, duration_ms=1500,
                                         timeline_start_ms=3000,
                                         timeline_end_ms=4500, transition="cut")]

    monkeypatch.setattr(tl, "get_timeline_cut", fake_get_cut)
    monkeypatch.setattr(tl, "list_timeline_clips", fake_list_clips)
    server, _ = _make_handler_server()
    resp = await _call(server, _auth(), "timeline_get_cut",
                       {"project_id": 101, "cut_name": "rough_cut"})
    assert resp["result"]["isError"] is False
    data = resp["result"]["structuredContent"]
    assert data["project_id"] == 101
    assert data["cut"]["id"] == 5 and data["cut"]["name"] == "rough_cut"
    assert len(data["clips"]) == 2
    assert data["clips"][0]["duration_ms"] == 3000
    assert data["clips"][0]["transition"] == "fade"
    assert data["clips"][1]["transition"] == "cut"


async def test_timeline_get_cut_not_found(monkeypatch):
    from app.services import timeline_v3 as tl

    async def fake_get_cut(db, pid, name):
        return None

    monkeypatch.setattr(tl, "get_timeline_cut", fake_get_cut)
    server, db = _make_handler_server()
    resp = await _call(server, _auth(), "timeline_get_cut",
                       {"project_id": 101, "cut_name": "missing"})
    assert resp["error"]["code"] == -32002
    assert resp["error"]["message"].startswith("TIMELINE_CUT_NOT_FOUND")
    assert db.rollbacks >= 1


async def test_timeline_list_cuts_including_empty(monkeypatch):
    from app.services import timeline_v3 as tl

    async def fake_list(db, pid):
        return [_fake_cut(), _fake_cut(id=6, name="fine_cut", version=1)]

    monkeypatch.setattr(tl, "list_timeline_cuts", fake_list)
    server, _ = _make_handler_server()
    resp = await _call(server, _auth(), "timeline_list_cuts", {"project_id": 101})
    data = resp["result"]["structuredContent"]
    assert [c["name"] for c in data["cuts"]] == ["rough_cut", "fine_cut"]

    async def fake_empty(db, pid):
        return []

    monkeypatch.setattr(tl, "list_timeline_cuts", fake_empty)
    resp = await _call(server, _auth(), "timeline_list_cuts", {"project_id": 101})
    assert resp["result"]["isError"] is False
    assert resp["result"]["structuredContent"]["cuts"] == []   # 空專案合法


async def test_get_phase_estimate_wraps_billing(monkeypatch):
    import app.services.billing.estimates as est

    monkeypatch.setattr(est, "estimate_phase_fen",
                        lambda project, phase: 12345)
    server, _ = _make_handler_server(project=object())
    resp = await _call(server, _auth(), "get_phase_estimate",
                       {"project_id": 101, "phase": "videos"})
    data = resp["result"]["structuredContent"]
    assert data["project_id"] == 101 and data["phase"] == "videos"
    assert data["estimate_fen"] == 12345
    assert data["estimate_yuan"] == 123.45


async def test_get_phase_estimate_project_not_found(monkeypatch):
    import app.services.billing.estimates as est

    monkeypatch.setattr(est, "estimate_phase_fen",
                        lambda project, phase: 1)
    server, db = _make_handler_server(project=None)
    resp = await _call(server, _auth(), "get_phase_estimate",
                       {"project_id": 101, "phase": "videos"})
    assert resp["error"]["code"] == -32002
    assert resp["error"]["message"].startswith("PROJECT_NOT_FOUND")
    assert db.rollbacks >= 1


async def test_get_phase_estimate_invalid_phase_maps_to_32602(monkeypatch):
    import app.services.billing.estimates as est

    def fake(project, phase):
        raise ValueError("INVALID_PHASE: unsupported phase")

    monkeypatch.setattr(est, "estimate_phase_fen", fake)
    server, db = _make_handler_server(project=object())
    resp = await _call(server, _auth(), "get_phase_estimate",
                       {"project_id": 101, "phase": "bogus"})
    assert resp["error"]["code"] == -32602
    assert "INVALID_PHASE" in resp["error"]["message"]
    assert db.rollbacks >= 1


async def test_turnaround_status_completed_and_path_filter(monkeypatch):
    import app.services.character_turnaround_service as cts

    def fake_status(self, task_id):
        return {"status": "completed", "task_id": task_id,
                "image_paths": ["E:\\comfy\\out\\front.png",
                                "/var/comfy/side.png", "back.png",
                                "../evil.png"],
                "error": "internal http://10.0.0.9:8188 detail"}

    monkeypatch.setattr(cts.CharacterTurnaroundService,
                        "get_turnaround_status", fake_status)
    server, _ = _make_handler_server()
    resp = await _call(server, _auth(), "drama_get_turnaround_status",
                       {"project_id": 101, "task_id": "t1"})
    data = resp["result"]["structuredContent"]
    assert data["project_id"] == 101 and data["status"] == "completed"
    # 路徑過濾：僅檔名；error（內部 URL）不通過。
    assert data["image_paths"] == ["front.png", "side.png", "back.png", "evil.png"]
    assert "error" not in data
    text = resp["result"]["content"][0]["text"]
    assert "\\" not in text and "E:" not in text and "10.0.0.9" not in text


async def test_turnaround_unknown_task_pending(monkeypatch):
    import app.services.character_turnaround_service as cts

    monkeypatch.setattr(cts, "_find_spec_by_task_id", lambda task_id: None)
    server, _ = _make_handler_server()
    resp = await _call(server, _auth(), "drama_get_turnaround_status",
                       {"project_id": 101, "task_id": "no-such-task"})
    data = resp["result"]["structuredContent"]
    assert data["status"] == "pending"          # 未知 task 絕不宣稱 completed
    assert data["image_paths"] == []


async def test_turnaround_cross_project_task_returns_unknown_shape(monkeypatch):
    # P2-1（IDOR）：授權專案 101 拿專案 202 的 task_id——必須與未知 task
    # 完全相同（pending／空列表），且不呼叫 service（不洩 B 檔名）。
    import app.services.character_turnaround_service as cts

    called = []

    def fake_status(self, task_id):
        called.append(task_id)
        return {"status": "completed", "task_id": task_id,
                "image_paths": ["B_secret_front.png"]}

    monkeypatch.setattr(cts, "_find_spec_by_task_id",
                        lambda task_id: SimpleNamespace(project_id=202,
                                                        task_id=task_id))
    monkeypatch.setattr(cts.CharacterTurnaroundService,
                        "get_turnaround_status", fake_status)
    server, _ = _make_handler_server()
    resp = await _call(server, _auth(), "drama_get_turnaround_status",
                       {"project_id": 101, "task_id": "task-B"})
    assert resp["result"]["isError"] is False
    data = resp["result"]["structuredContent"]
    assert data == {"project_id": 101, "task_id": "task-B",
                    "status": "pending", "image_paths": []}
    assert called == []  # 不得觸發 service（不查 ComfyUI、不洩檔名）
    assert "B_secret_front" not in resp["result"]["content"][0]["text"]


async def test_turnaround_status_runs_off_event_loop(monkeypatch):
    # P2-2：service 內同步 httpx.get 不得在 event loop 內直接呼叫；
    # fake 記錄執行執行緒，斷言與主執行緒不同（即走 asyncio.to_thread）。
    import threading

    import app.services.character_turnaround_service as cts

    seen = {}

    def fake_status(self, task_id):
        seen["thread"] = threading.get_ident()
        return {"status": "pending", "task_id": task_id, "image_paths": []}

    monkeypatch.setattr(cts, "_find_spec_by_task_id", lambda task_id: None)
    monkeypatch.setattr(cts.CharacterTurnaroundService,
                        "get_turnaround_status", fake_status)
    server, _ = _make_handler_server()
    resp = await _call(server, _auth(), "drama_get_turnaround_status",
                       {"project_id": 101, "task_id": "t-off-loop"})
    assert resp["result"]["isError"] is False
    assert seen["thread"] != threading.get_ident()  # 主執行緒即 event loop 執行緒


async def test_mv_audio_timeline_plan_real_layout():
    server, _ = _make_handler_server()
    scenes = [
        {"scene_index": 1, "narration_text": "第一段旁白",
         "video_asset_ref": "media/s1.mp4", "measured_audio_ms": 3000},
        {"scene_index": 2, "narration_text": "hello world",
         "video_asset_ref": "media/s2.mp4", "min_duration_ms": 1000},
    ]
    resp = await _call(server, _auth(), "mv_audio_timeline_plan",
                       {"project_id": 101, "scenes": scenes})
    assert resp["result"]["isError"] is False
    data = resp["result"]["structuredContent"]
    assert data["project_id"] == 101
    assert data["scene_count"] == 2
    layouts = data["scene_layouts"]
    assert layouts[0]["timeline_start_ms"] == 0
    assert layouts[0]["scene_duration_ms"] >= 3000
    assert layouts[1]["timeline_start_ms"] >= layouts[0]["timeline_end_ms"]
    assert layouts[1]["scene_duration_ms"] >= 1000
    assert data["total_duration_ms"] == layouts[-1]["timeline_end_ms"]
    assert all(lay["transition_type"] for lay in layouts)


async def test_mv_audio_timeline_plan_scene_gap():
    server, _ = _make_handler_server()
    scenes = [
        {"scene_index": 1, "narration_text": "a", "video_asset_ref": "m/a.mp4",
         "measured_audio_ms": 1000},
        {"scene_index": 2, "narration_text": "b", "video_asset_ref": "m/b.mp4",
         "measured_audio_ms": 1000},
    ]
    resp = await _call(server, _auth(), "mv_audio_timeline_plan",
                       {"project_id": 101, "scenes": scenes, "scene_gap_ms": 500})
    data = resp["result"]["structuredContent"]
    layouts = data["scene_layouts"]
    assert layouts[1]["timeline_start_ms"] == layouts[0]["timeline_end_ms"] + 500


@pytest.mark.parametrize("scenes", [
    [],
    "not-a-list",
    {"scene_index": 1},
    [5],
    [{"scene_index": 1, "bogus_field": 2}],
])
async def test_mv_audio_timeline_plan_invalid_scenes(scenes):
    server, _ = _make_handler_server()
    resp = await _call(server, _auth(), "mv_audio_timeline_plan",
                       {"project_id": 101, "scenes": scenes})
    assert resp["error"]["code"] == -32602
    assert ("AUDIO_DRIVEN" in resp["error"]["message"]
            or "INVALID_SCENES" in resp["error"]["message"])


# ==================== C. 安全（P1/P2） ====================

async def test_malicious_task_id_no_crash_no_leak(monkeypatch):
    import app.services.character_turnaround_service as cts

    monkeypatch.setattr(cts, "_find_spec_by_task_id", lambda task_id: None)
    server, _ = _make_handler_server()
    for bad in ["../../etc/passwd", "a\x00b", "'; DROP TABLE--", "..\\..\\win.ini"]:
        resp = await _call(server, _auth(), "drama_get_turnaround_status",
                           {"project_id": 101, "task_id": bad})
        assert "error" not in resp, bad          # unknown→pending，不崩潰
        data = resp["result"]["structuredContent"]
        # 無圖可洩：image_paths 恆空；task_id 回顯為用戶輸入（非伺服器路徑）。
        assert data["image_paths"] == []
        assert data["status"] == "pending"


async def test_malicious_cut_name_maps_service_error(monkeypatch):
    from app.services import timeline_v3 as tl

    async def fake_get_cut(db, pid, name):
        raise ValueError("INVALID_CUT_NAME: control characters are not allowed")

    monkeypatch.setattr(tl, "get_timeline_cut", fake_get_cut)
    server, db = _make_handler_server()
    resp = await _call(server, _auth(), "timeline_get_cut",
                       {"project_id": 101, "cut_name": "ev\x01il"})
    assert resp["error"]["code"] == -32602
    assert "INVALID_CUT_NAME" in resp["error"]["message"]
    assert db.rollbacks >= 1


async def test_malicious_narration_is_text_not_executed():
    server, _ = _make_handler_server()
    scenes = [{"scene_index": 1,
               "narration_text": "<script>alert('x')</script> $(rm -rf /) C:\\secret",
               "video_asset_ref": "m/x.mp4", "measured_audio_ms": 2000}]
    resp = await _call(server, _auth(), "mv_audio_timeline_plan",
                       {"project_id": 101, "scenes": scenes})
    assert resp["result"]["isError"] is False
    layouts = resp["result"]["structuredContent"]["scene_layouts"]
    assert layouts[0]["scene_duration_ms"] >= 2000   # 文字僅為計算輸入，無執行面


async def test_write_token_still_cannot_write_with_read_tools():
    # 讀工具不經 write gate；寫工具仍受 write gate（回歸保護：讀工具未意外開放寫入）。
    server, data = _make_recording_server()
    auth = _auth(allow_write=False)
    resp = await _call(server, auth, "production_upsert_asset",
                       {"project_id": 101, "version": 1, "asset": {}})
    assert resp["error"]["code"] == -32003
    assert resp["error"]["data"]["code"] == "MCP_WRITE_FORBIDDEN"
    assert data.calls == []
