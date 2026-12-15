"""KNIFE 04 契约：画布版本语义、漫剧分镜绑定与解除绑定。SQLite 与 PostgreSQL 各跑一次。"""
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import delete, update

from app.models import Project, Shot, Template
from app.models_drama import DramaEpisode, DramaEpisodeFragment
from app.models_tasks import TaskRun
from tests.test_character_identity import ctx, proposed  # noqa: F401
from tests.test_uni08_production_dispatch import d  # noqa: F401

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def locked(ctx):  # noqa: F811
    """已锁定 R1 造型的角色，并附带本项目与外部项目的分镜。"""
    c = ctx
    await proposed(c)
    await c.send(c.lock)
    c.rev = 2
    async with c.factory() as db:
        own, foreign = (DramaEpisode(name="E", project_id=pid) for pid in (c.pid, c.other_pid))
        db.add_all([own, foreign])
        await db.flush()
        frags = [DramaEpisodeFragment(episode_id=ep.id, content="镜头") for ep in (own, own, foreign)]
        db.add_all(frags)
        await db.commit()
        c.episode, c.frag, c.frag2, c.foreign = own.id, frags[0].id, frags[1].id, frags[2].id
        c.foreign_episode = foreign.id

    async def act(body, code=200, uid=None):
        """带当前身份版本提交；成功后推进版本。"""
        result = await c.send({"request_id": uuid4().hex, "expected_revision": c.rev, **body}, code, uid)
        if code == 200:
            c.rev = result["revision"]
        return result

    async def view():
        """读取服务端当前身份。"""
        return (await c.client.get(c.path, headers=c.hdr(c.owner))).json()

    c.act, c.view = act, view
    yield c
    async with c.factory() as db:
        own_tasks = TaskRun.episode_id.in_([c.episode, c.foreign_episode])
        await db.execute(update(TaskRun).where(own_tasks).values(episode_id=None, fragment_id=None))
        await db.execute(delete(DramaEpisode).where(DramaEpisode.id.in_([c.episode, c.foreign_episode])))
        await db.commit()


async def test_canvas_autosave_keeps_identity_binding(locked):
    c = locked
    doc, version = await c.load()
    node = doc["nodes"][0]["id"]
    await c.act({**c.ids, "action": "bind_canvas", "node_id": node, "document_version": version})
    doc["nodes"][0]["position"] = {"x": 999, "y": 1}
    await c.store(doc)
    binding = (await c.view())["bindings"][0]
    assert binding["stale"] is False
    assert binding["target"]["document_version"] == version  # 历史快照保留
    # 绑定当下仍有并发保护
    await c.act({**c.ids, "action": "bind_canvas", "node_id": node, "document_version": version}, 409)
    # 节点消失才算目标失效
    doc["nodes"] = [n for n in doc["nodes"] if n["id"] != node]
    await c.store(doc)
    binding = (await c.view())["bindings"][0]
    assert (binding["stale"], binding["stale_reason"]) == (True, "target_missing")


async def test_new_look_revision_marks_old_bindings(locked):
    c = locked
    await c.act({**c.ids, "action": "bind_drama", "episode_id": c.episode, "fragment_id": c.frag})
    await c.act({**c.propose, "look_id": c.ids["look_id"], "request_id": "p2", "expected_revision": c.rev})
    assert (await c.view())["bindings"][0]["stale"] is False  # 待确认版不影响现有引用
    await c.act({**c.lock, "look_revision": 2, "request_id": "l2", "expected_revision": c.rev})
    old = (await c.view())["bindings"][0]
    assert (old["stale"], old["stale_reason"], old["look_revision"]) == (True, "look_revised", 1)


async def test_drama_fragment_binding_scope(locked):
    c = locked
    bind = {**c.ids, "action": "bind_drama", "episode_id": c.episode, "fragment_id": c.frag}
    await c.act({**bind, "episode_id": c.foreign_episode, "fragment_id": c.foreign}, 404)
    await c.act({**bind, "episode_id": c.foreign_episode}, 404)
    await c.act(bind, 404, uid=c.outsider)
    result = await c.act(bind)
    target = result["bindings"][0]["target"]
    assert target == {"kind": "drama", "project_id": c.pid, "episode_id": c.episode, "fragment_id": c.frag}
    async with c.factory() as db:
        await db.execute(delete(DramaEpisodeFragment).where(DramaEpisodeFragment.id == c.frag))
        await db.commit()
    assert (await c.view())["bindings"][0]["stale_reason"] == "target_missing"


async def test_unbind_keeps_history_and_only_hits_one_target(locked):
    c = locked
    bind = {**c.ids, "action": "bind_drama", "episode_id": c.episode}
    await c.act({**bind, "fragment_id": c.frag})
    await c.act({**bind, "fragment_id": c.frag2})
    off = {"action": "unbind", "character_id": c.ids["character_id"], "kind": "drama", "fragment_id": c.frag}
    await c.act({**off, "expected_revision": 1}, 409)
    await c.act(off, 404, uid=c.outsider)
    await c.act({**off, "character_id": "0" * 32}, 409)
    result = await c.act(off)
    first, second = result["bindings"]
    assert first["stale"] and first["stale_reason"] == "unbound" and first["unbound_by"] == c.owner
    assert second["stale"] is False
    await c.act(off, 404)  # 重复解除
    again = await c.act({**bind, "fragment_id": c.frag})
    assert [b["stale"] for b in again["bindings"]] == [True, False, False]


async def test_short_shot_version_is_history_not_identity(locked):
    c = locked
    async with c.factory() as db:
        tpl = Template(id=uuid4().hex, name="t", style_prefix="")
        short = Project(user_id=c.owner, template_id=tpl.id, source_text="t")
        db.add(tpl)
        await db.flush()
        db.add(short)
        await db.flush()
        shot = Shot(project_id=short.id, shot_no=1)
        db.add(shot)
        await db.commit()
        try:
            await c.act({**c.ids, "action": "bind_short", "short_project_id": short.id,
                         "shot_id": shot.id, "shot_version": shot.version})
            shot.version += 1
            await db.commit()
            assert (await c.view())["bindings"][0]["stale"] is False
            await c.act({"action": "unbind", "character_id": c.ids["character_id"], "kind": "short",
                         "short_project_id": short.id, "shot_id": shot.id})
            assert (await c.view())["bindings"][0]["stale_reason"] == "unbound"
        finally:
            for row in (Shot, Project):
                await db.execute(delete(row).where(row.id == (shot.id if row is Shot else short.id)))
            await db.execute(delete(Template).where(Template.id == tpl.id))
            await db.commit()
