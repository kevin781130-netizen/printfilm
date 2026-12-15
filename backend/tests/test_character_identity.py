"""Use the existing two-database harness. No generation or GPU required."""
import asyncio
from uuid import uuid4

import pytest
import pytest_asyncio
from fastapi import HTTPException
from PIL import Image
from sqlalchemy import delete, text

from app.api.drama import router
from app.models import Project, Shot, Template, User
from app.models_drama import DramaAsset, DramaProject, IDENTITY_KEY, SHEET_KEY
from app.printfilm_studio.integration.assets import import_asset, asset_out
from app.services import private_media
from tests.test_uni08_production_dispatch import d  # noqa: F401

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def ctx(d, monkeypatch):
    d.client._transport.app.include_router(router, prefix="/api")
    monkeypatch.setattr(private_media, "PRIVATE_ROOT", d.tmp / "private")
    d.file = private_media.private_dir(d.pid) / ("studio_" + uuid4().hex + ".png")
    Image.new("RGB", (90, 40), "blue").save(d.file)
    async with d.factory() as db:
        role = DramaAsset(project_id=d.pid, type="character", name="A",
                          params={"reference_slots": list(range(9)), "prompt": "original"})
        img = DramaAsset(project_id=d.pid, type="material", asset_type="image",
                         url=f"/static/generated/p{d.pid}/{d.file.name}", params={"source": "upload"})
        db.add_all([role, img])
        await db.commit()
        d.aid, d.img = role.id, img.id
    d.path = f"/api/drama/assets/{d.aid}/identity"
    d.propose = dict(action="propose", expected_revision=0, request_id="r1",
                     sheet_asset_id=d.img, layout="front_left_right")

    async def post(body, code=200, uid=None):
        res = await d.client.post(d.path, headers=d.hdr(uid or d.owner), json=body)
        assert res.status_code == code, res.text
        return res.json()

    d.send = post
    return d


async def proposed(c):
    result = await c.send(c.propose)
    lid = result["receipt"]["look_id"]
    sheet = result["looks"][lid][0]["canonical_sheet"]
    c.ids = dict(character_id=result["character_id"], look_id=lid, look_revision=1)
    c.lock = dict(**c.ids, expected_revision=1, action="lock", request_id="l1",
                  sha256=sheet["sha256"], confirmed=True)
    return result


async def test_legacy_lock_history_and_replay(ctx):
    c = ctx
    assert (await c.client.get(c.path, headers=c.hdr(c.owner))).json()["status"] == "NOT_CONFIGURED"
    first = await proposed(c)
    assert first == await c.send(c.propose)
    await c.send({**c.propose, "style": "different"}, 409)
    await c.send({**c.lock, "confirmed": False}, 409)
    await c.send({**c.lock, "sha256": "0"*64}, 409)
    result = await c.send(c.lock)
    assert (await c.client.get(c.path, headers=c.hdr(c.owner))).json()["looks"] == result["looks"]
    lid = c.ids["look_id"]
    revised = await c.send({**c.propose, "expected_revision": 2, "request_id": "r2",
                            "look_id": lid, "costume": "green"})
    assert revised["looks"][lid][0] == result["looks"][lid][0]
    assert revised["looks"][lid][1]["status"] == "REVIEW_REQUIRED"
    other = await c.send({**c.propose, "expected_revision": 3, "request_id": "r3"})
    assert len(other["looks"]) == 2
    assert other["character_id"] == c.ids["character_id"]
    async with c.factory() as db:
        row = await db.get(DramaAsset, c.aid)
        assert row.params["reference_slots"] == list(range(9))
        assert IDENTITY_KEY not in asset_out(row)["params"]


async def test_authority_validation_and_changed_file(ctx):
    c = ctx
    for uid in (c.outsider, c.operator, c.admin):
        await c.send(c.propose, 404, uid)
        assert (await c.client.get(c.path, headers=c.hdr(uid))).status_code == 404
    for bad in ({"layout": "crop"}, {"sheet_asset_id": [c.img]}, {"confirmed": True},
                {"sheet_asset_id": True}, {"sheet_asset_id": c.aid}):
        await c.send({**c.propose, **bad}, 422)
    async with c.factory() as db:
        foreign = DramaAsset(project_id=c.other_pid, type="material", asset_type="image")
        db.add(foreign)
        await db.commit()
        await c.send({**c.propose, "sheet_asset_id": foreign.id}, 422)
    await proposed(c)
    Image.new("RGB", (90, 40), "red").save(c.file)
    await c.send(c.lock, 409)


async def test_stale_orm_and_import(ctx):
    c = ctx
    async with c.factory() as db:
        old = await db.get(DramaAsset, c.aid)
        await db.commit()
        await proposed(c)
        await c.send(c.lock)
        old.params = {"prompt": "overwrite"}
        with pytest.raises(HTTPException):
            await db.commit()
        await db.rollback()
        owner = await db.get(User, c.owner)
        dest = DramaProject(user_id=owner.id, title="copy")
        db.add(dest)
        await db.commit()
        clone = await import_asset(db, dest, owner, c.aid)
        assert clone.params == {"reference_slots": list(range(9)), "prompt": "original"}
        from app.services.teams.content import copy_asset
        copy, _ = await copy_asset(db, None, c.owner, c.aid, dest.id)
        assert IDENTITY_KEY not in copy.params
        await db.commit()
        copied = await import_asset(db, dest, owner, c.img)
        assert SHEET_KEY not in copied.params
        await db.execute(delete(DramaProject).where(DramaProject.id == dest.id))
        await db.commit()
        for aid in (c.aid, c.img):
            row = await db.get(DramaAsset, aid)
            await db.delete(row)
            with pytest.raises(HTTPException):
                await db.commit()
            await db.rollback()


async def test_concurrent_revision(ctx):
    c = ctx
    results = await asyncio.gather(*(c.client.post(c.path, headers=c.hdr(c.owner),
        json={**c.propose, "request_id": str(index)}) for index in range(2)))
    assert sorted(r.status_code for r in results) == [200, 409]


async def test_explicit_bindings(ctx):
    c = ctx
    await proposed(c)
    doc, version = await c.load()
    node = doc["nodes"][0]["id"]
    bind = dict(**c.ids, action="bind_canvas", request_id="canvas", expected_revision=1,
                node_id=node, document_version=version)
    await c.send(bind, 409)
    await c.send(c.lock)
    bind["expected_revision"] = 2
    await c.send({**bind, "document_version": version+1}, 409)
    await c.send({**bind, "node_id": "unknown"}, 422)
    canvas = await c.send(bind)
    assert canvas["bindings"][0]["target"]["node_id"] == node
    if "productionAssetId" in doc["nodes"][0]["data"]:
        target = canvas["bindings"][0]["target"]
        assert target["production_asset_id"] == doc["nodes"][0]["data"]["productionAssetId"]
        assert target["asset_revision"] == doc["nodes"][0]["data"]["assetRevision"]
    async with c.factory() as db:
        tpl = Template(id=uuid4().hex, name="test", style_prefix="")
        db.add(tpl)
        await db.flush()
        short = Project(user_id=c.outsider, template_id=tpl.id, source_text="test")
        db.add(short)
        await db.flush()
        shot = Shot(project_id=short.id, shot_no=1)
        db.add(shot)
        await db.commit()
        try:
            link = dict(**c.ids, action="bind_short", request_id="short", expected_revision=3,
                        short_project_id=short.id, shot_id=shot.id, shot_version=shot.version)
            await c.send(link, 404)
            short.user_id = c.owner
            await db.commit()
            await c.send({**link, "shot_version": 99}, 409)
            result = await c.send(link)
            assert result["bindings"][1]["target"]["shot_id"] == shot.id
            assert result["bindings"][1]["canonical_sheet"]["sha256"] == c.lock["sha256"]
            shot.version += 1
            await db.commit()
            await c.store(doc)
            reopened = (await c.client.get(c.path, headers=c.hdr(c.owner))).json()
            # 一般保存与镜头自身版本递增都不是身份改版（KNIFE 04）
            assert not any(b["stale"] for b in reopened["bindings"])
            await c.send({**c.propose, "look_id": c.ids["look_id"], "request_id": "r2",
                          "expected_revision": 4})
            latest = await c.send({**c.lock, "look_revision": 2, "request_id": "l2", "expected_revision": 5})
            assert all(b["stale"] for b in latest["bindings"])
        finally:
            await db.execute(delete(Shot).where(Shot.id == shot.id))
            await db.execute(delete(Project).where(Project.id == short.id))
            await db.execute(delete(Template).where(Template.id == tpl.id))
            await db.commit()


async def test_team_lease_and_revocation(ctx):
    from app.models_teams import Team, TeamMember
    from app.models_team_locks import TeamEditLock
    from app.services.teams.edit_locks import acquire_lock

    c = ctx
    async with c.factory() as db:
        team = Team(owner_user_id=c.owner, name="identity")
        db.add(team)
        await db.flush()
        member = TeamMember(team_id=team.id, user_id=c.owner, role="owner")
        db.add(member)
        project = await db.get(DramaProject, c.pid)
        project.team_id = team.id
        await db.commit()
        try:
            await c.send(c.propose, 428)
            lease = await acquire_lock(db, team.id, c.owner, c.pid, "asset", c.aid, "editor")
            headers = {**c.hdr(c.owner), "X-Edit-Session": "editor",
                       "X-Edit-Token": lease["token"], "X-Edit-Version": str(lease["version"] + 1)}
            assert (await c.client.post(c.path, headers=headers, json=c.propose)).status_code == 409
            headers["X-Edit-Version"] = str(lease["version"])
            assert (await c.client.post(c.path, headers=headers, json=c.propose)).status_code == 200
            member.active = False
            await db.commit()
            assert (await c.client.get(c.path, headers=headers)).status_code == 404
            assert (await c.client.post(c.path, headers=headers, json=c.propose)).status_code == 404
        finally:
            project.team_id = None
            await db.execute(delete(TeamEditLock).where(TeamEditLock.team_id == team.id))
            await db.delete(member)
            await db.flush()
            await db.delete(team)
            await db.commit()


async def test_forged_metadata_and_bad_sheet(ctx):
    c = ctx
    async with c.factory() as db:
        asset = await db.get(DramaAsset, c.aid)
        asset.params = {IDENTITY_KEY: {"status": "LOCKED"}}
        with pytest.raises(HTTPException):
            await db.commit()
        await db.rollback()
    c.file.write_bytes(b"not an image")
    await c.send(c.propose, 422)
    Image.new("RGB", (20, 90)).save(c.file)
    await c.send(c.propose, 422)
    assert (await c.client.get(c.path, headers=c.hdr(c.owner))).json()["revision"] == 0


async def test_legacy_json_and_transaction_rollback(ctx):
    from app.services.drama.character_identity import Propose, write_identity

    c = ctx
    async with c.factory() as db:
        value = "CAST(:raw AS JSON)" if db.get_bind().dialect.name == "postgresql" else ":raw"
        await db.execute(text(f"UPDATE drama_assets SET params={value} WHERE id=:id"),
                         {"raw": '{"z":  2, "a":1}', "id": c.aid})
        await db.commit()
        user = await db.get(User, c.owner)
        await write_identity(db, user, c.aid, Propose(**c.propose))
        await db.rollback()
        assert (await db.get(DramaAsset, c.aid)).params == {"a": 1, "z": 2}
        assert SHEET_KEY not in (await db.get(DramaAsset, c.img)).params
    await proposed(c)
    async with c.factory() as db:
        row = await db.get(DramaAsset, c.aid)
        assert row.params["z"] == 2 and row.params["a"] == 1


async def test_no_shared_sheet_or_implicit_character_mapping(ctx):
    c = ctx
    await proposed(c)
    await c.send({**c.lock, "character_id": uuid4().hex}, 409)
    await c.send(c.lock)
    async with c.factory() as db:
        second = DramaAsset(project_id=c.pid, type="character", name="A")
        db.add(second)
        await db.commit()
        second_path = f"/api/drama/assets/{second.id}/identity"
        response = await c.client.post(second_path, headers=c.hdr(c.owner), json=c.propose)
        assert response.status_code == 409
        assert (await c.client.get(second_path, headers=c.hdr(c.owner))).json()["status"] == "NOT_CONFIGURED"
    doc, version = await c.load()
    doc["nodes"].append({"id": "mismatch", "type": "character", "data": {"assetId": second.id}})
    await c.store(doc)
    await c.send(dict(**c.ids, action="bind_canvas", request_id="wrong", expected_revision=2,
                      node_id="mismatch", document_version=version+1), 409)
