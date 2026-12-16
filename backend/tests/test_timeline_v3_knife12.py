"""KNIFE-12 timeline tests: named cuts, multi-track non-destructive clips, export pinning.

Service-level (no HTTP/UI layer in this knife). Covers multi-track CRUD,
cut copy/branch, revision conflicts, in/out + same-track overlap validation,
and pin immutability / SHA-256 stability + tamper detection. Existing
compose entry points are not exercised: KNIFE-14 assembly will consume pins.
"""
from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

import pytest
import pytest_asyncio
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.models_agent  # noqa: F401  (full model set so create_all sees every FK target)
import app.models_agent_mcp  # noqa: F401
import app.models_creation  # noqa: F401
import app.models_engines  # noqa: F401
import app.models_printfilm_studio  # noqa: F401
import app.models_settings  # noqa: F401
import app.models_tasks  # noqa: F401
import app.models_team_billing  # noqa: F401
import app.models_team_locks  # noqa: F401
import app.models_teams  # noqa: F401
import app.models_timeline_v3  # noqa: F401
from app.database import Base
from app.models import User
from app.models_drama import DramaProject
from app.models_timeline_v3 import TimelineClip
from app.services import timeline_v3 as tl


@pytest_asyncio.fixture
async def env(tmp_path):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{(tmp_path / 'knife12.db').as_posix()}", future=True
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    async with factory() as db:
        owner = User(email="knife12-owner@example.com", hashed_password="x", role="user")
        other = User(email="knife12-other@example.com", hashed_password="x", role="user")
        db.add_all([owner, other])
        await db.flush()
        proj = DramaProject(user_id=owner.id, title="Timeline Project")
        proj2 = DramaProject(user_id=other.id, title="Other Project")
        db.add_all([proj, proj2])
        await db.commit()
        data = SimpleNamespace(factory=factory, owner_id=owner.id, other_id=other.id,
                               pid=proj.id, other_pid=proj2.id)
    yield data
    await engine.dispose()


async def _ver(db, pid, name="rough_cut") -> int:
    cut = await tl.get_timeline_cut(db, pid, name)
    assert cut is not None
    return int(cut.version)


async def _cut(db, pid, name="rough_cut", **over):
    body = dict(name=name, title="粗剪")
    body.update(over)
    return await tl.create_timeline_cut(db, pid, **body)


async def _clip(db, pid, ver, cut="rough_cut", **over):
    body = dict(
        track_kind="video", track_index=1, shot_ref="shot-01", source_version="shot-v3",
        source_in_ms=0, source_out_ms=4000, timeline_start_ms=0,
    )
    body.update(over)
    return await tl.create_timeline_clip(db, pid, cut, expected_version=ver, **body)


# --- Named cuts ---------------------------------------------------------------

async def test_cut_create_get_list_duplicate_and_validation(env):
    async with env.factory() as db:
        await _cut(db, env.pid)
        await _cut(db, env.pid, name="directors_cut", title="導演版")
        await db.commit()
        assert [c.name for c in await tl.list_timeline_cuts(db, env.pid)] == ["directors_cut", "rough_cut"]
        assert (await tl.get_timeline_cut(db, env.pid, "rough_cut")).version == 1
        assert await tl.get_timeline_cut(db, env.pid, "missing_cut") is None

        with pytest.raises(tl.TimelineDuplicateError):
            await _cut(db, env.pid)
        await db.rollback()
        for bad in ("RoughCut", "rough cut", "1cut", "", "x" * 65):
            with pytest.raises(tl.TimelineValidationError):
                await _cut(db, env.pid, name=bad)
            await db.rollback()
        with pytest.raises(tl.TimelineNotFoundError):
            await _cut(db, 999999, name="ghost_cut")
        await db.rollback()


async def test_cut_update_optimistic_lock(env):
    async with env.factory() as db:
        await _cut(db, env.pid)
        await db.commit()
        updated = await tl.update_timeline_cut(
            db, env.pid, "rough_cut", expected_version=1, title="粗剪 v2", description="加字幕前版本"
        )
        await db.commit()
        assert updated.version == 2 and updated.title == "粗剪 v2" and updated.name == "rough_cut"

        with pytest.raises(tl.TimelineVersionConflictError) as caught:
            await tl.update_timeline_cut(db, env.pid, "rough_cut", expected_version=1, title="stale")
        assert caught.value.expected_version == 1 and caught.value.current_version == 2
        assert caught.value.code == "TIMELINE_VERSION_CONFLICT"
        await db.rollback()
        with pytest.raises(tl.TimelineNotFoundError):
            await tl.update_timeline_cut(db, env.pid, "missing_cut", expected_version=1, title="x")
        await db.rollback()


# --- Multi-track clips ----------------------------------------------------------

async def test_multitrack_clip_create_and_list_filters(env):
    async with env.factory() as db:
        await _cut(db, env.pid)
        await db.commit()
        c1 = await _clip(db, env.pid, 1)  # video:1 [0,4000)
        c2 = await _clip(db, env.pid, 2, shot_ref="shot-02", source_in_ms=1000, source_out_ms=3000,
                         timeline_start_ms=4000)  # touching c1 end == start: allowed
        await _clip(db, env.pid, 3, track_kind="audio", media_ref="asset://voice/line1.wav",
                    shot_ref="", source_in_ms=0, source_out_ms=4000, timeline_start_ms=0)
        await _clip(db, env.pid, 4, track_kind="music", media_ref="asset://bgm/theme.mp3",
                    shot_ref="", timeline_start_ms=0)
        sub = await _clip(db, env.pid, 5, track_kind="subtitle", clip_ref="sub-001", shot_ref="",
                          timeline_start_ms=4000, properties={"text": "我們回家吧", "style": "large"})
        await db.commit()

        assert await _ver(db, env.pid) == 6  # every clip mutation bumped the cut revision
        assert c1.duration_ms == 4000 and c1.timeline_end_ms == 4000
        assert c2.duration_ms == 2000 and c2.timeline_end_ms == 6000

        all_clips = await tl.list_timeline_clips(db, env.pid, "rough_cut")
        assert len(all_clips) == 5
        videos = await tl.list_timeline_clips(db, env.pid, "rough_cut", track_kind="video")
        assert [c.timeline_start_ms for c in videos] == [0, 4000]
        subs = await tl.list_timeline_clips(db, env.pid, "rough_cut", track_kind="subtitle", track_index=1)
        assert len(subs) == 1 and subs[0].id == sub.id and subs[0].properties["text"] == "我們回家吧"
        assert (await tl.get_timeline_clip(db, env.pid, "rough_cut", c1.id)).shot_ref == "shot-01"
        with pytest.raises(tl.TimelineNotFoundError):
            await tl.list_timeline_clips(db, env.pid, "missing_cut")
        await db.rollback()


async def test_clip_in_out_and_identity_validation(env):
    async with env.factory() as db:
        await _cut(db, env.pid)
        await db.commit()
        bad_calls = [
            dict(source_in_ms=4000, source_out_ms=4000),          # empty range
            dict(source_in_ms=5000, source_out_ms=4000),          # reversed range
            dict(source_in_ms=-1),                                # negative in
            dict(timeline_start_ms=-1),                           # negative placement
            dict(media_ref="", shot_ref="", clip_ref=""),         # no source identity
            dict(track_kind="text"),                              # unknown track kind
            dict(track_index=0),                                  # track index is 1-based
            dict(source_in_ms=True),                              # bool is not an int here
            dict(transition_duration_ms=4001),                    # longer than the clip
            dict(transition="cut", transition_duration_ms=500),   # hard cut has no duration
            dict(properties=["not-a-dict"]),                      # properties must be an object
            dict(properties={"bad": object()}),                   # not JSON-serializable
        ]
        for over in bad_calls:
            with pytest.raises(tl.TimelineValidationError):
                await _clip(db, env.pid, 1, **over)
            await db.rollback()
        assert await _ver(db, env.pid) == 1  # rejected writes never bump the revision

        ok = await _clip(db, env.pid, 1, transition="fade", transition_duration_ms=600)
        await db.commit()
        assert ok.transition == "fade" and ok.transition_duration_ms == 600
        with pytest.raises(tl.TimelineValidationError):  # malformed expected_version fails first
            await _clip(db, env.pid, True, timeline_start_ms=4000)
        await db.rollback()


async def test_overlap_same_track_blocked_touching_and_other_tracks_ok(env):
    async with env.factory() as db:
        await _cut(db, env.pid)
        await db.commit()
        await _clip(db, env.pid, 1)  # video:1 [0,4000)
        await db.commit()

        with pytest.raises(tl.TimelineOverlapError) as caught:
            await _clip(db, env.pid, 2, shot_ref="shot-X", timeline_start_ms=2000)
        assert caught.value.code == "TIMELINE_OVERLAP_CONFLICT"
        await db.rollback()
        assert await _ver(db, env.pid) == 2

        await _clip(db, env.pid, 2, shot_ref="shot-02", timeline_start_ms=4000)  # touching is fine
        await _clip(db, env.pid, 3, shot_ref="shot-03", track_index=2, timeline_start_ms=0)  # V2 may overlay
        await _clip(db, env.pid, 4, track_kind="audio", media_ref="asset://a.wav", shot_ref="",
                    timeline_start_ms=0)  # audio bed under video is fine
        parked = await _clip(db, env.pid, 5, shot_ref="shot-parked", timeline_start_ms=0,
                             enabled=False)  # disabled alternatives may overlap
        await db.commit()

        with pytest.raises(tl.TimelineOverlapError):  # enabling it would collide with shot-01
            await tl.update_timeline_clip(
                db, env.pid, "rough_cut", parked.id, expected_version=6, enabled=True
            )
        await db.rollback()
        assert await _ver(db, env.pid) == 6


async def test_clip_update_partial_and_conflict(env):
    async with env.factory() as db:
        await _cut(db, env.pid)
        await _cut(db, env.pid, name="directors_cut")
        await db.commit()
        c1 = await _clip(db, env.pid, 1)
        c2 = await _clip(db, env.pid, 2, shot_ref="shot-02", timeline_start_ms=4000)
        other = await _clip(db, env.pid, 1, cut="directors_cut", shot_ref="shot-other")
        await db.commit()
        c1_id, c2_id, other_id = c1.id, c2.id, other.id  # capture ints: rollback expires ORM state

        updated = await tl.update_timeline_clip(
            db, env.pid, "rough_cut", c2_id, expected_version=3,
            source_out_ms=6000, label="第二鏡結尾", transition="dissolve", transition_duration_ms=500,
        )
        await db.commit()
        assert updated.source_out_ms == 6000 and updated.source_in_ms == 0  # partial: in-point preserved
        assert updated.shot_ref == "shot-02" and updated.timeline_start_ms == 4000
        assert await _ver(db, env.pid) == 4

        with pytest.raises(tl.TimelineVersionConflictError):
            await tl.update_timeline_clip(db, env.pid, "rough_cut", c2_id, expected_version=3, label="stale")
        await db.rollback()
        with pytest.raises(tl.TimelineNotFoundError):  # clip belongs to directors_cut, not rough_cut
            await tl.update_timeline_clip(db, env.pid, "rough_cut", other_id,
                                          expected_version=4, label="wrong cut")
        await db.rollback()
        with pytest.raises(tl.TimelineOverlapError):  # moving c1 onto c2's window is rejected
            await tl.update_timeline_clip(db, env.pid, "rough_cut", c1_id,
                                          expected_version=4, timeline_start_ms=4000)
        await db.rollback()
        assert await _ver(db, env.pid) == 4  # conflicts never bumped the revision


async def test_clip_delete_bumps_version_and_frees_interval(env):
    async with env.factory() as db:
        await _cut(db, env.pid)
        await db.commit()
        c1 = await _clip(db, env.pid, 1)
        await db.commit()
        c1_id = c1.id  # capture before rollback expires ORM state
        with pytest.raises(tl.TimelineVersionConflictError):
            await tl.delete_timeline_clip(db, env.pid, "rough_cut", c1_id, expected_version=1)
        await db.rollback()
        assert await tl.delete_timeline_clip(db, env.pid, "rough_cut", c1_id, expected_version=2) is True
        await db.commit()
        assert await _ver(db, env.pid) == 3
        assert await tl.get_timeline_clip(db, env.pid, "rough_cut", c1_id) is None
        await _clip(db, env.pid, 3, shot_ref="shot-replacement")  # freed interval is reusable
        await db.commit()
        with pytest.raises(tl.TimelineNotFoundError):  # SQLite may reuse the deleted rowid; use a never-seen id
            await tl.delete_timeline_clip(db, env.pid, "rough_cut", 999999, expected_version=4)
        await db.rollback()


# --- Copy / branch ---------------------------------------------------------------

async def test_copy_cut_branch(env):
    async with env.factory() as db:
        await _cut(db, env.pid)
        await db.commit()
        await _clip(db, env.pid, 1)
        await _clip(db, env.pid, 2, track_kind="subtitle", clip_ref="sub-1", shot_ref="",
                    timeline_start_ms=0, properties={"text": "字幕"})
        await db.commit()

        with pytest.raises(tl.TimelineVersionConflictError):
            await tl.copy_timeline_cut(db, env.pid, source_name="rough_cut", new_name="directors_cut",
                                       expected_source_version=1)
        await db.rollback()

        branch = await tl.copy_timeline_cut(
            db, env.pid, source_name="rough_cut", new_name="directors_cut",
            new_title="導演版", expected_source_version=3,
        )
        await db.commit()
        assert branch.version == 1 and branch.title == "導演版"
        assert await _ver(db, env.pid, "rough_cut") == 3  # source revision untouched by branching

        copied = await tl.list_timeline_clips(db, env.pid, "directors_cut")
        originals = await tl.list_timeline_clips(db, env.pid, "rough_cut")
        assert len(copied) == 2
        assert {c.id for c in copied}.isdisjoint({c.id for c in originals})
        by_kind = {c.track_kind: c for c in copied}
        assert by_kind["subtitle"].properties == {"text": "字幕"}
        assert by_kind["video"].source_version == "shot-v3"

        with pytest.raises(tl.TimelineDuplicateError):
            await tl.copy_timeline_cut(db, env.pid, source_name="rough_cut", new_name="directors_cut")
        await db.rollback()
        with pytest.raises(tl.TimelineNotFoundError):
            await tl.copy_timeline_cut(db, env.pid, source_name="missing_cut", new_name="x_cut")
        await db.rollback()


# --- Export pinning ---------------------------------------------------------------

async def _seed_pinnable(db, env):
    await _cut(db, env.pid)
    await db.commit()
    await _clip(db, env.pid, 1)
    await _clip(db, env.pid, 2, shot_ref="shot-02", source_in_ms=1000, source_out_ms=3000,
                timeline_start_ms=4000, transition="fade", transition_duration_ms=400,
                source_version="shot-v1")
    await _clip(db, env.pid, 3, track_kind="music", media_ref="asset://bgm/theme.mp3", shot_ref="",
                source_version="bgm-r7")
    await db.commit()
    return await _ver(db, env.pid)  # 4


async def test_pin_manifest_digest_stability_and_immutability(env):
    async with env.factory() as db:
        ver = await _seed_pinnable(db, env)
        pin = await tl.pin_timeline_cut(db, env.pid, "rough_cut", expected_version=ver, label="交付版")
        await db.commit()
        pin_id = pin.id  # capture before later rollback expires ORM state
        pin_digest = pin.digest

        assert pin.cut_version == ver and pin.cut_name == "rough_cut" and pin.label == "交付版"
        assert len(pin.digest) == 64 and all(ch in "0123456789abcdef" for ch in pin.digest)
        manifest = pin.manifest
        assert manifest["schema_version"] == 1 and manifest["clip_count"] == 3
        assert manifest["cut_version"] == ver
        by_shot = {c.get("shot_ref"): c for c in manifest["clips"]}
        assert by_shot["shot-02"]["source_in_ms"] == 1000 and by_shot["shot-02"]["source_out_ms"] == 3000
        assert by_shot["shot-02"]["source_version"] == "shot-v1"  # exact source revision locked
        assert by_shot["shot-02"]["transition"] == "fade"
        music = next(c for c in manifest["clips"] if c["track_kind"] == "music")
        assert music["media_ref"] == "asset://bgm/theme.mp3" and music["source_version"] == "bgm-r7"
        assert tl.verify_timeline_pin(pin) is True
        assert await tl.verify_timeline_pin_by_id(db, env.pid, pin.id) is True
        assert await _ver(db, env.pid) == ver  # pinning is not an edit

        again = await tl.pin_timeline_cut(db, env.pid, "rough_cut", expected_version=ver)
        await db.commit()
        assert again.digest == pin.digest and again.manifest == manifest  # re-pin is byte-stable

        with pytest.raises(tl.TimelineVersionConflictError):  # cannot pin an unspecified revision
            await tl.pin_timeline_cut(db, env.pid, "rough_cut", expected_version=ver - 1)
        await db.rollback()

        # Later editing must not drift the existing pin.
        clips = await tl.list_timeline_clips(db, env.pid, "rough_cut", track_kind="video")
        first_id = clips[0].id
        await tl.update_timeline_clip(db, env.pid, "rough_cut", first_id,
                                      expected_version=ver, source_out_ms=3500, source_version="shot-v9")
        await db.commit()
        async with env.factory() as db2:
            frozen = await tl.get_timeline_pin(db2, env.pid, pin_id)
            assert frozen.digest == pin_digest and frozen.manifest == manifest
            assert tl.verify_timeline_pin(frozen) is True
            new_ver = await _ver(db2, env.pid)
            repin = await tl.pin_timeline_cut(db2, env.pid, "rough_cut", expected_version=new_ver)
            await db2.commit()
            assert repin.cut_version == new_ver and repin.digest != pin_digest


async def test_pin_tamper_detection(env):
    async with env.factory() as db:
        ver = await _seed_pinnable(db, env)
        pin = await tl.pin_timeline_cut(db, env.pid, "rough_cut", expected_version=ver)
        await db.commit()
        original_manifest = deepcopy(pin.manifest)
        original_digest = pin.digest

    async with env.factory() as db:  # simulate stored-data tampering/corruption
        row = await tl.get_timeline_pin(db, env.pid, pin.id)
        tampered = deepcopy(row.manifest)
        tampered["clips"][0]["source_out_ms"] += 1
        row.manifest = tampered
        await db.commit()

    async with env.factory() as db:
        row = await tl.get_timeline_pin(db, env.pid, pin.id)
        assert tl.verify_timeline_pin(row) is False
        assert tl.compute_pin_digest(original_manifest) == original_digest


async def test_pinned_cut_cannot_be_deleted_unpinned_delete_cascades(env):
    async with env.factory() as db:
        ver = await _seed_pinnable(db, env)
        await tl.pin_timeline_cut(db, env.pid, "rough_cut", expected_version=ver)
        await _cut(db, env.pid, name="temp_cut")
        await db.commit()
        temp_clip = await _clip(db, env.pid, 1, cut="temp_cut")
        await db.commit()
        temp_clip_id = temp_clip.id

        with pytest.raises(tl.TimelineCutPinnedError) as caught:
            await tl.delete_timeline_cut(db, env.pid, "rough_cut", expected_version=ver)
        assert caught.value.code == "TIMELINE_CUT_PINNED"
        await db.rollback()

        assert await tl.delete_timeline_cut(db, env.pid, "temp_cut", expected_version=2) is True
        await db.commit()
        assert await tl.get_timeline_cut(db, env.pid, "temp_cut") is None
        remaining = await db.scalar(
            select(func.count()).select_from(TimelineClip).where(TimelineClip.id == temp_clip_id)
        )
        assert remaining == 0  # clips cascaded with the cut


# --- Cross-project isolation ----------------------------------------------------------

async def test_cross_project_isolation_and_pin_scope(env):
    async with env.factory() as db:
        await _cut(db, env.pid)
        await _cut(db, env.other_pid, title="外人版")
        await db.commit()
        mine = await _clip(db, env.pid, 1)
        await _clip(db, env.other_pid, 1, shot_ref="shot-foreign")
        await db.commit()
        pin = await tl.pin_timeline_cut(db, env.pid, "rough_cut", expected_version=2)
        await db.commit()

        assert [c.name for c in await tl.list_timeline_cuts(db, env.other_pid)] == ["rough_cut"]
        assert (await tl.get_timeline_cut(db, env.other_pid, "rough_cut")).title == "外人版"
        assert await tl.get_timeline_clip(db, env.other_pid, "rough_cut", mine.id) is None
        assert await tl.get_timeline_pin(db, env.other_pid, pin.id) is None
        with pytest.raises(tl.TimelineNotFoundError):
            await tl.verify_timeline_pin_by_id(db, env.other_pid, pin.id)
        await db.rollback()
        assert len(await tl.list_timeline_pins(db, env.pid, cut_name="rough_cut")) == 1
        assert len(await tl.list_timeline_pins(db, env.other_pid)) == 0
