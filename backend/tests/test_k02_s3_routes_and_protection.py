"""K02-S3：劇本登錄／重綁路由、dispatch／retry 的 expected_script_*、PUT /canvas 來源欄位保護。

路由與保護測試用一次性 SQLite（真實 CAS）；dispatch／retry REST 測試沿用 G3 的假 DB／假 enqueue。不碰 GPU、不連業務庫。"""
from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
import app.models_teams  # noqa: F401

from app.database import get_db
from app.deps import get_current_user
from app.models_printfilm_studio import PrintfilmStudioCanvasDocument, PrintfilmStudioWorkflowRun
from app.printfilm_studio import production_routes as routes
from app.printfilm_studio import story_source_tracking as sst
from app.printfilm_studio.canvas.service import get_or_create, protect_story_source_fields, save
from app.printfilm_studio.production_routes import DispatchVideoRequest, RetryVideoRequest
from app.printfilm_studio.sharing import CanvasMember
from tests.test_first_frame_dispatch import FF1, PREVIS, SID, Env, sha
from tests.test_first_frame_rest_binding import _client as rest_client

SHA_A = "a" * 64
P, U = SimpleNamespace(id=1, team_id=None), SimpleNamespace(id=1)
BASE = "/api/printfilm-studio/projects/1/production"


def _shot(sid: str, approval: str = "draft") -> dict:
    return {"shot_id": sid, "revision": 2, "prompt": f"prompt-{sid}", "approval_status": approval,
            "stale": False, "stale_reason": "", "previs": {"sha256": SHA_A, "artifact_path": f"{sid}.png"}}


def _doc(*shots: dict, **extra) -> dict:
    return {"nodes": [], "edges": [],
            "production": {"schema_version": 1, "project_id": 1, "assets": {}, "shots": {s["shot_id"]: s for s in shots}},
            **extra}


@pytest_asyncio.fixture
async def sessions(tmp_path, monkeypatch):
    monkeypatch.setattr("app.printfilm_studio.sharing.ensure_enabled", lambda: None)
    monkeypatch.setattr(routes, "ensure_enabled", lambda: None)
    from app.models_drama import DramaProject
    engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'k02s3.db').as_posix()}")
    async with engine.begin() as c:
        await c.run_sync(DramaProject.__table__.create)
        await c.execute(DramaProject.__table__.insert().values(id=1, user_id=1, title="t"))
        await c.run_sync(PrintfilmStudioCanvasDocument.__table__.create)
        await c.run_sync(PrintfilmStudioWorkflowRun.__table__.create)
        await c.run_sync(CanvasMember.__table__.create)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


async def seed(sessions, document: dict) -> int:
    async with sessions() as db:
        row = await get_or_create(db, P, U)
        await db.commit()
        saved = await save(db, P, U, document, row.document_version, trusted_first_frame_write=True)
        return saved.document_version


async def stored(sessions) -> tuple[dict, int]:
    async with sessions() as db:
        row = await db.scalar(select(PrintfilmStudioCanvasDocument).execution_options(populate_existing=True))
        return row.document, int(row.document_version)


def app_client(sessions, user_id: int = 1):
    app = FastAPI()
    app.include_router(routes.router, prefix="/api")

    async def _get_db():
        async with sessions() as db:
            yield db
    app.dependency_overrides[get_db] = _get_db
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=user_id)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test")


def err(r) -> tuple[int, str]:
    d = r.json().get("detail")
    return r.status_code, (d.get("code") if isinstance(d, dict) else None)


# ------------------------------------------------------------------ 請求模型
def test_dispatch_and_retry_models_have_optional_script_binding_fields():
    base = dict(model_id="m", expected_previs_sha256="a" * 64, expected_storyboard_revision=1)
    for model in (DispatchVideoRequest, RetryVideoRequest):
        assert model.model_fields["expected_script_revision"].default is None
        assert model.model_fields["expected_script_sha256"].default is None
        ok = model(**base, expected_script_revision=3, expected_script_sha256="b" * 64)
        assert (ok.expected_script_revision, ok.expected_script_sha256) == (3, "b" * 64)
        assert model(**base).expected_script_revision is None  # 舊 client 可省略
        for bad in ({"expected_script_revision": 0}, {"expected_script_revision": -1},
                    {"expected_script_sha256": "b" * 63}, {"expected_script_sha256": "b" * 65}, {"expected_script_sha256": ""}):
            with pytest.raises(Exception):
                model(**base, **bad)


def test_new_routes_are_registered_with_expected_methods():
    found = {(m, r.path) for r in routes.router.routes for m in getattr(r, "methods", set())}
    assert ("POST", "/printfilm-studio/projects/{project_id}/production/scripts") in found
    assert ("POST", "/printfilm-studio/projects/{project_id}/production/shots/{shot_id}/rebind-source") in found


# ------------------------------------------------------------------ dispatch／retry REST（假 DB）
def _track(env, approval="approved"):
    doc, _ = sst.register_script_revision(env.document, "ep1", "EP1", "v1", "t", now=1.0)
    s = doc["production"]["scripts"]["ep1"]
    doc = sst.rebind_shot_source(doc, SID, "ep1", s["revision"], s["source_sha256"])
    doc["production"]["shots"][SID]["approval_status"] = approval
    env.document["production"] = doc["production"]
    return s["revision"], s["source_sha256"]


def _rest_body(**over):
    b = {"model_id": "m", "expected_previs_sha256": sha(PREVIS), "expected_storyboard_revision": 2,
         "expected_first_frame_sha256": sha(FF1)}
    b.update(over)
    return b


@pytest.mark.asyncio
async def test_rest_dispatch_with_script_binding_forwards_and_records_source(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    client, _ = rest_client(env, monkeypatch)
    rev, s = _track(env)
    r = await client.post(f"/api/printfilm-studio/projects/7/production/shots/{SID}/video",
                          json=_rest_body(expected_script_revision=rev, expected_script_sha256=s))
    assert r.status_code == 202, r.text
    assert env.calls["enqueue"][0]["params"]["production"]["storyboard_source"]["source_sha256"] == s


@pytest.mark.asyncio
async def test_rest_dispatch_tracked_shot_missing_or_stale_binding_is_rejected(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    client, db = rest_client(env, monkeypatch)
    rev, s = _track(env)
    url = f"/api/printfilm-studio/projects/7/production/shots/{SID}/video"
    r = await client.post(url, json=_rest_body())
    assert (r.status_code, r.json()["detail"]["code"]) == (422, "INCOMPLETE_BINDING")
    doc, _ = sst.register_script_revision(env.document, "ep1", "EP1", "v2", "t", now=2.0)
    doc, _ = sst.apply_script_revision(doc, "ep1", [SID])
    env.document["production"] = doc["production"]
    r = await client.post(url, json=_rest_body(expected_script_revision=rev, expected_script_sha256=s))
    assert (r.status_code, r.json()["detail"]["code"]) == (409, "STALE_STORYBOARD")
    assert env.calls["enqueue"] == [] and db.rollbacks >= 2 and db.commits == 0


@pytest.mark.asyncio
async def test_rest_retry_forwards_script_binding_and_rejects_old_sha(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch)
    client, _ = rest_client(env, monkeypatch)
    rev1, s1 = _track(env)
    url = f"/api/printfilm-studio/projects/7/production/shots/{SID}/retry"
    ok = await client.post(url, json=_rest_body(expected_script_revision=rev1, expected_script_sha256=s1))
    assert ok.status_code == 202, ok.text
    doc, _ = sst.register_script_revision(env.document, "ep1", "EP1", "v2", "t", now=2.0)
    s = doc["production"]["scripts"]["ep1"]
    doc = sst.rebind_shot_source(doc, SID, "ep1", s["revision"], s["source_sha256"])
    env.document["production"] = doc["production"]
    env.calls["enqueue"].clear()
    old = await client.post(url, json=_rest_body(expected_script_revision=rev1, expected_script_sha256=s1))
    assert (old.status_code, old.json()["detail"]["code"]) == (409, "STALE_STORYBOARD")
    assert env.calls["enqueue"] == []


# ------------------------------------------------------------------ 登錄路由
@pytest.mark.asyncio
async def test_register_new_script_persists_hash_only_and_bumps_version(sessions):
    v0 = await seed(sessions, _doc(_shot("s1")))
    async with app_client(sessions) as c:
        r = await c.post(f"{BASE}/scripts", json={"script_id": "ep1", "title": "EP1", "text": "INT. ROOM\nhello"})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["changed"] is True and out["script"]["revision"] == 1 and out["document_version"] == v0 + 1
    assert out["script"]["source_sha256"] == sst.compute_script_sha256("INT. ROOM\nhello")
    doc, v = await stored(sessions)
    assert v == v0 + 1 and doc["production"]["scripts"]["ep1"]["updated_by"] == "user:1"
    assert "INT. ROOM" not in repr(doc)  # 全文不入庫
    assert "needs_update" not in doc["production"]["shots"]["s1"]


@pytest.mark.asyncio
async def test_register_revision_marks_affected_shots_only(sessions):
    await seed(sessions, _doc(_shot("s1"), _shot("s2", "approved"), _shot("s3", "approved")))
    async with app_client(sessions) as c:
        await c.post(f"{BASE}/scripts", json={"script_id": "ep1", "title": "EP1", "text": "v1"})
        before, v1 = await stored(sessions)
        r = await c.post(f"{BASE}/scripts", json={"script_id": "ep1", "title": "EP1", "text": "v2",
                                                   "affected_shot_ids": ["s1", "s2"]})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["script"]["revision"] == 2 and out["summary"]["marked_unapproved"] == ["s1"]
    assert out["summary"]["marked_approved"] == ["s2"] and out["document_version"] == v1 + 1
    doc, _ = await stored(sessions)
    s1, s2, s3 = (doc["production"]["shots"][k] for k in ("s1", "s2", "s3"))
    assert s1["needs_update"] is True and s1["stale"] is True and s1["stale_reason"] == "script rev 2 affects shot"
    assert s2["needs_update"] is True and s2["approval_status"] == "approved" and s2["stale"] is False
    assert s2["previs"] == before["production"]["shots"]["s2"]["previs"]
    assert s3 == before["production"]["shots"]["s3"]  # 未受影響者不動


@pytest.mark.asyncio
async def test_register_same_text_is_noop_and_does_not_mark(sessions):
    await seed(sessions, _doc(_shot("s1", "approved")))
    async with app_client(sessions) as c:
        await c.post(f"{BASE}/scripts", json={"script_id": "ep1", "title": "EP1", "text": "a\nb\n"})
        _, v1 = await stored(sessions)
        r = await c.post(f"{BASE}/scripts", json={"script_id": "ep1", "title": "EP1", "text": "a\r\nb\r\n",
                                                   "affected_shot_ids": ["s1"]})
    assert r.status_code == 200 and r.json()["changed"] is False and r.json()["summary"] is None
    doc, v2 = await stored(sessions)
    assert v2 == v1 and "needs_update" not in doc["production"]["shots"]["s1"]


@pytest.mark.asyncio
async def test_register_unknown_affected_shot_is_422_and_writes_nothing(sessions):
    v0 = await seed(sessions, _doc(_shot("s1")))
    async with app_client(sessions) as c:
        await c.post(f"{BASE}/scripts", json={"script_id": "ep1", "title": "EP1", "text": "v1"})
        _, v1 = await stored(sessions)
        r = await c.post(f"{BASE}/scripts", json={"script_id": "ep1", "title": "EP1", "text": "v2",
                                                   "affected_shot_ids": ["s1", "ghost"]})
    assert err(r) == (422, "SHOT_NOT_FOUND")
    doc, v2 = await stored(sessions)
    assert v2 == v1 and doc["production"]["scripts"]["ep1"]["revision"] == 1  # 整批不套用
    assert v0 < v1


@pytest.mark.asyncio
@pytest.mark.parametrize("body,status", [
    ({"script_id": "../x", "title": "t", "text": "x"}, 422),
    ({"script_id": "", "title": "t", "text": "x"}, 422),
    ({"script_id": "ep1", "title": "", "text": "x"}, 422),
    ({"script_id": "ep1", "title": "t", "text": "x", "evil": 1}, 422),
    ({"script_id": "ep1", "title": "t", "text": "x", "affected_shot_ids": ["../s1"]}, 422),
])
async def test_register_rejects_invalid_bodies(sessions, body, status):
    v0 = await seed(sessions, _doc(_shot("s1")))
    async with app_client(sessions) as c:
        r = await c.post(f"{BASE}/scripts", json=body)
    assert r.status_code == status
    assert (await stored(sessions))[1] == v0


@pytest.mark.asyncio
async def test_register_route_rejects_non_utf8_text_with_422_before_touching_db():
    """HTTP 層的孤立代理字元會在 FastAPI 預設 422 處理器就失敗（全站既有行為，非本刀範圍）；
    此處直接呼叫路由函式，證明路由自身對無法 UTF-8 編碼的文字回 422 INVALID_SCRIPT_ENCODING 且不碰 DB。"""
    body = SimpleNamespace(script_id="ep1", title="t", text="\ud800", affected_shot_ids=[], expected_document_version=None)
    with pytest.raises(HTTPException) as e:
        await routes.register_script_route(1, body, db=None, user=SimpleNamespace(id=1))
    assert e.value.status_code == 422 and e.value.detail["code"] == "INVALID_SCRIPT_ENCODING"


@pytest.mark.asyncio
async def test_register_expected_document_version_mismatch_is_409(sessions):
    v0 = await seed(sessions, _doc(_shot("s1")))
    async with app_client(sessions) as c:
        r = await c.post(f"{BASE}/scripts", json={"script_id": "ep1", "title": "EP1", "text": "v1",
                                                   "expected_document_version": v0 + 5})
        assert err(r) == (409, "CANVAS_VERSION_CONFLICT")
        assert (await stored(sessions))[1] == v0
        ok = await c.post(f"{BASE}/scripts", json={"script_id": "ep1", "title": "EP1", "text": "v1",
                                                    "expected_document_version": v0})
    assert ok.status_code == 200 and ok.json()["document_version"] == v0 + 1


@pytest.mark.asyncio
async def test_register_concurrent_write_between_read_and_update_is_409_cas(sessions, monkeypatch):
    v0 = await seed(sessions, _doc(_shot("s1")))
    real = routes._locked_canvas

    async def racing(db, project_id, user, expected):
        result = await real(db, project_id, user, expected)
        async with sessions() as other:  # 另一個寫入者在我們讀完後搶先提交
            row = await get_or_create(other, P, U)
            await save(other, P, U, row.document, row.document_version, trusted_first_frame_write=True)
        return result
    monkeypatch.setattr(routes, "_locked_canvas", racing)
    async with app_client(sessions) as c:
        r = await c.post(f"{BASE}/scripts", json={"script_id": "ep1", "title": "EP1", "text": "v1"})
    assert err(r) == (409, "CANVAS_VERSION_CONFLICT")
    doc, v = await stored(sessions)
    assert v == v0 + 1 and "scripts" not in doc["production"]  # 沒有覆寫對方


@pytest.mark.asyncio
async def test_register_feature_off_writes_nothing(sessions):
    document = _doc(_shot("s1"))
    document["features"] = {"story_source_tracking": False}
    v0 = await seed(sessions, document)
    async with app_client(sessions) as c:
        r = await c.post(f"{BASE}/scripts", json={"script_id": "ep1", "title": "EP1", "text": "v1"})
    assert r.status_code == 200 and r.json()["enabled"] is False and r.json()["document_version"] == v0
    assert (await stored(sessions))[1] == v0


@pytest.mark.asyncio
async def test_register_requires_project_access(sessions):
    v0 = await seed(sessions, _doc(_shot("s1")))
    async with app_client(sessions, user_id=2) as c:
        r = await c.post(f"{BASE}/scripts", json={"script_id": "ep1", "title": "EP1", "text": "v1"})
    assert r.status_code in (403, 404)
    assert (await stored(sessions))[1] == v0


# ------------------------------------------------------------------ 重綁路由
async def _prepared(sessions, approval="approved"):
    await seed(sessions, _doc(_shot("s1", approval)))
    async with app_client(sessions) as c:
        await c.post(f"{BASE}/scripts", json={"script_id": "ep1", "title": "EP1", "text": "v1"})
        r = await c.post(f"{BASE}/scripts", json={"script_id": "ep1", "title": "EP1", "text": "v2",
                                                   "affected_shot_ids": ["s1"]})
    return r.json()["script"]


@pytest.mark.asyncio
async def test_rebind_clears_needs_update_and_keeps_approval_untouched(sessions):
    script = await _prepared(sessions, "approved")
    _, v = await stored(sessions)
    async with app_client(sessions) as c:
        r = await c.post(f"{BASE}/shots/s1/rebind-source", json={
            "script_id": "ep1", "expected_script_revision": script["revision"],
            "expected_script_sha256": script["source_sha256"]})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["needs_update"] is False and out["approval_status"] == "approved" and out["document_version"] == v + 1
    assert out["storyboard_source"] == {"script_id": "ep1", "script_revision": 2, "source_sha256": script["source_sha256"]}
    doc, _ = await stored(sessions)
    shot = doc["production"]["shots"]["s1"]
    assert shot["needs_update"] is False and shot["stale_reason"] == "" and shot["previs"]["sha256"] == SHA_A


@pytest.mark.asyncio
async def test_rebind_reapprove_only_when_requested(sessions):
    script = await _prepared(sessions, "draft")
    body = {"script_id": "ep1", "expected_script_revision": script["revision"],
            "expected_script_sha256": script["source_sha256"]}
    async with app_client(sessions) as c:
        r1 = await c.post(f"{BASE}/shots/s1/rebind-source", json=body)
        assert r1.json()["approval_status"] == "draft" and r1.json()["needs_update"] is False
        r2 = await c.post(f"{BASE}/shots/s1/rebind-source", json={**body, "reapprove": True})
    assert r2.status_code == 200 and r2.json()["approval_status"] == "approved"


@pytest.mark.asyncio
async def test_rebind_to_stale_revision_or_bad_input_is_rejected_without_write(sessions):
    script = await _prepared(sessions)
    _, v = await stored(sessions)
    ok = {"script_id": "ep1", "expected_script_revision": script["revision"], "expected_script_sha256": script["source_sha256"]}
    async with app_client(sessions) as c:
        stale = await c.post(f"{BASE}/shots/s1/rebind-source", json={**ok, "expected_script_revision": 1})
        assert err(stale) == (409, "STALE_STORYBOARD")
        wrong_sha = await c.post(f"{BASE}/shots/s1/rebind-source", json={**ok, "expected_script_sha256": "b" * 64})
        assert err(wrong_sha) == (409, "STALE_STORYBOARD")
        not_hex = await c.post(f"{BASE}/shots/s1/rebind-source", json={**ok, "expected_script_sha256": "Z" * 64})
        assert err(not_hex) == (422, "INVALID_SCRIPT_SHA")
        short = await c.post(f"{BASE}/shots/s1/rebind-source", json={**ok, "expected_script_sha256": "b" * 10})
        assert short.status_code == 422
        no_script = await c.post(f"{BASE}/shots/s1/rebind-source", json={**ok, "script_id": "nope"})
        assert err(no_script) == (422, "INCOMPLETE_BINDING")
        no_shot = await c.post(f"{BASE}/shots/ghost/rebind-source", json=ok)
        assert err(no_shot) == (422, "SHOT_NOT_FOUND")
        extra = await c.post(f"{BASE}/shots/s1/rebind-source", json={**ok, "approval_status": "approved"})
        assert extra.status_code == 422  # extra=forbid：不能夾帶其他欄位
    doc, v2 = await stored(sessions)
    assert v2 == v and doc["production"]["shots"]["s1"]["needs_update"] is True


@pytest.mark.asyncio
async def test_rebind_expected_document_version_mismatch_is_409(sessions):
    script = await _prepared(sessions)
    _, v = await stored(sessions)
    async with app_client(sessions) as c:
        r = await c.post(f"{BASE}/shots/s1/rebind-source", json={
            "script_id": "ep1", "expected_script_revision": script["revision"],
            "expected_script_sha256": script["source_sha256"], "expected_document_version": v - 1})
    assert err(r) == (409, "CANVAS_VERSION_CONFLICT")
    assert (await stored(sessions))[0]["production"]["shots"]["s1"]["needs_update"] is True


@pytest.mark.asyncio
async def test_rebind_feature_off_is_noop(sessions):
    script = await _prepared(sessions)
    document, v = await stored(sessions)
    document = deepcopy(document)
    document["features"] = {"story_source_tracking": False}
    async with sessions() as db:
        row = await get_or_create(db, P, U)
        await save(db, P, U, document, row.document_version, trusted_first_frame_write=True)
    async with app_client(sessions) as c:
        r = await c.post(f"{BASE}/shots/s1/rebind-source", json={
            "script_id": "ep1", "expected_script_revision": script["revision"],
            "expected_script_sha256": script["source_sha256"]})
    assert r.status_code == 200 and r.json()["enabled"] is False
    assert (await stored(sessions))[0]["production"]["shots"]["s1"]["needs_update"] is True


# ------------------------------------------------------------------ PUT /canvas 保護（save）
def _tracked_doc() -> dict:
    doc = _doc(_shot("s1", "approved"), _shot("s2"))
    doc, _ = sst.register_script_revision(doc, "ep1", "EP1", "v1", "t", now=1.0)
    doc, _ = sst.register_script_revision(doc, "ep1", "EP1", "v2", "t", now=2.0)
    s = doc["production"]["scripts"]["ep1"]
    doc = sst.rebind_shot_source(doc, "s1", "ep1", s["revision"], s["source_sha256"])
    doc, _ = sst.apply_script_revision(doc, "ep1", ["s1", "s2"])
    return doc


async def _put(sessions, mutate):
    async with sessions() as db:
        row = await get_or_create(db, P, U)
        client_doc = deepcopy(row.document)
        mutate(client_doc)
        await save(db, P, U, client_doc, row.document_version)  # 預設不受信任＝PUT /canvas 路徑
    return (await stored(sessions))[0]


@pytest.mark.asyncio
async def test_put_canvas_cannot_delete_or_edit_scripts(sessions):
    await seed(sessions, _tracked_doc())
    original, _ = await stored(sessions)
    assert (await _put(sessions, lambda d: d["production"].pop("scripts")))["production"]["scripts"] == original["production"]["scripts"]

    def tamper(d):
        d["production"]["scripts"]["ep1"]["source_sha256"] = "c" * 64
        d["production"]["scripts"]["ep1"]["revision"] = 99
        d["production"]["scripts"]["evil"] = {"script_id": "evil", "revision": 1, "source_sha256": "d" * 64}
    assert (await _put(sessions, tamper))["production"]["scripts"] == original["production"]["scripts"]


@pytest.mark.asyncio
async def test_put_canvas_cannot_clear_or_forge_shot_source_markers(sessions):
    await seed(sessions, _tracked_doc())
    original, _ = await stored(sessions)

    def attack(d):
        s1, s2 = d["production"]["shots"]["s1"], d["production"]["shots"]["s2"]
        s1["needs_update"] = False                      # 想清除待更新
        s1["storyboard_source"]["source_sha256"] = "e" * 64  # 想改綁定
        s2.pop("storyboard_source", None)
        s2["needs_update"] = False
    after = (await _put(sessions, attack))["production"]["shots"]
    for sid in ("s1", "s2"):
        assert after[sid].get("needs_update") == original["production"]["shots"][sid].get("needs_update")
        assert after[sid].get("storyboard_source") == original["production"]["shots"][sid].get("storyboard_source")
    assert after["s1"]["needs_update"] is True


@pytest.mark.asyncio
async def test_put_canvas_cannot_forge_source_on_shot_that_had_none(sessions):
    await seed(sessions, _doc(_shot("s1")))

    def forge(d):
        d["production"]["shots"]["s1"]["storyboard_source"] = {"script_id": "x", "script_revision": 1, "source_sha256": SHA_A}
        d["production"]["shots"]["s1"]["needs_update"] = True
        d["production"]["scripts"] = {"x": {"script_id": "x"}}
    shot = (await _put(sessions, forge))["production"]
    assert "storyboard_source" not in shot["shots"]["s1"] and "needs_update" not in shot["shots"]["s1"]
    assert "scripts" not in shot


@pytest.mark.asyncio
async def test_put_canvas_cannot_flip_tracking_feature_flag(sessions):
    await seed(sessions, _tracked_doc())

    def off(d):
        d.setdefault("features", {})["story_source_tracking"] = False
        d["production"].setdefault("features", {})["story_source_tracking"] = False
    after = (await _put(sessions, off))
    assert sst.tracking_enabled(after) is True
    document = _tracked_doc()
    document["features"] = {"story_source_tracking": False}
    document["production"]["features"] = {"story_source_tracking": False}
    await seed(sessions, document)

    def on(d):
        d["features"]["story_source_tracking"] = True
        d["production"]["features"]["story_source_tracking"] = True
    assert sst.tracking_enabled(await _put(sessions, on)) is False  # 關閉狀態也不能被客戶端翻回（只有受信任寫入）


@pytest.mark.asyncio
async def test_put_canvas_still_allows_normal_edits_and_legacy_docs_unchanged(sessions):
    await seed(sessions, _tracked_doc())
    after = await _put(sessions, lambda d: d["production"]["shots"]["s2"].__setitem__("prompt", "edited"))
    assert after["production"]["shots"]["s2"]["prompt"] == "edited"
    assert after["production"]["shots"]["s2"]["needs_update"] is True  # 保護欄位仍在

    legacy = _doc(_shot("s1"))
    assert protect_story_source_fields(legacy, deepcopy(legacy)) == legacy
    assert protect_story_source_fields(None, legacy) == legacy


@pytest.mark.asyncio
async def test_trusted_write_may_change_story_fields(sessions):
    await seed(sessions, _tracked_doc())
    async with sessions() as db:
        row = await get_or_create(db, P, U)
        d = deepcopy(row.document)
        d["production"]["shots"]["s2"]["needs_update"] = False
        await save(db, P, U, d, row.document_version, trusted_first_frame_write=True)
    assert (await stored(sessions))[0]["production"]["shots"]["s2"]["needs_update"] is False


@pytest.mark.asyncio
async def test_route_written_fields_survive_a_stale_client_copy_put(sessions):
    """客戶端手上是登錄前的舊文件整份回寫：路由寫入的標記不得被洗掉。"""
    await seed(sessions, _doc(_shot("s1", "approved")))
    old_copy, _ = await stored(sessions)
    old_copy = deepcopy(old_copy)
    async with app_client(sessions) as c:
        await c.post(f"{BASE}/scripts", json={"script_id": "ep1", "title": "EP1", "text": "v1"})
        await c.post(f"{BASE}/scripts", json={"script_id": "ep1", "title": "EP1", "text": "v2", "affected_shot_ids": ["s1"]})
    async with sessions() as db:
        row = await get_or_create(db, P, U)
        await save(db, P, U, old_copy, row.document_version)  # 用新版本號回寫舊內容
    doc, _ = await stored(sessions)
    assert doc["production"]["scripts"]["ep1"]["revision"] == 2
    assert doc["production"]["shots"]["s1"]["needs_update"] is True


def test_protect_function_does_not_mutate_inputs():
    stored_doc, incoming = _tracked_doc(), _tracked_doc()
    incoming["production"].pop("scripts")
    snap_s, snap_i = deepcopy(stored_doc), deepcopy(incoming)
    out = protect_story_source_fields(stored_doc, incoming)
    assert stored_doc == snap_s and incoming == snap_i and "scripts" in out["production"]
    assert out is not incoming
