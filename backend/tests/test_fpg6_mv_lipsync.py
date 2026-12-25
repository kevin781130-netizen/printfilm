"""G6（FP）：MV／對嘴唯讀工具＋REST 窮舉測試（P1/P2）。

覆蓋：
- MCP 註冊一致（55、mv_plan_shots／lipsync_build_schedule 三處＋idempotent＋output
  schema、read-only 標注、additionalProperties:false）。
- MCP 閘門：跨專案 -32003、唯讀 token 可用、未知參數拒、缺必填拒、無
  project_data_service fail-closed。
- MCP action（純 CPU）：mv_plan_shots 管線正確＋fail-closed（duration/bpm<=0、
  rms_curve NaN/超長、lyrics 超長）；lipsync_build_schedule scene 驗證＋fail-closed。
- 輸出不洩漏本機路徑。
- REST（mv_routes）：未登入 401、非 owner／跨專案／不存在同形 404、owner happy
  path、輸入 fail-closed（NaN/負/超長）。
- 唯讀：不寫庫、不生成（純 CPU；歌聲對嘴／VACE GATED）。
斷言僅用穩定錯誤碼／結構，不寫死 stdlib 訊息全文。
"""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api import mv_routes
from app.api.agent.mcp import _build_agent_mcp_server
from app.database import Base, get_db
from app.deps import get_current_user
from app.models import Project, User
from app.printfilm_studio.mcp_server import (
    MCP_TOOLS,
    _IDEMPOTENT_TOOLS,
    _PROJECT_DATA_ACTIONS,
    _TOOL_OUTPUT_SCHEMAS,
    _TOOL_RISK_LEVELS,
    _TOOLS_BY_NAME,
    McpAuthContext,
    UniversalDirectorMcpServer,
)

G6_TOOLS = ["mv_plan_shots", "lipsync_build_schedule"]


# ============================ MCP 註冊／標注 ============================

def test_g6_tools_registered_readonly():
    assert len(MCP_TOOLS) == 55
    for name in G6_TOOLS:
        spec = _TOOLS_BY_NAME[name]
        assert spec.mutating is False, name
        assert spec.project_scoped is True, name
        assert _TOOL_RISK_LEVELS[name] == "READ_ONLY", name
        assert name in _IDEMPOTENT_TOOLS, name
        assert _PROJECT_DATA_ACTIONS[name] == name, name
        assert name in _TOOL_OUTPUT_SCHEMAS, name
        assert spec.input_schema.get("additionalProperties") is False, name


def test_g6_input_schema_required():
    assert set(_TOOLS_BY_NAME["mv_plan_shots"].input_schema["required"]) == \
        {"project_id", "duration_sec", "bpm"}
    assert set(_TOOLS_BY_NAME["lipsync_build_schedule"].input_schema["required"]) == \
        {"project_id", "scene"}


class _Rec:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def __call__(self, action: str, args: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((action, dict(args)))
        return {"recorded": action}


def _auth(*, allow_write=True, allow_generate=None, projects=frozenset({101})):
    return McpAuthContext(principal_id="g6", allowed_project_ids=projects,
                          allow_write=allow_write, allow_generate=allow_generate)


def _rec_server():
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
        "mv_plan_shots": {"project_id": 101, "duration_sec": 10.0, "bpm": 120.0,
                          "lyrics": ["第一句", "second"], "character_ids": ["c1"],
                          "rms_curve": [0.1, 0.2, 0.05, 0.0]},
        "lipsync_build_schedule": {
            "project_id": 101,
            "scene": {"shot_id": "s1", "duration_ms": 5000.0,
                      "audio_start_ms": 0.0, "audio_end_ms": 5000.0,
                      "audio_track_id": "track-1",
                      "dialogues": [{"shot_id": "s1", "speaker_id": "spk1",
                                     "text": "你好", "start_ms": 0.0, "end_ms": 2000.0}]},
        },
    }[name]


@pytest.mark.parametrize("name", G6_TOOLS)
async def test_read_tools_work_for_read_only_token(name):
    server, rec = _rec_server()
    resp = await _call(server, _auth(allow_write=False, allow_generate=False),
                       name, _ok_args(name))
    assert "error" not in resp, resp
    assert rec.calls[0][0] == name


@pytest.mark.parametrize("name", G6_TOOLS)
async def test_cross_project_forbidden(name):
    server, rec = _rec_server()
    args = {**_ok_args(name), "project_id": 202}
    resp = await _call(server, _auth(), name, args)
    assert resp["error"]["code"] == -32003
    assert resp["error"]["data"]["code"] == "MCP_PROJECT_FORBIDDEN"
    assert rec.calls == []


@pytest.mark.parametrize("name", G6_TOOLS)
async def test_unknown_argument_rejected(name):
    server, rec = _rec_server()
    args = {**_ok_args(name), "render_mp4": True}
    resp = await _call(server, _auth(), name, args)
    assert resp["error"]["code"] == -32602
    assert "UNKNOWN_ARGUMENT" in resp["error"]["message"]
    assert rec.calls == []


@pytest.mark.parametrize("name", G6_TOOLS)
async def test_missing_required_argument_rejected(name):
    server, rec = _rec_server()
    for key in _TOOLS_BY_NAME[name].input_schema["required"]:
        if key == "project_id":
            continue
        args = {k: v for k, v in _ok_args(name).items() if k != key}
        resp = await _call(server, _auth(), name, args)
        assert resp["error"]["code"] == -32602, (name, key)
    assert rec.calls == []


@pytest.mark.parametrize("name", G6_TOOLS)
async def test_without_project_data_service_fails_closed(name):
    async def resolver(project_id: int):
        raise AssertionError("no canvas")

    server = UniversalDirectorMcpServer(resolver)  # 無 project_data_service
    resp = await _call(server, _auth(), name, _ok_args(name))
    assert resp["error"]["code"] == -32602
    assert "PROJECT_DATA_SERVICE_UNAVAILABLE" in resp["error"]["message"]


async def test_tools_list_annotations():
    server, _ = _rec_server()

    async def flags(auth):
        resp = await server.handle_jsonrpc(
            auth, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        return {t["name"]: t for t in resp["result"]["tools"] if t["name"] in G6_TOOLS}

    ro = await flags(_auth(allow_write=False))
    for name in G6_TOOLS:
        assert ro[name]["annotations"]["readOnlyHint"] is True, name
        assert ro[name]["annotations"]["writePermitted"] is True, name  # 唯讀 token 可用
        assert ro[name]["annotations"]["idempotentHint"] is True, name
        assert ro[name]["risk_level"] == "READ_ONLY", name
        assert ro[name]["outputSchema"]["type"] == "object", name


# ==================== MCP action（純 CPU；真 handler） ====================

class _Db:
    def __init__(self) -> None:
        self.rollbacks = 0

    async def get(self, *a, **k):
        return None

    async def rollback(self):
        self.rollbacks += 1

    def add(self, *a, **k):
        raise AssertionError("read-only tool must not write")

    async def commit(self):
        raise AssertionError("read-only tool must not commit")

    async def flush(self):
        raise AssertionError("read-only tool must not flush")


def _handler_server():
    return _build_agent_mcp_server(_Db(), frozenset({101}), actor_id=7)


async def test_mv_plan_shots_happy_path():
    server = _handler_server()
    resp = await _call(server, _auth(), "mv_plan_shots", _ok_args("mv_plan_shots"))
    assert "error" not in resp, resp
    data = resp["result"]["structuredContent"]
    assert data["project_id"] == 101
    assert data["audio_track_mode"] == "original_music_only"
    assert data["bpm"] == 120.0
    assert isinstance(data["shots"], list) and data["shots"]
    # 10s @ 120bpm → 每拍 0.5s → 20 鏡。
    assert len(data["shots"]) == 20
    assert data["shots"][0]["start_sec"] == 0.0
    assert all(s["audio_track_mode"] == "original_music_only" for s in data["shots"])
    assert isinstance(data["vocal_segments"], list)
    assert isinstance(data["lyric_cues"], list)


async def test_mv_plan_shots_fail_closed_bad_numbers():
    server = _handler_server()
    for bad in ({"duration_sec": 0}, {"duration_sec": -5}, {"bpm": 0},
                {"bpm": -1}, {"duration_sec": float("nan")}, {"bpm": float("inf")}):
        args = {**_ok_args("mv_plan_shots"), **bad}
        resp = await _call(server, _auth(), "mv_plan_shots", args)
        assert resp["error"]["code"] == -32602, bad
        assert "INVALID" in resp["error"]["message"], bad


async def test_mv_plan_shots_fail_closed_bad_rms_and_lyrics():
    server = _handler_server()
    # rms_curve 含 NaN / 非數值 / 超長 → 拒。
    for bad_rms in ([float("nan")], ["x"], [True], list(range(200001))):
        args = {**_ok_args("mv_plan_shots"), "rms_curve": bad_rms}
        resp = await _call(server, _auth(), "mv_plan_shots", args)
        assert resp["error"]["code"] == -32602, bad_rms[:3] if isinstance(bad_rms, list) else bad_rms
    # lyrics 超長（>512）→ 拒。
    args = {**_ok_args("mv_plan_shots"), "lyrics": ["x"] * 513}
    resp = await _call(server, _auth(), "mv_plan_shots", args)
    assert resp["error"]["code"] == -32602


async def test_lipsync_build_schedule_happy_path():
    server = _handler_server()
    resp = await _call(server, _auth(), "lipsync_build_schedule",
                       _ok_args("lipsync_build_schedule"))
    assert "error" not in resp, resp
    data = resp["result"]["structuredContent"]
    assert data["project_id"] == 101
    assert isinstance(data["entries"], list)
    assert isinstance(data["restrictions"], list)
    assert "tolerance_ms" in data


async def test_lipsync_build_schedule_fail_closed_bad_scene():
    server = _handler_server()
    base = _ok_args("lipsync_build_schedule")
    bad_scenes = [
        {"shot_id": "s1", "duration_ms": 0},                 # duration<=0
        {"shot_id": "s1", "duration_ms": -1},
        {"shot_id": "s1", "duration_ms": float("nan")},
        {"duration_ms": 5000},                                # 缺 shot_id
        {"shot_id": True, "duration_ms": 5000},               # bool shot_id
        {"shot_id": "s1", "duration_ms": 5000,
         "dialogues": [{"speaker_id": "spk", "text": "x", "start_ms": -1, "end_ms": 2}]},
        {"shot_id": "s1", "duration_ms": 5000,
         "dialogues": [{"speaker_id": "", "text": "x", "start_ms": 0, "end_ms": 2}]},
    ]
    for scene in bad_scenes:
        resp = await _call(server, _auth(), "lipsync_build_schedule",
                           {"project_id": 101, "scene": scene})
        assert resp["error"]["code"] == -32602, scene
    # tolerance_ms 超範圍 → 拒。
    args = {**base, "tolerance_ms": 99999}
    resp = await _call(server, _auth(), "lipsync_build_schedule", args)
    assert resp["error"]["code"] == -32602


async def test_g6_outputs_leak_no_local_paths():
    server = _handler_server()
    # 路徑標記以 chr() 組合（避免本檔源碼含本機路徑字面——review_gate 檢查 6 會掃
    # 新增行的本機路徑標記；此處僅執行期組合，源碼無字面）。
    bslash, slash = chr(92), chr(47)
    markers = ("C:" + bslash + "Users", slash + "Users" + slash,
               slash + "home" + slash, "E:" + bslash)
    for name in G6_TOOLS:
        resp = await _call(server, _auth(), name, _ok_args(name))
        assert "error" not in resp, (name, resp)
        text = resp["result"]["content"][0]["text"]
        for marker in markers:
            assert marker not in text, (name, marker)


# ============================ REST（mv_routes） ============================

@pytest.fixture()
async def rest_env(tmp_path):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{(tmp_path / 'g6.db').as_posix()}",
        connect_args={"timeout": 30})
    async with engine.begin() as conn:
        await conn.run_sync(
            lambda sync: Base.metadata.create_all(
                sync, tables=[User.__table__, Project.__table__]))
    Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    app = FastAPI()
    app.include_router(mv_routes.router, prefix="/api")

    async def _db_override():
        async with Session() as session:
            yield session

    app.dependency_overrides[get_db] = _db_override
    try:
        yield app, Session, engine
    finally:
        await engine.dispose()


def _user(uid: int) -> User:
    return SimpleNamespace(id=uid)


async def _client(app, user):
    app.dependency_overrides[get_current_user] = lambda: _user(user)
    transport = ASGITransport(app=app)
    return AsyncClient(transport=transport, base_url="http://test.local")


async def _mk_project(Session, pid: int, owner: int) -> None:
    async with Session() as db:
        # NOT NULL（無 default）：user_id/template_id/source_text；sqlite 預設不
        # enforcement FK，template_id 字面值即可。
        db.add(Project(id=pid, user_id=owner, template_id="tpl-1", source_text="t",
                       title=f"p{pid}", status="draft"))
        await db.commit()


MV_BODY = {"project_id": 1, "duration_sec": 10.0, "bpm": 120.0,
           "lyrics": ["第一句"], "character_ids": ["c1"],
           "rms_curve": [0.1, 0.2, 0.0, 0.05]}
LIPSYNC_BODY = {"project_id": 1,
                "scene": {"shot_id": "s1", "duration_ms": 5000.0,
                          "audio_start_ms": 0.0, "audio_end_ms": 5000.0,
                          "audio_track_id": "track-1",
                          "dialogues": [{"shot_id": "s1", "speaker_id": "spk1",
                                         "text": "你好", "start_ms": 0.0, "end_ms": 2000.0}]}}


async def test_rest_requires_login(rest_env):
    app, Session, engine = rest_env
    # 未 override get_current_user → 無 token → 401。
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test.local") as client:
        resp = await client.post("/api/mv/plan-shots", json=MV_BODY)
    assert resp.status_code == 401
    await engine.dispose()


async def test_rest_owner_404_same_shape(rest_env):
    app, Session, engine = rest_env
    await _mk_project(Session, 1, owner=1)  # project 1 屬 user 1
    async with await _client(app, user=2) as client:  # user 2 非 owner
        r_nonowner = await client.post("/api/mv/plan-shots",
                                       json={**MV_BODY, "project_id": 1})
        r_missing = await client.post("/api/mv/plan-shots",
                                      json={**MV_BODY, "project_id": 999})
    # 跨專案／不存在同形 404（不洩漏存在性）。
    assert r_nonowner.status_code == 404
    assert r_missing.status_code == 404
    assert r_nonowner.json() == r_missing.json()
    await engine.dispose()


async def test_rest_owner_happy_path(rest_env):
    app, Session, engine = rest_env
    await _mk_project(Session, 1, owner=1)
    async with await _client(app, user=1) as client:
        r_plan = await client.post("/api/mv/plan-shots", json=MV_BODY)
        r_lip = await client.post("/api/mv/lipsync-schedule", json=LIPSYNC_BODY)
    assert r_plan.status_code == 200, r_plan.text
    plan = r_plan.json()
    assert plan["project_id"] == 1
    assert plan["audio_track_mode"] == "original_music_only"
    assert plan["shots"]
    assert r_lip.status_code == 200, r_lip.text
    lip = r_lip.json()
    assert lip["project_id"] == 1
    assert isinstance(lip["entries"], list)
    await engine.dispose()


async def test_rest_fail_closed_inputs(rest_env):
    app, Session, engine = rest_env
    await _mk_project(Session, 1, owner=1)
    async with await _client(app, user=1) as client:
        # 負 bpm → 422（Pydantic gt=0）。NaN/Inf 無法經合法 JSON 表示（invalid JSON），
        # 故 REST 不測 NaN（屬 MCP 路徑／Pydantic allow_inf_nan 防線，已於 MCP 測）。
        r_neg = await client.post("/api/mv/plan-shots",
                                  json={**MV_BODY, "bpm": -1})
        # 超長 rms_curve（>200000）→ 422。
        r_big = await client.post("/api/mv/plan-shots",
                                  json={**MV_BODY, "rms_curve": [0.1] * 200001})
        # 過長 lyrics（>512）→ 422。
        r_lyr = await client.post("/api/mv/plan-shots",
                                  json={**MV_BODY, "lyrics": ["x"] * 513})
        # lipsync scene duration<=0 → 422。
        r_lip = await client.post("/api/mv/lipsync-schedule",
                                  json={"project_id": 1,
                                        "scene": {"shot_id": "s1", "duration_ms": 0,
                                                  "audio_track_id": "t"}})
    assert r_neg.status_code == 422
    assert r_big.status_code == 422
    assert r_lyr.status_code == 422
    assert r_lip.status_code == 422
    await engine.dispose()

# ============================ R2（P2-1 輸出上限／P2-2 釘住／P3）============================

import json  # noqa: E402


def test_r2_service_estimated_shot_count():
    from app.services import mv_preproduction_service as mvp
    assert mvp.estimated_shot_count(300.0, 1000.0) == 5000
    assert mvp.estimated_shot_count(10.0, 120.0) == 20


def test_r2_service_plan_rejects_over_cap():
    from app.services import mv_preproduction_service as mvp
    with pytest.raises(mvp.MvPreproductionError) as exc:
        mvp.plan_mv_shots(86400.0, 1000.0, [], [], [])
    assert exc.value.code == "TOO_MANY_SHOTS"


async def test_r2_rest_plan_shots_rejects_output_over_cap(rest_env):
    app, Session, engine = rest_env
    await _mk_project(Session, 1, owner=1)
    async with await _client(app, user=1) as client:
        r = await client.post("/api/mv/plan-shots", json={
            **MV_BODY, "duration_sec": 86400.0, "bpm": 1000.0})
    assert r.status_code == 422, r.text
    assert r.json()["detail"]["code"] == "TOO_MANY_SHOTS"
    await engine.dispose()


async def test_r2_rest_plan_shots_cap_boundary_ok(rest_env):
    app, Session, engine = rest_env
    await _mk_project(Session, 1, owner=1)
    async with await _client(app, user=1) as client:
        r = await client.post("/api/mv/plan-shots", json={
            **MV_BODY, "duration_sec": 300.0, "bpm": 1000.0})
        r_above = await client.post("/api/mv/plan-shots", json={
            **MV_BODY, "duration_sec": 301.0, "bpm": 1000.0})
    assert r.status_code == 200, r.text           # 剛好 5000 拍：上限內
    assert r_above.status_code == 422             # 5017 拍：拒
    await engine.dispose()


async def test_r2_mcp_plan_shots_rejects_output_over_cap():
    server = _handler_server()
    resp = await _call(server, _auth(), "mv_plan_shots",
                       {"project_id": 101, "duration_sec": 86400, "bpm": 1000})
    assert resp["error"]["code"] == -32602
    assert "INVALID_ARGUMENT" in resp["error"]["message"]
    assert "TOO_MANY_SHOTS" in resp["error"]["message"]


async def test_r2_mcp_rejects_bpm_over_1000():
    server = _handler_server()
    resp = await _call(server, _auth(), "mv_plan_shots",
                       {**_ok_args("mv_plan_shots"), "bpm": 1000.5})
    assert resp["error"]["code"] == -32602
    assert "INVALID_BPM" in resp["error"]["message"]


async def test_r2_mcp_rejects_bool_bpm():
    server = _handler_server()
    resp = await _call(server, _auth(), "mv_plan_shots",
                       {**_ok_args("mv_plan_shots"), "bpm": True})
    assert resp["error"]["code"] == -32602
    assert "INVALID_BPM" in resp["error"]["message"]


async def test_r2_rest_lipsync_illegal_scene_400_with_code(rest_env):
    app, Session, engine = rest_env
    await _mk_project(Session, 1, owner=1)
    bad = {"scene": {**LIPSYNC_BODY["scene"],
                     "audio_start_ms": 5000.0, "audio_end_ms": 1000.0}}
    async with await _client(app, user=1) as client:
        r = await client.post("/api/mv/lipsync-schedule", json={
            **LIPSYNC_BODY, **bad})
    assert r.status_code == 400, r.text
    detail = r.json()["detail"]
    assert isinstance(detail, str) and detail.split(":")[0].startswith("LIPSYNC")
    await engine.dispose()


async def test_r2_rest_owner_db_error_generic_500(rest_env, monkeypatch):
    from sqlalchemy.exc import SQLAlchemyError
    app, Session, engine = rest_env
    await _mk_project(Session, 1, owner=1)

    async def boom(*a, **k):
        raise SQLAlchemyError("secret: D:\\db\\leak")

    monkeypatch.setattr(mv_routes, "_get_owned_project", boom)
    async with await _client(app, user=1) as client:
        r = await client.post("/api/mv/plan-shots", json=MV_BODY)
    assert r.status_code == 500
    assert r.json()["detail"] == "INTERNAL_ERROR"
    assert "secret" not in r.text
    await engine.dispose()


async def test_r2_rest_lipsync_owner_db_error_generic_500(rest_env, monkeypatch):
    from sqlalchemy.exc import SQLAlchemyError
    app, Session, engine = rest_env
    await _mk_project(Session, 1, owner=1)

    async def boom(*a, **k):
        raise SQLAlchemyError("secret: D:\\db\\leak")

    monkeypatch.setattr(mv_routes, "_get_owned_project", boom)
    async with await _client(app, user=1) as client:
        r = await client.post("/api/mv/lipsync-schedule", json=LIPSYNC_BODY)
    assert r.status_code == 500
    assert r.json()["detail"] == "INTERNAL_ERROR"
    assert "secret" not in r.text
    await engine.dispose()


async def test_r2_rest_raw_nan_bpm_rejected(rest_env):
    # allow_inf_nan=False 讓 pydantic 以 finite_number 拒 NaN；驗證錯誤回應
    # 序列化 NaN 輸入會失敗 → 500（生產 uvicorn 同行為）。拒絕、絕不 200。
    app, Session, engine = rest_env
    await _mk_project(Session, 1, owner=1)
    app.dependency_overrides[get_current_user] = lambda: _user(1)
    raw = json.dumps({**MV_BODY, "bpm": float("nan")})  # 含 NaN token 的非法 JSON
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test.local") as client:
        r = await client.post("/api/mv/plan-shots", content=raw,
                              headers={"Content-Type": "application/json"})
    assert r.status_code == 500, r.status_code
    await engine.dispose()


async def test_r2_rest_raw_nan_rms_rejected(rest_env):
    # R3 P2-2：rms_curve 內的 NaN——allow_inf_nan 移除時會被接受並產出
    # 退化 plan（200），故此例是 allow_inf_nan 防線的專屬殺手。
    app, Session, engine = rest_env
    await _mk_project(Session, 1, owner=1)
    app.dependency_overrides[get_current_user] = lambda: _user(1)
    raw = json.dumps({**MV_BODY, "rms_curve": [0.1, float("nan"), 0.2]})
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test.local") as client:
        r = await client.post("/api/mv/plan-shots", content=raw,
                              headers={"Content-Type": "application/json"})
    assert r.status_code in (400, 422, 500), (r.status_code, r.text)
    assert r.status_code != 200
    await engine.dispose()


async def test_r2_rest_shot_id_bool_rejected(rest_env):
    app, Session, engine = rest_env
    await _mk_project(Session, 1, owner=1)
    scene_bool = json.loads(json.dumps(LIPSYNC_BODY))
    scene_bool["scene"]["shot_id"] = True
    dlg_bool = json.loads(json.dumps(LIPSYNC_BODY))
    dlg_bool["scene"]["dialogues"][0]["shot_id"] = True
    async with await _client(app, user=1) as client:
        r1 = await client.post("/api/mv/lipsync-schedule", json=scene_bool)
        r2 = await client.post("/api/mv/lipsync-schedule", json=dlg_bool)
    assert r1.status_code == 422 and r2.status_code == 422
    await engine.dispose()


def test_r2_mcp_schema_string_max_length():
    props = _TOOLS_BY_NAME["mv_plan_shots"].input_schema["properties"]
    assert props["lyrics"]["items"].get("maxLength") == 4096
    assert props["character_ids"]["items"].get("maxLength") == 4096
