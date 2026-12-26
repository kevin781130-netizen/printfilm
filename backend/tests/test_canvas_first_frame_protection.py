"""G3-S4a：PUT /canvas 通用整份寫入不得刪除/新增/竄改 first_frame 與 require_first_frame（一次性 SQLite，不碰業務庫）。"""
from copy import deepcopy
from types import SimpleNamespace

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
import app.models_teams  # noqa: F401

from app.models_printfilm_studio import PrintfilmStudioCanvasDocument, PrintfilmStudioWorkflowRun
from app.printfilm_studio.canvas.service import get_or_create, protect_first_frame_fields, save

SHA = "a" * 64
FF = {"sha256": SHA, "approval_state": "approved", "approved_sha256": SHA,
      "generation": {"client_request_id": "r1", "status": "succeeded"}, "stale": False}


def doc(shots, **extra):
    return {"nodes": [], "edges": [], "production": {"schema_version": 1, "shots": shots}, **extra}


def shot(**kw):
    return {"prompt": "p", "revision": 1, **kw}


@pytest_asyncio.fixture
async def sessions(tmp_path, monkeypatch):
    monkeypatch.setattr("app.printfilm_studio.sharing.ensure_enabled", lambda: None)
    from app.models_drama import DramaProject
    engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / 'c.db').as_posix()}")
    async with engine.begin() as c:
        await c.run_sync(DramaProject.__table__.create)
        await c.execute(DramaProject.__table__.insert().values(id=1, user_id=1, title="t"))
        await c.run_sync(PrintfilmStudioCanvasDocument.__table__.create)
        await c.run_sync(PrintfilmStudioWorkflowRun.__table__.create)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


P, U = SimpleNamespace(id=1, team_id=None), SimpleNamespace(id=1)


async def seed(sessions, document):
    """以 trusted 路徑種入含首幀的文件（模擬 pipeline 純函式寫入）。"""
    async with sessions() as db:
        row = await get_or_create(db, P, U)
        await db.commit()
        saved = await save(db, P, U, document, row.document_version, trusted_first_frame_write=True)
        return saved.document_version


async def current(sessions):
    async with sessions() as db:
        return (await get_or_create(db, P, U)).document


@pytest.mark.asyncio
async def test_deleting_first_frame_is_restored(sessions):
    v = await seed(sessions, doc({"s1": shot(first_frame=deepcopy(FF), require_first_frame=True)}))
    async with sessions() as db:
        await save(db, P, U, doc({"s1": shot()}), v)
    s = (await current(sessions))["production"]["shots"]["s1"]
    assert s["first_frame"] == FF and s["require_first_frame"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("mutate", [
    lambda f: f.update(sha256="b" * 64),
    lambda f: f.update(approval_state="pending"),
    lambda f: f.update(approved_sha256="c" * 64),
    lambda f: f.update(generation={"status": "failed"}),
    lambda f: f.update(stale=True),
])
async def test_tampering_first_frame_fields_is_reverted(sessions, mutate):
    v = await seed(sessions, doc({"s1": shot(first_frame=deepcopy(FF), require_first_frame=True)}))
    forged = deepcopy(FF); mutate(forged)
    async with sessions() as db:
        await save(db, P, U, doc({"s1": shot(first_frame=forged, require_first_frame=False)}), v)
    s = (await current(sessions))["production"]["shots"]["s1"]
    assert s["first_frame"] == FF and s["require_first_frame"] is True


@pytest.mark.asyncio
async def test_client_cannot_fabricate_first_frame_on_shot_without_one(sessions):
    v = await seed(sessions, doc({"s1": shot()}))
    async with sessions() as db:
        await save(db, P, U, doc({"s1": shot(first_frame=deepcopy(FF), require_first_frame=True)}), v)
    s = (await current(sessions))["production"]["shots"]["s1"]
    assert "first_frame" not in s and "require_first_frame" not in s


@pytest.mark.asyncio
async def test_legacy_document_without_first_frame_behaves_as_before(sessions):
    v = await seed(sessions, doc({"s1": shot(approval_status="draft")}))
    async with sessions() as db:
        saved = await save(db, P, U, doc({"s1": shot(approval_status="approved", prompt="edited"), "s2": shot()},
                                         marker="m"), v)
    d = saved.document
    assert d["marker"] == "m" and d["production"]["shots"]["s1"]["prompt"] == "edited"
    assert d["production"]["shots"]["s1"]["approval_status"] == "approved"
    assert "s2" in d["production"]["shots"]
    # 完全無 production 的舊文件
    async with sessions() as db:
        saved2 = await save(db, P, U, {"nodes": [], "marker": "x"}, saved.document_version)
    assert saved2.document["marker"] == "x"


@pytest.mark.asyncio
async def test_other_fields_still_editable_while_first_frame_protected(sessions):
    v = await seed(sessions, doc({"s1": shot(first_frame=deepcopy(FF))}))
    async with sessions() as db:
        saved = await save(db, P, U, doc({"s1": shot(prompt="new prompt")}, marker="ok"), v)
    d = saved.document
    assert d["marker"] == "ok" and d["production"]["shots"]["s1"]["prompt"] == "new prompt"
    assert d["production"]["shots"]["s1"]["first_frame"] == FF


@pytest.mark.asyncio
async def test_trusted_pipeline_write_may_change_first_frame(sessions):
    v = await seed(sessions, doc({"s1": shot(first_frame=deepcopy(FF))}))
    newer = deepcopy(FF); newer.update(sha256="d" * 64, approval_state="pending", approved_sha256=None)
    async with sessions() as db:
        saved = await save(db, P, U, doc({"s1": shot(first_frame=newer)}), v, trusted_first_frame_write=True)
    assert saved.document["production"]["shots"]["s1"]["first_frame"]["sha256"] == "d" * 64


@pytest.mark.asyncio
async def test_version_conflict_still_409_and_nothing_written(sessions):
    v = await seed(sessions, doc({"s1": shot(first_frame=deepcopy(FF))}))
    async with sessions() as db:
        with pytest.raises(HTTPException) as e:
            await save(db, P, U, doc({"s1": shot()}), v - 1)
        assert e.value.status_code == 409
        await db.rollback()
    assert (await current(sessions))["production"]["shots"]["s1"]["first_frame"] == FF


def test_pure_function_does_not_mutate_inputs_and_handles_garbage():
    stored = doc({"s1": shot(first_frame=deepcopy(FF))})
    incoming = doc({"s1": shot(), "s2": "not-a-dict"})
    snap_in, snap_st = deepcopy(incoming), deepcopy(stored)
    out = protect_first_frame_fields(stored, incoming)
    assert incoming == snap_in and stored == snap_st
    assert out["production"]["shots"]["s1"]["first_frame"] == FF
    assert out["production"]["shots"]["s2"] == "not-a-dict"
    assert protect_first_frame_fields(None, {"nodes": []}) == {"nodes": []}
    assert protect_first_frame_fields("junk", doc({"s": shot(first_frame=1)}))["production"]["shots"]["s"].get("first_frame") is None
