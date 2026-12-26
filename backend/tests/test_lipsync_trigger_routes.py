"""S-x3 Lipsync 觸發面 REST 測試（CPU；不跑 GPU——stage 工廠與檔案解析器皆注入樁）。

涵蓋：非擁有者 404 同形、畫布/Shot 缺口 fail-closed、shot 無成片 409（LIPSYNC_VIDEO_REQUIRED）、
產物檔缺 409、對白/音訊来源缺口（LIPSYNC_NO_DIALOGUE／LIPSYNC_MISSING_AUDIO_TRACK／
LIPSYNC_AUDIO_LONGER_THAN_SHOT／LIPSYNC_DIALOGUE_OUTSIDE_AUDIO）、無 lipsync 服務時
誠實 503 LIPSYNC_NOT_AVAILABLE（reason 穩定碼、回應無本機路徑）、注入 runner 正向 processed、
執行失敗 500 安全訊息。
"""
from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.database import Base, get_db
from app.deps import get_current_user
from app.models import Project, Template, User
from app.models_printfilm_studio import PrintfilmStudioCanvasDocument
from app.models_teams import Team
from app.services.lipsync_stage import LipsyncStageError

SHOT = "shot-1"


class Env:
    pass


def _shot_doc(*, video: dict | None = ..., duration: float = 5.0) -> dict:
    shot: dict = {}
    if video is not ...:
        shot["video"] = video
    if duration is not ...:
        shot["duration"] = duration
    return shot


def _video(media_path: str = "media/shot-1.mp4", *, stale: bool = False) -> dict:
    return {"media_path": media_path, "stale": stale,
            "probe": {"width": 1280, "height": 720, "frame_rate": 24}}


async def _setup(tmp_path: Path, monkeypatch, *, canvas: bool = True, shots: dict | None = None):
    monkeypatch.setenv("FILMPRINT_MODELS_INDEX", str(tmp_path / "no-such-index.json"))
    # 输出目录指向 tmp（不在 repo 留 data/ 未跟踪垃圾）。
    monkeypatch.setenv("FILMPRINT_DATA_DIR", str(tmp_path / "fx_data"))
    engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'sx3.db').as_posix()}",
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
        owner = User(email="sx3-owner@example.com", hashed_password="unused", role="user")
        other = User(email="sx3-other@example.com", hashed_password="unused", role="user")
        db.add_all([owner, other])
        await db.flush()
        proj = Project(user_id=owner.id, template_id="default", source_text="sx3", title="S-x3 Project")
        db.add(proj)
        await db.flush()
        env.owner_id, env.other_id, env.proj_id = owner.id, other.id, proj.id
        if canvas:
            doc_shots = shots if shots is not None else {SHOT: _shot_doc(video=_video())}
            db.add(PrintfilmStudioCanvasDocument(
                project_id=proj.id, document_version=1, created_by=owner.id, updated_by=owner.id,
                document={"production": {"project_id": proj.id, "shots": doc_shots}}))
        await db.commit()

    app = FastAPI()
    from app.api import lipsync_trigger as lipsync_routes

    async def _db():
        async with Session() as session:
            yield session

    app.include_router(lipsync_routes.router, prefix="/api")
    app.dependency_overrides[get_db] = _db

    def _fake_resolver(project_id: int, shot_id: str, media_path: str) -> Path:
        if media_path == "missing.mp4":
            raise lipsync_routes.LipsyncTriggerError("LIPSYNC_VIDEO_FILE_MISSING", f"shot {shot_id} video file is missing")
        target = env.media_dir / f"{shot_id}.mp4"
        target.write_bytes(b"fake-video")
        return target

    app.dependency_overrides[lipsync_routes.get_video_file_resolver] = lambda: _fake_resolver
    env.app = app
    env.routes = lipsync_routes
    return env


def _client(env: Env, user: str = "owner") -> httpx.AsyncClient:
    async def _user_override():
        async with env.Session() as session:
            return await session.get(User, env.owner_id if user == "owner" else env.other_id)

    env.app.dependency_overrides[get_current_user] = _user_override
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=env.app), base_url="http://test")


def _body(**over) -> dict:
    b = {"dialogues": [{"speaker_id": "hero", "text": "你好", "start_ms": 0.0, "end_ms": 2000.0}],
         "audio_track_id": "tts-1"}
    b.update(over)
    return {k: v for k, v in b.items() if v is not ...}


def _url(project_id: int, shot: str = SHOT) -> str:
    return f"/api/projects/{project_id}/shots/{shot}/lipsync"


# ============================ owner gate 與存在性 ============================

async def test_non_owner_gets_same_shape_404(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch)
    try:
        async with _client(env, user="other") as client:
            resp = await client.post(_url(env.proj_id), json=_body())
            assert resp.status_code == 404
            assert resp.json()["detail"]["code"] == "PROJECT_NOT_FOUND"
    finally:
        await env.engine.dispose()


async def test_missing_canvas_rejected(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch, canvas=False)
    try:
        async with _client(env) as client:
            resp = await client.post(_url(env.proj_id), json=_body())
            assert resp.status_code == 409
            assert resp.json()["detail"]["code"] == "PRODUCTION_CANVAS_NOT_FOUND"
    finally:
        await env.engine.dispose()


async def test_shot_not_in_canvas_rejected(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch, shots={"other-shot": _shot_doc(video=_video())})
    try:
        async with _client(env) as client:
            resp = await client.post(_url(env.proj_id), json=_body())
            assert resp.status_code == 404
            assert resp.json()["detail"]["code"] == "LIPSYNC_SHOT_NOT_FOUND"
    finally:
        await env.engine.dispose()


# ============================ shot 無成片／產物缺口（fail-closed） ============================

@pytest.mark.parametrize("shots,code", [
    ({SHOT: _shot_doc()}, "LIPSYNC_VIDEO_REQUIRED"),                     # 無 video 記錄
    ({SHOT: _shot_doc(video=_video(stale=True))}, "LIPSYNC_VIDEO_REQUIRED"),  # stale 成片
    ({SHOT: _shot_doc(video=_video("missing.mp4"))}, "LIPSYNC_VIDEO_FILE_MISSING"),
    ({SHOT: _shot_doc(video=_video(), duration=0)}, "LIPSYNC_INVALID_SHOT_DURATION"),
])
async def test_shot_video_gaps_fail_closed(tmp_path, monkeypatch, shots, code):
    env = await _setup(tmp_path, monkeypatch, shots=shots)
    try:
        async with _client(env) as client:
            resp = await client.post(_url(env.proj_id), json=_body())
            assert resp.status_code == 409 and resp.json()["detail"]["code"] == code
    finally:
        await env.engine.dispose()


# ============================ 對白／音訊来源缺口（schedule 契約） ============================

@pytest.mark.parametrize("body,code", [
    (_body(dialogues=[]), "LIPSYNC_NO_DIALOGUE"),
    (_body(audio_track_id=""), "LIPSYNC_INVALID_AUDIO_TRACK"),   # 空字串：schedule _audio_track_id 拒
    (_body(audio_track_id=None), "LIPSYNC_MISSING_AUDIO_TRACK"),  # 缺来源：schedule 拒
    (_body(audio_end_ms=9000.0), "LIPSYNC_AUDIO_LONGER_THAN_SHOT"),
    (_body(dialogues=[{"speaker_id": "hero", "text": "你好", "start_ms": 0.0, "end_ms": 9000.0}]),
     "LIPSYNC_DIALOGUE_OUTSIDE_AUDIO"),
    (_body(dialogues=[{"speaker_id": "", "text": "你好", "start_ms": 0.0, "end_ms": 2000.0}]),
     "LIPSYNC_BLANK_TEXT"),  # 空 speaker：schedule _text 拒（稳定码）
])
async def test_schedule_contract_gaps_fail_closed(tmp_path, monkeypatch, body, code):
    env = await _setup(tmp_path, monkeypatch)
    try:
        async with _client(env) as client:
            resp = await client.post(_url(env.proj_id), json=body)
            assert resp.status_code == 422, resp.text
            assert resp.json()["detail"]["code"] == code
    finally:
        await env.engine.dispose()


# ============================ 無 lipsync 服務：誠實 NOT AVAILABLE ============================

async def test_default_factory_without_models_index_is_not_available(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch)  # FILMPRINT_MODELS_INDEX 指向不存在路徑
    try:
        async with _client(env) as client:
            resp = await client.post(_url(env.proj_id), json=_body())
            assert resp.status_code == 503, resp.text
            detail = resp.json()["detail"]
            assert detail["code"] == "LIPSYNC_NOT_AVAILABLE"
            assert detail["reason"] == "MODEL_INDEX_NOT_FOUND"
            assert str(tmp_path) not in resp.text  # 回應不含本機路徑
    finally:
        await env.engine.dispose()


async def test_runner_unconfigured_is_not_available(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch)
    try:
        class _NoRunnerStage:
            def run_schedule(self, schedule, *, video_path_map, output_dir):
                raise LipsyncStageError("LIPSYNC_RUNNER_UNCONFIGURED", "lipsync runner is not configured")

        env.app.dependency_overrides[env.routes.get_lipsync_stage_factory] = lambda: (lambda path: _NoRunnerStage())
        async with _client(env) as client:
            resp = await client.post(_url(env.proj_id), json=_body())
            assert resp.status_code == 503
            detail = resp.json()["detail"]
            assert detail["code"] == "LIPSYNC_NOT_AVAILABLE"
            assert detail["reason"] == "LIPSYNC_RUNNER_UNCONFIGURED"
    finally:
        await env.engine.dispose()


# ============================ 正向閉環（注入 runner）與執行失敗 ============================

async def test_injected_runner_processed_without_path_leak(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch)
    try:
        seen: dict = {}

        class _FakeStage:
            def run_schedule(self, schedule, *, video_path_map, output_dir):
                seen["schedule"] = schedule
                seen["video_path_map"] = dict(video_path_map)
                out = Path(output_dir) / f"{SHOT}_hero_000_lipsync.mp4"
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(b"lipsynced")
                return [out]

        env.app.dependency_overrides[env.routes.get_lipsync_stage_factory] = lambda: (lambda path: _FakeStage())
        async with _client(env) as client:
            resp = await client.post(_url(env.proj_id), json=_body())
            assert resp.status_code == 200, resp.text
            body = resp.json()
            assert body["status"] == "processed" and body["shot_id"] == SHOT
            assert body["output_count"] == 1
            assert body["outputs"] == [f"{SHOT}_hero_000_lipsync.mp4"]
            assert str(tmp_path) not in resp.text  # 回應不含本機路徑
        # schedule 映射正確：intervals 帶 shot/speaker/區間/音軌 id（stage 契約形状）。
        intervals = seen["schedule"]["intervals"]
        assert len(intervals) == 1
        assert intervals[0]["shot_id"] == SHOT and intervals[0]["speaker_id"] == "hero"
        assert intervals[0]["start_ms"] == 0.0 and intervals[0]["end_ms"] == 2000.0
        assert intervals[0]["audio_track_id"] == "tts-1"
        assert SHOT in seen["video_path_map"]
    finally:
        await env.engine.dispose()


async def test_execution_failure_is_500_with_safe_message(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch)
    try:
        class _BrokenStage:
            def run_schedule(self, schedule, *, video_path_map, output_dir):
                raise LipsyncStageError("LIPSYNC_EXECUTION_FAILED", f"failed at {tmp_path / 'secret.mp4'}")

        env.app.dependency_overrides[env.routes.get_lipsync_stage_factory] = lambda: (lambda path: _BrokenStage())
        async with _client(env) as client:
            resp = await client.post(_url(env.proj_id), json=_body())
            assert resp.status_code == 500
            detail = resp.json()["detail"]
            assert detail["code"] == "LIPSYNC_PROCESSING_FAILED"
            assert str(tmp_path) not in resp.text  # 原始例外訊息可能含路徑，绝不轉出
    finally:
        await env.engine.dispose()