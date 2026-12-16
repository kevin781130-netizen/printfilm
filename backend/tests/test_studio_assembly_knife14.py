"""KNIFE-14 studio assembly tests: pin verification, deterministic plans, delegation.

Contract/plan PASS is asserted here; real ffmpeg rendering is NOT_RUN by
design (no ffmpeg binary is invoked - delegation is tested with injected
fakes and the pure ShotMedia/ComposeOptions mapping builder).
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
import pytest_asyncio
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
from app.models_timeline_v3 import TimelinePin
from app.services import studio_assembly as sa
from app.services import timeline_v3 as tl


@pytest_asyncio.fixture
async def env(tmp_path):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{(tmp_path / 'knife14.db').as_posix()}", future=True
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    async with factory() as db:
        owner = User(email="knife14-owner@example.com", hashed_password="x", role="user")
        other = User(email="knife14-other@example.com", hashed_password="x", role="user")
        db.add_all([owner, other])
        await db.flush()
        proj = DramaProject(user_id=owner.id, title="Assembly Project")
        proj2 = DramaProject(user_id=other.id, title="Other Project")
        db.add_all([proj, proj2])
        await db.commit()
        data = SimpleNamespace(factory=factory, owner_id=owner.id, other_id=other.id,
                               pid=proj.id, other_pid=proj2.id, tmp=tmp_path)
    yield data
    await engine.dispose()


async def _ver(db, pid, name) -> int:
    cut = await tl.get_timeline_cut(db, pid, name)
    assert cut is not None
    return int(cut.version)


async def _add(db, pid, cut, **over):
    body = dict(track_kind="video", track_index=1, shot_ref="shot-01", source_version="shot-v1",
                source_in_ms=0, source_out_ms=4000, timeline_start_ms=0)
    body.update(over)
    return await tl.create_timeline_clip(
        db, pid, cut, expected_version=await _ver(db, pid, cut), **body
    )


async def _seed_pin(db, env, cut_name="rough_cut"):
    """Happy-path cut: V1x2 + V2 overlay + audio + music + subtitle + 1 disabled."""
    await tl.create_timeline_cut(db, env.pid, name=cut_name, title="粗剪")
    await db.commit()
    await _add(db, env.pid, cut_name, shot_ref="shot-01", source_version="shot-v2",
               media_ref="media://shot1.mp4")
    await _add(db, env.pid, cut_name, shot_ref="shot-02", source_in_ms=1000, source_out_ms=3000,
               timeline_start_ms=4000, media_ref="media://shot2.mp4", transition="fade",
               transition_duration_ms=400)
    await _add(db, env.pid, cut_name, shot_ref="shot-03", track_index=2, source_out_ms=2000,
               timeline_start_ms=1000, media_ref="media://overlay.mp4")
    await _add(db, env.pid, cut_name, track_kind="audio", shot_ref="", media_ref="media://voice1.wav",
               properties={"gain_db": -3})
    await _add(db, env.pid, cut_name, track_kind="music", shot_ref="", media_ref="media://bgm.mp3",
               source_out_ms=6000, properties={"volume": 0.18})
    await _add(db, env.pid, cut_name, track_kind="subtitle", shot_ref="", clip_ref="sub-1",
               source_out_ms=2000, timeline_start_ms=4000, properties={"text": "回家了"})
    await _add(db, env.pid, cut_name, shot_ref="shot-99", media_ref="media://parked.mp4", enabled=False)
    await db.commit()
    pin = await tl.pin_timeline_cut(db, env.pid, cut_name, expected_version=await _ver(db, env.pid, cut_name))
    await db.commit()
    return pin.id, pin.digest


# --- Plan construction -----------------------------------------------------------

async def test_plan_from_pin_happy_path_all_tracks(env):
    async with env.factory() as db:
        pin_id, pin_digest = await _seed_pin(db, env)
        plan = await sa.StudioAssemblyService().plan_for_pin(db, env.pid, pin_id)

        assert len(plan.digest) == 64
        content = plan.to_dict()
        assert content["domain"] == "studio" and content["pin_id"] == pin_id
        assert content["pin_digest"] == pin_digest and content["cut_name"] == "rough_cut"
        assert content["counts"] == {"video": 3, "audio": 1, "music": 1, "subtitle": 1, "skipped_disabled": 1}
        assert [s["shot_ref"] for s in content["video_segments"]] == ["shot-01", "shot-03", "shot-02"]
        shot2 = content["video_segments"][2]
        assert shot2["source_in_ms"] == 1000 and shot2["source_out_ms"] == 3000
        assert shot2["duration_ms"] == 2000 and shot2["timeline_end_ms"] == 6000
        assert shot2["transition"] == "fade" and shot2["transition_duration_ms"] == 400
        assert content["audio_segments"][0]["properties"] == {"gain_db": -3}
        assert content["music_segments"][0]["properties"]["volume"] == 0.18
        assert content["subtitle_segments"][0]["properties"]["text"] == "回家了"
        assert content["total_duration_ms"] == 6000
        assert content["media_refs"] == [
            "media://bgm.mp3", "media://overlay.mp4", "media://shot1.mp4",
            "media://shot2.mp4", "media://voice1.wav",
        ]  # disabled parked media excluded, refs sorted+unique
        assert sa.compute_plan_digest(content) == plan.digest


async def test_disabled_clips_skipped_and_reported(env):
    async with env.factory() as db:
        pin_id, _ = await _seed_pin(db, env)
        plan = await sa.StudioAssemblyService().plan_for_pin(db, env.pid, pin_id)
        skipped = plan.to_dict()["skipped_disabled"]
        assert skipped == [{
            "track_kind": "video", "track_index": 1, "media_ref": "media://parked.mp4",
            "shot_ref": "shot-99", "clip_ref": "", "timeline_start_ms": 0,
        }]
        assert all(s["shot_ref"] != "shot-99" for s in plan.video_segments)
        assert "media://parked.mp4" not in plan.media_refs


async def test_tampered_pin_fail_closed(env):
    async with env.factory() as db:
        pin_id, _ = await _seed_pin(db, env)
        plan_before = await sa.StudioAssemblyService().plan_for_pin(db, env.pid, pin_id)
        digest_before = plan_before.digest

    async with env.factory() as db:  # tamper with stored manifest after pinning
        row = await tl.get_timeline_pin(db, env.pid, pin_id)
        tampered = {**row.manifest, "clips": [dict(row.manifest["clips"][0],
                                                   source_out_ms=row.manifest["clips"][0]["source_out_ms"] + 1),
                                              *row.manifest["clips"][1:]]}
        row.manifest = tampered
        await db.commit()

    async with env.factory() as db:
        with pytest.raises(sa.AssemblyIntegrityError) as caught:
            await sa.StudioAssemblyService().plan_for_pin(db, env.pid, pin_id)
        assert caught.value.code == "ASSEMBLY_PIN_INTEGRITY_FAILED"
        row = await tl.get_timeline_pin(db, env.pid, pin_id)
        with pytest.raises(sa.AssemblyIntegrityError):
            sa.StudioAssemblyService().plan_from_pin_object(row)
        # The previously built plan is a detached value and stays intact.
        assert plan_before.digest == digest_before
        assert plan_before.video_segments[0]["source_out_ms"] == 4000


async def test_cross_project_pin_refused(env):
    async with env.factory() as db:
        pin_id, _ = await _seed_pin(db, env)
        with pytest.raises(sa.AssemblyPinNotFoundError) as caught:
            await sa.StudioAssemblyService().plan_for_pin(db, env.other_pid, pin_id)
        assert caught.value.code == "ASSEMBLY_PIN_NOT_FOUND"  # no existence leak across projects

        pin = await tl.get_timeline_pin(db, env.pid, pin_id)
        with pytest.raises(sa.AssemblyPinNotFoundError):
            sa.StudioAssemblyService().plan_from_pin_object(pin, expected_project_id=env.other_pid)
        with pytest.raises(sa.AssemblyPinNotFoundError):
            await sa.StudioAssemblyService().plan_for_pin(db, env.pid, 999999)
        with pytest.raises(sa.AssemblyPlanValidationError):
            await sa.StudioAssemblyService().plan_for_pin(db, env.pid, pin_id, domain="youtube")


async def test_deterministic_digest_and_later_edits_do_not_drift_plan(env):
    async with env.factory() as db:
        pin_id, _ = await _seed_pin(db, env)
        svc = sa.StudioAssemblyService()
        plan1 = await svc.plan_for_pin(db, env.pid, pin_id)
        plan2 = await svc.plan_for_pin(db, env.pid, pin_id)
        assert plan1.digest == plan2.digest and plan1.to_dict() == plan2.to_dict()

        drama_plan = await svc.plan_for_pin(db, env.pid, pin_id, domain="drama")
        assert drama_plan.digest != plan1.digest  # domain is part of the tagged plan identity

        # Edit the live cut after pinning: trim shot-01 shorter (still no overlap).
        clips = await tl.list_timeline_clips(db, env.pid, "rough_cut", track_kind="video")
        first = next(c for c in clips if c.shot_ref == "shot-01")
        first_id = first.id
        await tl.update_timeline_clip(db, env.pid, "rough_cut", first_id,
                                      expected_version=await _ver(db, env.pid, "rough_cut"),
                                      source_out_ms=3500, source_version="shot-v9")
        await db.commit()

        async with env.factory() as db2:  # fresh session: plan from the same pin is unchanged
            plan3 = await svc.plan_for_pin(db2, env.pid, pin_id)
            assert plan3.digest == plan1.digest
            assert plan3.video_segments == plan1.video_segments
            assert plan3.video_segments[0]["source_version"] == "shot-v2"  # pinned revision, not shot-v9


async def test_no_enabled_video_rejected(env):
    async with env.factory() as db:
        await tl.create_timeline_cut(db, env.pid, name="audio_only", title="純音訊")
        await db.commit()
        await _add(db, env.pid, "audio_only", track_kind="audio", shot_ref="",
                   media_ref="media://voice.wav")
        await db.commit()
        pin = await tl.pin_timeline_cut(db, env.pid, "audio_only",
                                        expected_version=await _ver(db, env.pid, "audio_only"))
        await db.commit()
        with pytest.raises(sa.AssemblyPlanValidationError):
            await sa.StudioAssemblyService().plan_for_pin(db, env.pid, pin.id)


def _forged_pin(manifest_clips, *, pid):
    manifest = {
        "schema_version": 1, "project_id": pid, "cut_name": "rough_cut",
        "cut_version": 1, "clip_count": len(manifest_clips), "clips": manifest_clips,
    }
    return TimelinePin(
        project_id=pid, cut_id=999999, cut_name="rough_cut", cut_version=1,
        manifest=manifest, digest=sa.timeline_service.compute_pin_digest(manifest),
    )


def _clip_dict(**over):
    body = dict(track_kind="video", track_index=1, media_ref="media://a.mp4", shot_ref="shot-1",
                clip_ref="", source_version="", source_in_ms=0, source_out_ms=4000,
                timeline_start_ms=0, transition="cut", transition_duration_ms=0,
                label="", enabled=True, properties={})
    body.update(over)
    return body


async def test_forged_manifest_overlap_rejected_despite_valid_digest(env):
    forged = _forged_pin(
        [_clip_dict(), _clip_dict(shot_ref="shot-2", media_ref="media://b.mp4", timeline_start_ms=2000)],
        pid=env.pid,
    )
    assert sa.timeline_service.verify_timeline_pin(forged) is True  # digest valid, content still refused
    with pytest.raises(sa.AssemblyPlanValidationError):
        sa.StudioAssemblyService().plan_from_pin_object(forged)


# --- Delegation -----------------------------------------------------------------------

async def test_execute_plan_with_injected_executor(env):
    async with env.factory() as db:
        pin_id, _ = await _seed_pin(db, env)
        plan = await sa.StudioAssemblyService().plan_for_pin(db, env.pid, pin_id)

    seen = []

    def fake_executor(p):
        seen.append(p)
        return "rendered-by-fake"

    result = await sa.StudioAssemblyService().execute_plan(plan, executor=fake_executor)
    assert result == "rendered-by-fake" and seen[0].digest == plan.digest

    async def async_executor(p):  # constructor-injected async executor also works
        return f"async:{p.domain}"

    result2 = await sa.StudioAssemblyService(executor=async_executor).execute_plan(plan)
    assert result2 == "async:studio"


async def test_drama_domain_fails_closed_without_pin_aware_executor(env):
    async with env.factory() as db:
        pin_id, _ = await _seed_pin(db, env)
        plan = await sa.StudioAssemblyService().plan_for_pin(db, env.pid, pin_id, domain="drama")

    with pytest.raises(sa.AssemblyExecutionUnavailableError) as caught:
        await sa.StudioAssemblyService().execute_plan(plan)
    assert caught.value.code == "ASSEMBLY_EXECUTION_UNAVAILABLE"

    result = await sa.StudioAssemblyService().execute_plan(plan, executor=lambda p: "drama-ok")
    assert result == "drama-ok"


async def _studio_representable_pin(db, env):
    await tl.create_timeline_cut(db, env.pid, name="studio_cut", title="Studio Cut")
    await db.commit()
    await _add(db, env.pid, "studio_cut", shot_ref="shot-1", media_ref="media://v1.mp4")
    await _add(db, env.pid, "studio_cut", shot_ref="shot-2", source_out_ms=2000,
               timeline_start_ms=4000, media_ref="media://v2.mp4")
    await _add(db, env.pid, "studio_cut", track_kind="audio", shot_ref="", media_ref="media://a1.wav")
    await _add(db, env.pid, "studio_cut", track_kind="music", shot_ref="", media_ref="media://bgm.mp3",
               source_out_ms=6000, properties={"volume": 0.15})
    await _add(db, env.pid, "studio_cut", track_kind="subtitle", shot_ref="", clip_ref="sub-9",
               source_out_ms=2000, timeline_start_ms=4000, properties={"text": "尾聲字幕"})
    await db.commit()
    return await tl.pin_timeline_cut(db, env.pid, "studio_cut",
                                     expected_version=await _ver(db, env.pid, "studio_cut"))


async def test_ffmpeg_compose_request_mapping_without_invoking_ffmpeg(env):
    """Mapping PASS only; real ffmpeg rendering is NOT_RUN in this suite."""
    async with env.factory() as db:
        pin = await _studio_representable_pin(db, env)
        pin_id = pin.id
        await db.commit()
        plan = await sa.StudioAssemblyService().plan_for_pin(db, env.pid, pin_id)

    files = {}
    for ref in ("media://v1.mp4", "media://v2.mp4", "media://a1.wav", "media://bgm.mp3"):
        path = env.tmp / ref.split("://", 1)[1]
        path.write_bytes(b"fake-media")
        files[ref] = path
    shots, opts = sa.StudioAssemblyService().build_ffmpeg_compose_request(plan, files.get)

    assert [s.shot_no for s in shots] == [1, 2]
    assert [s.duration for s in shots] == [4.0, 2.0]
    assert shots[0].video_path == files["media://v1.mp4"]
    assert shots[0].audio_path == files["media://a1.wav"] and shots[1].audio_path is None
    assert shots[0].narration == "" and shots[0].overlay_title == ""
    assert shots[1].overlay_subtitle == "尾聲字幕"
    assert isinstance(opts.bgm_path, Path) and opts.bgm_path == files["media://bgm.mp3"]
    assert opts.bgm_volume == 0.15


async def test_ffmpeg_adapter_refuses_unrepresentable_plans(env):
    async with env.factory() as db:
        pin_id, _ = await _seed_pin(db, env)  # has V2 overlay + video in-point 1000
        plan = await sa.StudioAssemblyService().plan_for_pin(db, env.pid, pin_id)
    svc = sa.StudioAssemblyService()
    with pytest.raises(sa.AssemblyExecutionUnavailableError):
        svc.build_ffmpeg_compose_request(plan, lambda ref: env.tmp / "x.mp4")

    async with env.factory() as db:  # gap in the video timeline
        await tl.create_timeline_cut(db, env.pid, name="gap_cut", title="有間隙")
        await db.commit()
        await _add(db, env.pid, "gap_cut", shot_ref="g1", media_ref="media://g1.mp4")
        await _add(db, env.pid, "gap_cut", shot_ref="g2", source_out_ms=2000,
                   timeline_start_ms=5000, media_ref="media://g2.mp4")
        await db.commit()
        pin = await tl.pin_timeline_cut(db, env.pid, "gap_cut",
                                        expected_version=await _ver(db, env.pid, "gap_cut"))
        await db.commit()
        gap_plan = await svc.plan_for_pin(db, env.pid, pin.id)

    def resolver(ref):  # unresolved media must also fail closed
        return None

    with pytest.raises(sa.AssemblyExecutionUnavailableError):
        svc.build_ffmpeg_compose_request(gap_plan, resolver)
