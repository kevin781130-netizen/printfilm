"""Personal project HTTP and persistence regression tests on isolated PostgreSQL."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from sqlalchemy import select

from app.api.drama import router
from app.database import get_db
from app.deps import get_current_user
from app.models_drama import DramaEpisodeFragment
from app.services.teams.script_updates import episode_rows
from tests.conftest import make_user


@pytest.mark.parametrize("content", [None, {}, [], {"episodes": []}])
def test_empty(content):
    assert episode_rows(content) == []


@pytest.mark.parametrize("content", [
    [{"episodeNumber": 1}, {"episodeNumber": "01"}],
    [{"episodeNumber": 2}, {}], [None], {"episodes": "bad"},
    [{"episodeNumber": True}], [{"body": []}], [{"episodeNumber": 121}],
])
def test_ambiguous_data_is_rejected(content):
    with pytest.raises(HTTPException) as error:
        episode_rows(content)
    assert error.value.status_code == 409


@pytest.mark.asyncio
async def test_personal_script_and_board_round_trip(db_session, monkeypatch):
    app = FastAPI()
    app.include_router(router, prefix="/api")
    owner = await make_user(db_session)
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[get_current_user] = lambda: owner
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test/api/drama/") as c:
        project = await c.post("projects", json={"source": "A short story about a village by the sea.", "episode_count": 2})
        assert project.status_code == 200, project.text
        pid = project.json()["id"]
        path = f"scripts/{pid}"
        assert (await c.patch(path, json={"summary": {"episodeCount": 2, "extra": "keep"}})).is_success
        first = {"summary": "draft", "version": 0}
        for _ in range(2):
            saved = await c.patch(path + "/episodes/1", json=first)
            assert saved.status_code == 200, saved.text
            assert saved.json()["version"] == 1
        body = "A lighthouse shines across the waves. " * 30
        assert (await c.patch(path + "/episodes/2", json={"version": 0, "body": body})).is_success
        assert (await c.patch(path + "/episodes/1", json={"version": 1, "body": "changed"})).is_success
        assert (await c.patch(path + "/episodes/1", json={"version": 1, "body": "stale"})).status_code == 409
        db_session.expire_all()
        await db_session.refresh(owner)
        script = (await c.get(path)).json()
        assert script["summary"]["extra"] == "keep"
        rows = script["episode_content"]["episodes"]
        assert [(r["episodeNumber"], r["body"]) for r in rows] == [(1, "changed"), (2, body)]
        assert rows[0]["summary"] == "draft"
        assert script["params"]["episode_versions"] == {"1": 2, "2": 1}

        async def run(*args, executor, **kwargs):
            return None, await executor()

        from app.api.drama import episodes
        monkeypatch.setattr(episodes, "run_billed_ephemeral", run)
        seed = AsyncMock(return_value=SimpleNamespace(created_count=0))
        monkeypatch.setattr(episodes, "seed_assets_from_script", seed)
        monkeypatch.setattr(episodes, "record_seed_assets_llm_usage", AsyncMock())
        request = {"project_id": pid, "episode_number": 2}
        confirmation = await c.post("episodes/confirm_from_script", json=request)
        assert confirmation.is_success, confirmation.text
        board = confirmation.json()["episode"]
        assert board["params"]["episodeNumber"] == 2
        fragment = (await db_session.scalars(select(DramaEpisodeFragment).where(
            DramaEpisodeFragment.episode_id == board["id"]))).first()
        assert fragment is not None
        fragment.cover, fragment.video = "existing.png", "existing.mp4"
        await db_session.commit()
        retry = await c.post("episodes/confirm_from_script", json=request)
        assert retry.json()["reused"] and retry.json()["episode"]["id"] == board["id"]
        await db_session.refresh(fragment)
        assert (fragment.cover, fragment.video) == ("existing.png", "existing.mp4")
        seed.assert_awaited_once()
        protected = await c.post(f"episodes/{board['id']}/plan_fragments", json={})
        assert protected.status_code == 409, protected.text
        await db_session.refresh(fragment)
        assert (fragment.cover, fragment.video) == ("existing.png", "existing.mp4")
        legacy = {"episodes": [{"content": "legacy"}, {"episodeNumber": "3", "extra": 9}], "ext": True}
        assert (await c.patch(path, json={"episode_content": legacy})).is_success
        assert (await c.patch(path + "/episodes/3", json={"summary": "three"})).is_success
        script = (await c.get(path)).json()
        assert script["summary"]["episodeCount"] == 3
        assert script["episode_content"]["ext"]
        rows = script["episode_content"]["episodes"]
        assert rows == [{"episodeNumber": 1, "content": "legacy"}, {"episodeNumber": 3, "extra": 9, "summary": "three"}]

@pytest.mark.asyncio
async def test_concurrent_episode_writes(db_session):
    import asyncio
    from sqlalchemy.ext.asyncio import async_sessionmaker
    from app.models_drama import DramaProject, DramaScript
    from app.services.teams.script_updates import patch_episode_body

    # Separate connections must see committed fixtures. Only the test-owned rows are removed.
    sessions = async_sessionmaker(db_session.bind.engine, expire_on_commit=False)
    async with sessions.begin() as db:
        owner = await make_user(db)
        project = DramaProject(user_id=owner.id, title="concurrency")
        db.add(project)
        await db.flush()
        script = DramaScript(project_id=project.id, episode_content=[])
        db.add(script)

    async def save(number, text):
        async with sessions.begin() as db:
            return await patch_episode_body(db, project.id, number, {"version": 0, "body": text})

    try:
        await asyncio.gather(save(1, "first"), save(2, "second"))
        results = await asyncio.gather(save(3, "a"), save(3, "b"), return_exceptions=True)
        assert sum(isinstance(r, HTTPException) and r.status_code == 409 for r in results) == 1
        async with sessions() as db:
            rows = (await db.get(DramaScript, script.id)).episode_content["episodes"]
            assert [r["episodeNumber"] for r in rows] == [1, 2, 3]
            assert [r["body"] for r in rows[:2]] == ["first", "second"]
    finally:
        async with sessions.begin() as db:
            await db.delete(await db.get(DramaProject, project.id))
            await db.delete(await db.get(type(owner), owner.id))

def test_legacy_planning_and_cover_only_protection():
    from app.services.drama.seed import _fragment_is_protected, resolve_episode_script_body
    episode = SimpleNamespace(params={"episodeNumber": "1"})
    assert resolve_episode_script_body([{"content": "legacy"}], episode) == "legacy"
    assert _fragment_is_protected(SimpleNamespace(cover="frame.png", video="", params={}))
