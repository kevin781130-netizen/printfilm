"""S-x4 批量派發聚合 REST 測試（CPU；單鏡派發器注入樁，不跑 GPU/ffmpeg）。

涵蓋：非擁有者 404 同形、fail-closed 請求驗證（空清單 BATCH_EMPTY／重複 shot
BATCH_DUPLICATE_SHOTS／空 id BATCH_SHOT_ID_INVALID）、畫布缺口 409、
逐鏡聚合（全成功 all_succeeded／部分失敗 partial／全失敗 all_failed；單鏡失敗不拖垮整批、
错误不静默吞）、綁定服务端推導缺口（BATCH_PREVIS_REQUIRED／BATCH_FIRST_FRAME_REQUIRED／
BATCH_SHOT_NOT_FOUND）、例外安全訊息（不洩內部路徑）。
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
from app.printfilm_studio.production_dispatch import ProductionDispatchError

SHOTS = ("shot-1", "shot-2", "shot-3")


class Env:
    pass


def _shot(*, previs: bool = True, first_frame: bool = True, revision: int = 2) -> dict:
    shot: dict = {"revision": revision}
    if previs:
        shot["previs"] = {"sha256": "a" * 64, "storyboard_revision": revision, "stale": False,
                          "artifact_path": "media/previs.png"}
    if first_frame:
        shot["first_frame"] = {"sha256": "b" * 64, "stale": False, "approval_state": "approved",
                               "approved_sha256": "b" * 64}
    return shot


async def _setup(tmp_path: Path, monkeypatch, *, canvas: bool = True, shots: dict | None = None):
    monkeypatch.setenv("FILMPRINT_DATA_DIR", str(tmp_path / "fx_data"))
    engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'sx4.db').as_posix()}",
                                 connect_args={"timeout": 30})
    async with engine.begin() as conn:
        await conn.run_sync(lambda sync: Base.metadata.create_all(
            sync, tables=[User.__table__, Team.__table__, Template.__table__,
                          Project.__table__, PrintfilmStudioCanvasDocument.__table__]))
    Session = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    env = Env()
    env.engine, env.Session = engine, Session
    async with Session() as db:
        owner = User(email="sx4-owner@example.com", hashed_password="unused", role="user")
        other = User(email="sx4-other@example.com", hashed_password="unused", role="user")
        db.add_all([owner, other])
        await db.flush()
        proj = Project(user_id=owner.id, template_id="default", source_text="sx4", title="S-x4 Project")
        db.add(proj)
        await db.flush()
        env.owner_id, env.other_id, env.proj_id = owner.id, other.id, proj.id
        if canvas:
            doc_shots = shots if shots is not None else {sid: _shot() for sid in SHOTS}
            db.add(PrintfilmStudioCanvasDocument(
                project_id=proj.id, document_version=1, created_by=owner.id, updated_by=owner.id,
                document={"production": {"project_id": proj.id, "shots": doc_shots}}))
        await db.commit()

    app = FastAPI()
    from app.api import batch_dispatch as batch_routes

    async def _db():
        async with Session() as session:
            yield session

    app.include_router(batch_routes.router, prefix="/api")
    app.dependency_overrides[get_db] = _db
    env.app = app
    env.routes = batch_routes
    return env


def _client(env: Env, user: str = "owner") -> httpx.AsyncClient:
    async def _user_override():
        async with env.Session() as session:
            return await session.get(User, env.owner_id if user == "owner" else env.other_id)

    env.app.dependency_overrides[get_current_user] = _user_override
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=env.app), base_url="http://test")


def _url(project_id: int) -> str:
    return f"/api/projects/{project_id}/batch-dispatch"


def _body(shot_ids=None, *, model_id: str = "m") -> dict:
    return {"model_id": model_id, "shot_ids": list(SHOTS) if shot_ids is None else shot_ids}


# ============================ owner gate 與 fail-closed 請求驗證 ============================

async def test_non_owner_gets_same_shape_404(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch)
    try:
        async with _client(env, user="other") as client:
            resp = await client.post(_url(env.proj_id), json=_body())
            assert resp.status_code == 404
            assert resp.json()["detail"]["code"] == "PROJECT_NOT_FOUND"
    finally:
        await env.engine.dispose()


@pytest.mark.parametrize("body,code", [
    (_body(shot_ids=[]), "BATCH_EMPTY"),
    (_body(shot_ids=["shot-1", "shot-1"]), "BATCH_DUPLICATE_SHOTS"),
    (_body(shot_ids=["shot-1", ""]), "BATCH_SHOT_ID_INVALID"),
    (_body(shot_ids=["shot-1", "  "]), "BATCH_SHOT_ID_INVALID"),
])
async def test_request_validation_fails_closed(tmp_path, monkeypatch, body, code):
    env = await _setup(tmp_path, monkeypatch)
    try:
        async with _client(env) as client:
            resp = await client.post(_url(env.proj_id), json=body)
            assert resp.status_code == 422, resp.text
            assert resp.json()["detail"]["code"] == code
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


# ============================ 聚合回報：全成功／部分失敗／全失敗 ============================

async def test_all_succeeded_aggregates(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch)
    try:
        seen: list = []

        async def _fake_dispatch(db, operator, project_id, shot_id, model_id, bindings):
            seen.append((shot_id, dict(bindings)))
            return {"task_id": f"task-{shot_id}"}

        env.app.dependency_overrides[env.routes.get_batch_dispatcher] = lambda: _fake_dispatch
        async with _client(env) as client:
            resp = await client.post(_url(env.proj_id), json=_body())
            assert resp.status_code == 200, resp.text
            body = resp.json()
            assert body["overall"] == "all_succeeded"
            assert body["counts"] == {"total": 3, "succeeded": 3, "failed": 0}
            assert [r["shot_id"] for r in body["results"]] == list(SHOTS)
            assert all(r["ok"] for r in body["results"])
        # 綁定為服务端推導（previs sha/revision＋首幀 sha；S-x2 纪律，不收前端自報）。
        assert all(b["expected_previs_sha256"] == "a" * 64 for _, b in seen)
        assert all(b["expected_first_frame_sha256"] == "b" * 64 for _, b in seen)
        assert all(b["expected_storyboard_revision"] == 2 for _, b in seen)
    finally:
        await env.engine.dispose()


async def test_partial_failure_does_not_abort_batch(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch)
    try:
        async def _fake_dispatch(db, operator, project_id, shot_id, model_id, bindings):
            if shot_id == "shot-2":
                raise ProductionDispatchError("FIRST_FRAME_REQUIRED", "shot has no bound first frame", 409)
            return {"task_id": f"task-{shot_id}"}

        env.app.dependency_overrides[env.routes.get_batch_dispatcher] = lambda: _fake_dispatch
        async with _client(env) as client:
            resp = await client.post(_url(env.proj_id), json=_body())
            assert resp.status_code == 200
            body = resp.json()
            assert body["overall"] == "partial"
            assert body["counts"] == {"total": 3, "succeeded": 2, "failed": 1}
            by_id = {r["shot_id"]: r for r in body["results"]}
            assert by_id["shot-2"]["ok"] is False
            assert by_id["shot-2"]["code"] == "FIRST_FRAME_REQUIRED"  # 稳定碼透傳，不静默吞
            assert by_id["shot-1"]["ok"] is True and by_id["shot-3"]["ok"] is True  # 失敗不拖垮整批
    finally:
        await env.engine.dispose()


async def test_all_failed_aggregates(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch)
    try:
        async def _fake_dispatch(db, operator, project_id, shot_id, model_id, bindings):
            raise ProductionDispatchError("CHARACTER_LOCK_MISSING", "no locked evidence", 422)

        env.app.dependency_overrides[env.routes.get_batch_dispatcher] = lambda: _fake_dispatch
        async with _client(env) as client:
            resp = await client.post(_url(env.proj_id), json=_body())
            assert resp.status_code == 200
            body = resp.json()
            assert body["overall"] == "all_failed"
            assert body["counts"] == {"total": 3, "succeeded": 0, "failed": 3}
            assert all(r["ok"] is False and r["code"] == "CHARACTER_LOCK_MISSING" for r in body["results"])
    finally:
        await env.engine.dispose()


# ============================ 綁定推導缺口（逐鏡，不拖垮請求） ============================

@pytest.mark.parametrize("shots,expected_code", [
    ({"shot-1": _shot(previs=False)}, "BATCH_PREVIS_REQUIRED"),
    ({"shot-1": _shot(first_frame=False)}, "BATCH_FIRST_FRAME_REQUIRED"),
])
async def test_binding_gaps_are_per_shot_failures(tmp_path, monkeypatch, shots, expected_code):
    env = await _setup(tmp_path, monkeypatch, shots=shots)
    try:
        async def _fake_dispatch(db, operator, project_id, shot_id, model_id, bindings):
            return {"task_id": "t"}

        env.app.dependency_overrides[env.routes.get_batch_dispatcher] = lambda: _fake_dispatch
        async with _client(env) as client:
            resp = await client.post(_url(env.proj_id), json=_body(shot_ids=["shot-1"]))
            assert resp.status_code == 200
            body = resp.json()
            assert body["overall"] == "all_failed"
            assert body["results"][0]["code"] == expected_code
    finally:
        await env.engine.dispose()


async def test_unknown_shot_is_per_shot_failure(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch)
    try:
        async def _fake_dispatch(db, operator, project_id, shot_id, model_id, bindings):
            return {"task_id": "t"}

        env.app.dependency_overrides[env.routes.get_batch_dispatcher] = lambda: _fake_dispatch
        async with _client(env) as client:
            resp = await client.post(_url(env.proj_id), json=_body(shot_ids=["shot-1", "ghost"]))
            assert resp.status_code == 200
            body = resp.json()
            assert body["overall"] == "partial"
            by_id = {r["shot_id"]: r for r in body["results"]}
            assert by_id["ghost"]["code"] == "BATCH_SHOT_NOT_FOUND" and by_id["ghost"]["ok"] is False
            assert by_id["shot-1"]["ok"] is True
    finally:
        await env.engine.dispose()


# ============================ 例外安全訊息（不洩内部路徑） ============================

async def test_unexpected_exception_is_safe_generic(tmp_path, monkeypatch):
    env = await _setup(tmp_path, monkeypatch)
    try:
        async def _fake_dispatch(db, operator, project_id, shot_id, model_id, bindings):
            raise RuntimeError(f"secret path {tmp_path / 'leak.mp4'} exploded")

        env.app.dependency_overrides[env.routes.get_batch_dispatcher] = lambda: _fake_dispatch
        async with _client(env) as client:
            resp = await client.post(_url(env.proj_id), json=_body(shot_ids=["shot-1"]))
            assert resp.status_code == 200
            body = resp.json()
            assert body["results"][0]["code"] == "BATCH_DISPATCH_ERROR"
            assert body["results"][0]["message"] == "dispatch failed"
            assert "secret" not in resp.text and str(tmp_path) not in resp.text
    finally:
        await env.engine.dispose()