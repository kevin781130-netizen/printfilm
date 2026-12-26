"""G3-S4b：REST dispatch/retry 的 expected_first_frame_sha256——欄位驗證與傳遞。
以真實 production_routes router＋真實 dispatch／lifecycle，DB/enqueue 為假物件（沿用 S3 Env），不碰 GPU。"""
from __future__ import annotations

import httpx
import pytest
from fastapi import FastAPI

from app.database import get_db
from app.printfilm_studio import production_dispatch as pd
from app.printfilm_studio import production_lifecycle as lc
from app.printfilm_studio import production_routes as routes
from app.printfilm_studio.production_routes import DispatchVideoRequest, RetryVideoRequest
from app.deps import get_current_user
from tests.test_first_frame_dispatch import FF1, FF2, PREVIS, SID, Env, sha

BASE = "/api/printfilm-studio/projects/7/production/shots"


class _Db:
    def __init__(self, inner):
        self.inner = inner
        self.commits = self.rollbacks = 0

    def __getattr__(self, name):
        return getattr(self.inner, name)

    async def commit(self): self.commits += 1
    async def rollback(self): self.rollbacks += 1


def _client(env, monkeypatch):
    monkeypatch.setattr(routes, "ensure_enabled", lambda: None, raising=False)
    db = _Db(env.db)
    app = FastAPI()
    app.include_router(routes.router, prefix="/api")

    async def _get_db():
        yield db
    app.dependency_overrides[get_db] = _get_db
    app.dependency_overrides[get_current_user] = lambda: type("U", (), {"id": 7})()
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test")

    async def _locate(db_, operator, project_id, shot_id, lock=False):
        shot = env.document["production"]["shots"][SID]
        shot["video_task"] = {"task_id": "task-1", "status": "failed"}
        return None, None, None, SID, shot, None

    async def _pre(db_, document, *, project_id, shot_id, retry_of):
        return document, 2
    monkeypatch.setattr(lc, "_locate", _locate)
    monkeypatch.setattr(lc, "apply_retry_preconditions", _pre)
    return client, db


def body(env, **over):
    b = {"model_id": "m", "expected_previs_sha256": sha(PREVIS), "expected_storyboard_revision": 2,
         "expected_first_frame_sha256": sha(FF1)}
    b.update(over)
    return {k: v for k, v in b.items() if v is not ...}


def test_request_models_have_optional_64_char_first_frame_sha_and_retry_inherits():
    for model in (DispatchVideoRequest, RetryVideoRequest):
        f = model.model_fields["expected_first_frame_sha256"]
        assert f.default is None
        base = dict(model_id="m", expected_previs_sha256="a" * 64, expected_storyboard_revision=1)
        assert model(**base).expected_first_frame_sha256 is None                       # 可省略（舊 client）
        assert model(**base, expected_first_frame_sha256="b" * 64).expected_first_frame_sha256 == "b" * 64
        for bad in ("b" * 63, "b" * 65, ""):
            with pytest.raises(Exception):
                model(**base, expected_first_frame_sha256=bad)


@pytest.mark.asyncio
async def test_rest_dispatch_with_sha_succeeds_and_uses_first_frame(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    client, db = _client(env, monkeypatch)
    r = await client.post(f"{BASE}/{SID}/video", json=body(env))
    assert r.status_code == 202, r.text
    assert r.json()["first_frame_sha256"] == sha(FF1) and r.json()["first_frame_used"] is True
    assert env.calls["enqueue"][0]["files"] == [env.files["ff.png"]] and db.commits == 1


@pytest.mark.asyncio
async def test_rest_dispatch_missing_sha_on_first_frame_shot_is_incomplete_binding_422(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    client, db = _client(env, monkeypatch)
    r = await client.post(f"{BASE}/{SID}/video", json=body(env, expected_first_frame_sha256=...))
    assert r.status_code == 422 and r.json()["detail"]["code"] == "INCOMPLETE_BINDING"
    assert env.calls["enqueue"] == [] and db.rollbacks == 1 and db.commits == 0


@pytest.mark.asyncio
async def test_rest_dispatch_wrong_or_malformed_sha(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    client, _ = _client(env, monkeypatch)
    r = await client.post(f"{BASE}/{SID}/video", json=body(env, expected_first_frame_sha256=sha(FF2)))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "STALE_FIRST_FRAME"
    r = await client.post(f"{BASE}/{SID}/video", json=body(env, expected_first_frame_sha256="short"))
    assert r.status_code == 422                                                      # pydantic：長度不符
    assert env.calls["enqueue"] == []


@pytest.mark.asyncio
async def test_rest_retry_with_sha_succeeds_and_missing_sha_fails_closed(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    client, _ = _client(env, monkeypatch)
    ok = await client.post(f"{BASE}/{SID}/retry", json=body(env, retry_of="task-1"))
    assert ok.status_code == 202, ok.text
    assert ok.json()["first_frame_sha256"] == sha(FF1) and ok.json()["retry_of"] == "task-1"
    assert env.calls["enqueue"][-1]["files"] == [env.files["ff.png"]]
    n = len(env.calls["enqueue"])
    bad = await client.post(f"{BASE}/{SID}/retry", json=body(env, retry_of="task-1", expected_first_frame_sha256=...))
    assert bad.status_code == 422 and bad.json()["detail"]["code"] == "INCOMPLETE_BINDING"
    assert len(env.calls["enqueue"]) == n


@pytest.mark.asyncio
async def test_rest_without_first_frame_is_rejected_sx2(tmp_path, monkeypatch):
    # S-x2 W3（契约迁移）：無首幀鏡頭的 REST dispatch／retry 一律 FIRST_FRAME_REQUIRED 409。
    env = Env(tmp_path, monkeypatch, first_frame=False)
    client, _ = _client(env, monkeypatch)
    r = await client.post(f"{BASE}/{SID}/video", json=body(env, expected_first_frame_sha256=...))   # 舊 client：不帶新欄位
    assert r.status_code == 409 and r.json()["detail"]["code"] == "FIRST_FRAME_REQUIRED"
    assert env.calls["enqueue"] == []
    r2 = await client.post(f"{BASE}/{SID}/retry", json=body(env, retry_of="task-1", expected_first_frame_sha256=...))
    assert r2.status_code == 409 and r2.json()["detail"]["code"] == "FIRST_FRAME_REQUIRED"
    assert len(env.calls["enqueue"]) == 0
