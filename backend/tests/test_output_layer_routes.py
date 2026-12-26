"""FP S-b 輸出層 REST 測試（CPU；不跑 ffmpeg/GPU——工作執行器與檔案解析器皆注入樁）。

涵蓋：非擁有者 404 同形、計畫缺失 404、burned 計畫 409、畫布/產物缺口 fail-closed
（PRODUCTION_CANVAS_NOT_FOUND／SHOT_VIDEOS_UNAVAILABLE／VIDEO_PARAMS_UNAVAILABLE／
INCONSISTENT_VIDEO_PARAMS／SHOT_VIDEO_FILE_MISSING）、作用中/已完成 409、
正向 running→completed、failed 狀態只回穩定碼＋安全訊息（無本機路徑）。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api.output_layer import JOB_NAME, OutputLayerError
from app.database import Base, get_db
from app.deps import get_current_user
from app.models import Project, Template, User
from app.models_printfilm_studio import PrintfilmStudioCanvasDocument
from app.models_teams import Team

BATCH_ID = "a" * 32
SHOTS = [{"shot_id": "shot-1", "duration_sec": 5.0, "blocking": "skip"},
         {"shot_id": "shot-2", "duration_sec": 5.0, "blocking": "skip"}]


class Env:
    pass


def _video(media_path: str = "media/shot.mp4", *, stale: bool = False, probe: dict | None = None) -> dict:
    return {"media_path": media_path, "stale": stale,
            "probe": probe if probe is not None else {"width": 1280, "height": 720, "frame_rate": 24}}


async def _setup(tmp_path: Path, monkeypatch, *, canvas: bool = True, shots: dict | None = None):
    monkeypatch.setenv("FILMPRINT_BATCH_ROOT", str(tmp_path / "batches"))
    engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'sb.db').as_posix()}",
                                 connect_args={"timeout": 30})
    async with engine.begin() as conn:
        await conn.run_sync(lambda sync: Base.metadata.create_all(
            sync, tables=[User.__table__, Team.__table__, Template.__table__,
                          Project.__table__, PrintfilmStudioCanvasDocument.__table__]))
    Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    env = Env()
    env.engine, env.Session = engine, Session
    env.media_dir = tmp_path / "media"
    env.media_dir.mkdir()
    async with Session() as db:
        owner = User(email="sb-owner@example.com", hashed_password="unused", role="user")
        other = User(email="sb-other@example.com", hashed_password="unused", role="user")
        db.add_all([owner, other])
        await db.flush()
        proj = Project(user_id=owner.id, template_id="default", source_text="sb", title="S-b Project")
        db.add(proj)
        await db.flush()
        env.owner_id, env.other_id, env.proj_id = owner.id, other.id, proj.id
        if canvas:
            doc_shots = shots if shots is not None else {
                "shot-1": {"video": _video("media/shot-1.mp4")},
                "shot-2": {"video": _video("media/shot-2.mp4")},
            }
            db.add(PrintfilmStudioCanvasDocument(
                project_id=proj.id, document_version=1, created_by=owner.id, updated_by=owner.id,
                document={"production": {"project_id": proj.id, "shots": doc_shots}}))
        await db.commit()

    app = FastAPI()
    from app.api import output_layer as output_layer_routes

    async def _db():
        async with Session() as session:
            yield session

    app.include_router(output_layer_routes.router, prefix="/api")
    app.dependency_overrides[get_db] = _db

    def _fake_resolver(project_id: int, shot_id: str, media_path: str) -> Path:
        if media_path == "missing.mp4":
            raise OutputLayerError("SHOT_VIDEO_FILE_MISSING", f"shot {shot_id} video file is missing")
        target = env.media_dir / f"{shot_id}.mp4"
        target.write_bytes(b"fake-video")
        return target

    def _fake_runner(batch_dir: Path, plan: dict, shot_paths: list, state_file: Path, video_info: dict) -> None:
        if plan.get("__fail"):
            output_layer_routes._write_state(state_file, {
                "status": "failed", "batch_job_id": plan["batch_job_id"],
                "started_at": 1.0, "finished_at": 2.0,
                "code": "CONCAT_MISSING",
                "message": output_layer_routes._SAFE_MESSAGES["CONCAT_MISSING"],
            })
            return
        output_layer_routes._write_state(state_file, {
            "status": "completed", "batch_job_id": plan["batch_job_id"],
            "started_at": 1.0, "finished_at": 2.0,
            "shot_count": len(plan["shots"]), "master_file": "master.mp4",
            "handoff": {"file": "cutpilot_handoff.json", "shot_count": len(plan["shots"])},
        })

    app.dependency_overrides[output_layer_routes.get_video_file_resolver] = lambda: _fake_resolver
    app.dependency_overrides[output_layer_routes.get_job_runner] = lambda: _fake_runner
    env.app = app
    env.plan_root = Path(os.environ["FILMPRINT_BATCH_ROOT"])
    return env


def _client(env: Env, user: str = "owner") -> httpx.AsyncClient:
    async def _user_override():
        async with env.Session() as session:
            return await session.get(User, env.owner_id if user == "owner" else env.other_id)

    env.app.dependency_overrides[get_current_user] = _user_override
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=env.app), base_url="http://test")


def _write_plan(env: Env, *, burn: bool = False, fail: bool = False, batch_id: str = BATCH_ID) -> None:
    plan = {
        "batch_job_id": batch_id, "project_id": env.proj_id, "status": "queued_awaiting_gpu_approval",
        "gpu_started": False, "burn_subtitles": burn, "model_selection": {"video": "m1"},
        "payload_sha256": "b" * 64, "shots": SHOTS,
    }
    if fail:
        plan["__fail"] = True
    batch_dir = env.plan_root / str(env.proj_id) / batch_id
    batch_dir.mkdir(parents=True, exist_ok=True)
    (batch_dir / "plan.json").write_text(json.dumps(plan), encoding="utf-8")


def _url(project_id: int) -> str:
    return f"/api/projects/{project_id}/output-layer"


def _state(env: Env, batch_id: str = BATCH_ID) -> dict | None:
    f = env.plan_root / str(env.proj_id) / batch_id / JOB_NAME
    return json.loads(f.read_text(encoding="utf-8")) if f.is_file() else None


# ============================ owner gate 與計畫存在性 ============================

async def test_non_owner_gets_same_shape_404_and_no_state(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch)
    try:
        _write_plan(env)
        async with _client(env, user="other") as client:
            resp = await client.post(_url(env.proj_id), json={"batch_job_id": BATCH_ID})
            assert resp.status_code == 404
            assert resp.json()["detail"]["code"] == "PROJECT_NOT_FOUND"
        assert _state(env) is None
    finally:
        await env.engine.dispose()


async def test_unknown_batch_plan_404(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch)
    try:
        async with _client(env) as client:
            resp = await client.post(_url(env.proj_id), json={"batch_job_id": BATCH_ID})
            assert resp.status_code == 404
            assert resp.json()["detail"]["code"] == "PLAN_NOT_FOUND"
            status = await client.get(_url(env.proj_id), params={"batch_job_id": BATCH_ID})
            assert status.status_code == 404
    finally:
        await env.engine.dispose()


# ============================ 適用性與產物 fail-closed ============================

async def test_burned_plan_rejected(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch)
    try:
        _write_plan(env, burn=True)
        async with _client(env) as client:
            resp = await client.post(_url(env.proj_id), json={"batch_job_id": BATCH_ID})
            assert resp.status_code == 409
            assert resp.json()["detail"]["code"] == "OUTPUT_NOT_APPLICABLE_BURNED"
        assert _state(env) is None
    finally:
        await env.engine.dispose()


async def test_missing_canvas_rejected(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch, canvas=False)
    try:
        _write_plan(env)
        async with _client(env) as client:
            resp = await client.post(_url(env.proj_id), json={"batch_job_id": BATCH_ID})
            assert resp.status_code == 409
            assert resp.json()["detail"]["code"] == "PRODUCTION_CANVAS_NOT_FOUND"
    finally:
        await env.engine.dispose()


@pytest.mark.parametrize("shots,code", [
    ({"shot-1": {}}, "SHOT_VIDEOS_UNAVAILABLE"),  # 無 video 記錄
    ({"shot-1": {"video": _video(stale=True)}}, "SHOT_VIDEOS_UNAVAILABLE"),  # stale
    ({"shot-1": {"video": _video(probe={})}}, "VIDEO_PARAMS_UNAVAILABLE"),  # 無 QC 參數
])
async def test_shot_video_gaps_fail_closed(tmp_path, monkeypatch, shots, code):
    env = await _setup(tmp_path, monkeypatch, shots=shots)
    try:
        _write_plan(env)
        async with _client(env) as client:
            resp = await client.post(_url(env.proj_id), json={"batch_job_id": BATCH_ID})
            assert resp.status_code == 409
            assert resp.json()["detail"]["code"] == code
        assert _state(env) is None
    finally:
        await env.engine.dispose()


async def test_inconsistent_probe_params_rejected(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch, shots={
        "shot-1": {"video": _video("media/a.mp4")},
        "shot-2": {"video": _video("media/b.mp4", probe={"width": 1920, "height": 1080, "frame_rate": 24})},
    })
    try:
        _write_plan(env)
        async with _client(env) as client:
            resp = await client.post(_url(env.proj_id), json={"batch_job_id": BATCH_ID})
            assert resp.status_code == 409
            assert resp.json()["detail"]["code"] == "INCONSISTENT_VIDEO_PARAMS"
    finally:
        await env.engine.dispose()


async def test_missing_media_file_rejected(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch, shots={
        "shot-1": {"video": _video("missing.mp4")},
        "shot-2": {"video": _video("media/shot-2.mp4")},
    })
    try:
        _write_plan(env)
        async with _client(env) as client:
            resp = await client.post(_url(env.proj_id), json={"batch_job_id": BATCH_ID})
            assert resp.status_code == 409
            assert resp.json()["detail"]["code"] == "SHOT_VIDEO_FILE_MISSING"
    finally:
        await env.engine.dispose()


# ============================ 正向閉環與狀態語意 ============================

async def test_trigger_running_then_completed_without_path_leak(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch)
    try:
        _write_plan(env)
        async with _client(env) as client:
            resp = await client.post(_url(env.proj_id), json={"batch_job_id": BATCH_ID})
            assert resp.status_code == 200, resp.text
            body = resp.json()
            assert body["status"] == "running"
            assert body["shot_count"] == 2
            # BackgroundTask 已执行（fake runner 写入 completed）。
            status = await client.get(_url(env.proj_id), params={"batch_job_id": BATCH_ID})
            assert status.status_code == 200
            state = status.json()
            assert state["status"] == "completed"
            assert state["handoff"] == {"file": "cutpilot_handoff.json", "shot_count": 2}
            assert state["master_file"] == "master.mp4"
            # 回應與狀態檔不得含本機路徑。
            raw = json.dumps(state)
            assert str(tmp_path) not in raw
            assert "batches" not in raw
    finally:
        await env.engine.dispose()


async def test_failed_state_has_safe_message_without_paths(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch)
    try:
        _write_plan(env, fail=True)
        async with _client(env) as client:
            resp = await client.post(_url(env.proj_id), json={"batch_job_id": BATCH_ID})
            assert resp.status_code == 200
            state = (await client.get(_url(env.proj_id), params={"batch_job_id": BATCH_ID})).json()
            assert state["status"] == "failed"
            assert state["code"] == "CONCAT_MISSING"
            assert state["message"] == "some shot video files are missing"
            assert str(tmp_path) not in json.dumps(state)
    finally:
        await env.engine.dispose()


async def test_active_and_completed_jobs_reject_retrigger(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch)
    try:
        _write_plan(env)
        batch_dir = env.plan_root / str(env.proj_id) / BATCH_ID
        batch_dir.mkdir(parents=True, exist_ok=True)
        (batch_dir / JOB_NAME).write_text(json.dumps(
            {"status": "running", "batch_job_id": BATCH_ID, "started_at": 1.0, "shot_count": 2}),
            encoding="utf-8")
        async with _client(env) as client:
            resp = await client.post(_url(env.proj_id), json={"batch_job_id": BATCH_ID})
            assert resp.status_code == 409
            assert resp.json()["detail"]["code"] == "OUTPUT_JOB_ACTIVE"
        (batch_dir / JOB_NAME).write_text(json.dumps(
            {"status": "completed", "batch_job_id": BATCH_ID, "started_at": 1.0, "finished_at": 2.0,
             "shot_count": 2, "master_file": "master.mp4",
             "handoff": {"file": "cutpilot_handoff.json", "shot_count": 2}}), encoding="utf-8")
        async with _client(env) as client:
            resp = await client.post(_url(env.proj_id), json={"batch_job_id": BATCH_ID})
            assert resp.status_code == 409
            assert resp.json()["detail"]["code"] == "OUTPUT_JOB_COMPLETED"
    finally:
        await env.engine.dispose()