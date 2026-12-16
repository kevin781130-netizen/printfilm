"""COMMERCIAL-SPRINT-3 tests: audio-driven script -> non-destructive timeline.

Service-level coverage of ``app.services.audio_driven_timeline``:

- millisecond timing engine (measured take wins, WPM estimate fallback for
  English / Chinese / mixed narration, ``min_duration_ms`` floor);
- zero-overlap multi-track layout (video / narration audio / subtitle /
  BGM) with optional scene gaps;
- scene transitions stored as non-destructive metadata;
- optional immutable export pin that satisfies
  ``timeline_v3.verify_timeline_pin``;
- input validation (bad scenes, bad options, bad transitions).

No HTTP/UI layer is exercised here, and no source media is touched: the
builder only records opaque references and millisecond ranges.
"""
from __future__ import annotations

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
from app.services import audio_driven_timeline as adt
from app.services import timeline_v3 as tl


@pytest_asyncio.fixture
async def env(tmp_path):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{(tmp_path / 'audio_timing.db').as_posix()}", future=True
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    async with factory() as db:
        owner = User(email="audio-timing-owner@example.com", hashed_password="x", role="user")
        db.add(owner)
        await db.flush()
        proj = DramaProject(user_id=owner.id, title="Audio Timing Project")
        db.add(proj)
        await db.commit()
        data = SimpleNamespace(factory=factory, owner_id=owner.id, pid=proj.id)
    yield data
    await engine.dispose()


def _scenes():
    """Three scenes: estimated English, estimated Chinese (floor), measured take."""
    return [
        adt.ScriptSceneInput(
            scene_index=0,
            narration_text="one two three four",
            visual_prompt="a lighthouse at dusk",
            video_asset_ref="asset://video/scene_000.mp4",
            audio_asset_ref="asset://audio/scene_000.wav",
            transition_type="fade",
            transition_ms=400,
        ),
        adt.ScriptSceneInput(
            scene_index=1,
            narration_text="一二三四",
            visual_prompt="a quiet street",
            video_asset_ref="asset://video/scene_001.mp4",
            audio_asset_ref="asset://audio/scene_001.wav",
            min_duration_ms=2000,
            transition_type="dissolve",
            transition_ms=300,
        ),
        adt.ScriptSceneInput(
            scene_index=2,
            narration_text="final line",
            visual_prompt="a sunrise over the sea",
            video_asset_ref="asset://video/scene_002.mp4",
            audio_asset_ref="asset://audio/scene_002.wav",
            measured_audio_ms=5000,
        ),
    ]


def _options(**over):
    body = dict(
        cut_name="audio_driven_cut",
        bgm_asset_ref="asset://bgm/theme.mp3",
        wpm_fallback=150.0,
        scene_gap_ms=0,
        auto_pin=False,
    )
    body.update(over)
    return adt.AudioDrivenBuildOptions(**body)


# --- Duration estimation (pure) ------------------------------------------------


def test_estimate_narration_duration_english_chinese_and_mixed():
    # English: 5 words at 150 wpm -> 5 * 60000 / 150 = 2000 ms
    assert adt.estimate_narration_duration_ms("one two three four five", 150.0) == 2000
    # Chinese: 5 characters at 150 wpm -> 5 * 60000 / (150 * 1.75) = 1142.857 -> 1143 ms
    assert adt.estimate_narration_duration_ms("一二三四五", 150.0) == 1143
    # Mixed: 2 CJK chars + 2 Latin words -> 457.142... + 800 = 1257.142... -> 1258 ms
    assert adt.estimate_narration_duration_ms("你好 hello world", 150.0) == 1258
    # Empty / punctuation-only narration has no estimated duration.
    assert adt.estimate_narration_duration_ms("", 150.0) == 0
    assert adt.estimate_narration_duration_ms("... !?", 150.0) == 0


def test_count_text_units_splits_cjk_and_latin():
    units = adt.count_text_units("你好 hello 世界 world")
    assert units.cjk_chars == 4
    assert units.latin_words == 2
    assert units.total == 6


def test_estimate_rejects_invalid_wpm():
    for bad in (0, -10, 1001, float("nan")):
        with pytest.raises(adt.AudioDrivenTimelineError):
            adt.estimate_narration_duration_ms("hello", bad)


# --- Pure layout planning -------------------------------------------------------


def test_plan_uses_measured_audio_then_estimate_then_floor():
    plan = adt.plan_audio_driven_layout(_scenes(), _options())
    layouts = {layout.scene_index: layout for layout in plan.scene_layouts}

    # scene 0: 4 English words @150wpm -> 1600 ms, estimated
    assert layouts[0].narration_duration_ms == 1600
    assert layouts[0].scene_duration_ms == 1600
    assert layouts[0].timing_source == "estimated_wpm"

    # scene 1: 4 CJK chars @150wpm -> 915 ms, but min_duration_ms=2000 wins
    assert layouts[1].narration_duration_ms == 915
    assert layouts[1].scene_duration_ms == 2000
    assert layouts[1].timing_source == "estimated_wpm"

    # scene 2: measured take wins over the estimate
    assert layouts[2].narration_duration_ms == 5000
    assert layouts[2].scene_duration_ms == 5000
    assert layouts[2].timing_source == "measured_audio"

    # sequential layout: 1600 + 2000 + 5000
    assert [layout.timeline_start_ms for layout in plan.scene_layouts] == [0, 1600, 3600]
    assert [layout.timeline_end_ms for layout in plan.scene_layouts] == [1600, 3600, 8600]
    assert plan.total_duration_ms == 8600


def test_plan_applies_scene_gap_between_scenes():
    plan = adt.plan_audio_driven_layout(_scenes(), _options(scene_gap_ms=250))
    assert [layout.timeline_start_ms for layout in plan.scene_layouts] == [0, 1850, 4100]
    assert plan.total_duration_ms == 9100  # 8600 + 2 gaps


def test_plan_sorts_by_scene_index_and_keeps_measured_precedence():
    scenes = list(reversed(_scenes()))
    plan = adt.plan_audio_driven_layout(scenes, _options())
    assert [layout.scene_index for layout in plan.scene_layouts] == [0, 1, 2]


# --- Build against the real timeline service ------------------------------------


async def test_build_creates_video_audio_subtitle_and_bgm_tracks(env):
    async with env.factory() as db:
        result = await adt.build_audio_driven_timeline(db, env.pid, _scenes(), _options())
        await db.commit()

        assert result.cut.name == "audio_driven_cut"
        assert result.pin is None
        assert result.total_duration_ms == 8600

        clips = await tl.list_timeline_clips(db, env.pid, "audio_driven_cut")
        by_kind = {}
        for clip in clips:
            by_kind.setdefault(clip.track_kind, []).append(clip)
        assert sorted(by_kind) == ["audio", "music", "subtitle", "video"]
        assert len(by_kind["video"]) == 3
        assert len(by_kind["audio"]) == 3
        assert len(by_kind["subtitle"]) == 3
        assert len(by_kind["music"]) == 1

        videos = sorted(by_kind["video"], key=lambda c: c.timeline_start_ms)
        assert [c.timeline_start_ms for c in videos] == [0, 1600, 3600]
        assert [c.timeline_end_ms for c in videos] == [1600, 3600, 8600]
        assert [c.duration_ms for c in videos] == [1600, 2000, 5000]
        # references are copied verbatim -> non-destructive
        assert videos[0].media_ref == "asset://video/scene_000.mp4"
        assert videos[0].clip_ref == "scene_000_video"
        assert videos[0].properties["visual_prompt"] == "a lighthouse at dusk"
        assert videos[0].properties["timing_source"] == "estimated_wpm"
        assert videos[2].properties["timing_source"] == "measured_audio"


async def test_build_has_no_overlap_on_any_track(env):
    async with env.factory() as db:
        await adt.build_audio_driven_timeline(db, env.pid, _scenes(), _options(scene_gap_ms=120))
        await db.commit()

        clips = await tl.list_timeline_clips(db, env.pid, "audio_driven_cut")
        by_track = {}
        for clip in clips:
            by_track.setdefault((clip.track_kind, clip.track_index), []).append(clip)
        for track, items in by_track.items():
            ordered = sorted(items, key=lambda c: c.timeline_start_ms)
            for previous, current in zip(ordered, ordered[1:]):
                assert previous.timeline_end_ms <= current.timeline_start_ms, (
                    f"overlap on {track}: {previous.timeline_end_ms} > {current.timeline_start_ms}"
                )


async def test_build_aligns_subtitle_to_narration_window(env):
    async with env.factory() as db:
        await adt.build_audio_driven_timeline(db, env.pid, _scenes(), _options())
        await db.commit()

        subtitles = await tl.list_timeline_clips(
            db, env.pid, "audio_driven_cut", track_kind="subtitle"
        )
        subtitles.sort(key=lambda c: c.timeline_start_ms)
        assert [c.timeline_start_ms for c in subtitles] == [0, 1600, 3600]
        # scene 1: narration is 915 ms inside a 2000 ms scene
        assert subtitles[1].duration_ms == 915
        assert subtitles[1].properties["text"] == "一二三四"
        assert subtitles[1].properties["scene_index"] == 1

        narration = await tl.list_timeline_clips(
            db, env.pid, "audio_driven_cut", track_kind="audio"
        )
        narration.sort(key=lambda c: c.timeline_start_ms)
        assert narration[1].timeline_start_ms == subtitles[1].timeline_start_ms
        assert narration[1].duration_ms == subtitles[1].duration_ms


async def test_build_bgm_spans_the_whole_timeline(env):
    async with env.factory() as db:
        result = await adt.build_audio_driven_timeline(db, env.pid, _scenes(), _options())
        await db.commit()

        music = await tl.list_timeline_clips(
            db, env.pid, "audio_driven_cut", track_kind="music"
        )
        assert len(music) == 1
        bgm = music[0]
        assert bgm.media_ref == "asset://bgm/theme.mp3"
        assert bgm.timeline_start_ms == 0
        assert bgm.timeline_end_ms == result.total_duration_ms == 8600
        assert bgm.source_in_ms == 0 and bgm.source_out_ms == 8600


async def test_build_without_bgm_has_no_music_track(env):
    async with env.factory() as db:
        await adt.build_audio_driven_timeline(db, env.pid, _scenes(), _options(bgm_asset_ref=""))
        await db.commit()
        assert await tl.list_timeline_clips(
            db, env.pid, "audio_driven_cut", track_kind="music"
        ) == []


async def test_build_records_scene_transitions_on_video_clips(env):
    async with env.factory() as db:
        await adt.build_audio_driven_timeline(db, env.pid, _scenes(), _options())
        await db.commit()

        videos = await tl.list_timeline_clips(
            db, env.pid, "audio_driven_cut", track_kind="video"
        )
        videos.sort(key=lambda c: c.timeline_start_ms)
        assert videos[0].transition == "fade" and videos[0].transition_duration_ms == 400
        assert videos[1].transition == "dissolve" and videos[1].transition_duration_ms == 300
        assert videos[2].transition == "cut" and videos[2].transition_duration_ms == 0
        assert videos[0].properties["transition_type"] == "fade"


async def test_build_auto_pin_creates_verifiable_timeline_pin(env):
    async with env.factory() as db:
        result = await adt.build_audio_driven_timeline(
            db, env.pid, _scenes(), _options(auto_pin=True)
        )
        await db.commit()

        assert result.pin is not None
        pin = result.pin
        assert pin.cut_name == "audio_driven_cut"
        assert pin.digest and len(pin.digest) == 64
        assert tl.verify_timeline_pin(pin) is True
        assert await tl.verify_timeline_pin_by_id(db, env.pid, pin.id) is True
        assert pin.manifest["clip_count"] == 10  # 3 video + 3 audio + 3 subtitle + 1 music
        assert pin.manifest["cut_version"] == pin.cut_version

        # pinning is not an edit: the cut revision stays where it was
        cut = await tl.get_timeline_cut(db, env.pid, "audio_driven_cut")
        assert cut.version == pin.cut_version


async def test_build_without_auto_pin_creates_no_pin(env):
    async with env.factory() as db:
        result = await adt.build_audio_driven_timeline(db, env.pid, _scenes(), _options())
        await db.commit()
        assert result.pin is None
        assert await tl.list_timeline_pins(db, env.pid, cut_name="audio_driven_cut") == []


async def test_build_rejects_duplicate_cut_name_without_touching_the_first_build(env):
    async with env.factory() as db:
        await adt.build_audio_driven_timeline(db, env.pid, _scenes(), _options())
        await db.commit()
        with pytest.raises(tl.TimelineDuplicateError):
            await adt.build_audio_driven_timeline(db, env.pid, _scenes(), _options())
        await db.rollback()

        clips = await tl.list_timeline_clips(db, env.pid, "audio_driven_cut")
        assert len(clips) == 10  # the failed build did not append anything


# --- Validation ------------------------------------------------------------------


async def test_build_rejects_invalid_scenes_and_options(env):
    async with env.factory() as db:
        with pytest.raises(adt.AudioDrivenTimelineError) as caught:
            await adt.build_audio_driven_timeline(db, env.pid, [], _options())
        assert caught.value.code == "AUDIO_DRIVEN_NO_SCENES"

        duplicate = [
            adt.ScriptSceneInput(scene_index=0, video_asset_ref="asset://video/a.mp4"),
            adt.ScriptSceneInput(scene_index=0, video_asset_ref="asset://video/b.mp4"),
        ]
        with pytest.raises(adt.AudioDrivenTimelineError) as caught:
            await adt.build_audio_driven_timeline(db, env.pid, duplicate, _options())
        assert caught.value.code == "AUDIO_DRIVEN_DUPLICATE_SCENE"

        missing_ref = [adt.ScriptSceneInput(scene_index=0, narration_text="hello")]
        with pytest.raises(adt.AudioDrivenTimelineError) as caught:
            await adt.build_audio_driven_timeline(db, env.pid, missing_ref, _options())
        assert caught.value.code == "AUDIO_DRIVEN_MISSING_VIDEO_REF"

        with pytest.raises(adt.AudioDrivenTimelineError) as caught:
            await adt.build_audio_driven_timeline(
                db, env.pid, _scenes(), _options(wpm_fallback=0)
            )
        assert caught.value.code == "AUDIO_DRIVEN_TIMELINE_ERROR"

        assert await tl.list_timeline_cuts(db, env.pid) == []


async def test_build_rejects_invalid_transitions(env):
    async with env.factory() as db:
        too_long = [
            adt.ScriptSceneInput(
                scene_index=0,
                narration_text="hello",
                video_asset_ref="asset://video/a.mp4",
                min_duration_ms=1000,
                transition_type="fade",
                transition_ms=1500,
            )
        ]
        with pytest.raises(adt.AudioDrivenTimelineError) as caught:
            await adt.build_audio_driven_timeline(db, env.pid, too_long, _options())
        assert caught.value.code == "AUDIO_DRIVEN_INVALID_TRANSITION"

        hard_cut_with_duration = [
            adt.ScriptSceneInput(
                scene_index=0,
                narration_text="hello",
                video_asset_ref="asset://video/a.mp4",
                transition_type="cut",
                transition_ms=500,
            )
        ]
        with pytest.raises(adt.AudioDrivenTimelineError) as caught:
            await adt.build_audio_driven_timeline(
                db, env.pid, hard_cut_with_duration, _options()
            )
        assert caught.value.code == "AUDIO_DRIVEN_INVALID_TRANSITION"

        bad_slug = [
            adt.ScriptSceneInput(
                scene_index=0,
                narration_text="hello",
                video_asset_ref="asset://video/a.mp4",
                transition_type="Fade Out",
                transition_ms=0,
            )
        ]
        with pytest.raises(adt.AudioDrivenTimelineError) as caught:
            await adt.build_audio_driven_timeline(db, env.pid, bad_slug, _options())
        assert caught.value.code == "AUDIO_DRIVEN_INVALID_TRANSITION"

        bad_measurement = [
            adt.ScriptSceneInput(
                scene_index=0,
                narration_text="hello",
                video_asset_ref="asset://video/a.mp4",
                measured_audio_ms=0,
            )
        ]
        with pytest.raises(adt.AudioDrivenTimelineError) as caught:
            await adt.build_audio_driven_timeline(db, env.pid, bad_measurement, _options())
        assert caught.value.code == "AUDIO_DRIVEN_INVALID_SCENE"

        assert await tl.list_timeline_cuts(db, env.pid) == []


async def test_build_accepts_mapping_scenes(env):
    async with env.factory() as db:
        scenes = [
            {
                "scene_index": 0,
                "narration_text": "one two",
                "video_asset_ref": "asset://video/a.mp4",
                "audio_asset_ref": "asset://audio/a.wav",
            }
        ]
        result = await adt.build_audio_driven_timeline(db, env.pid, scenes, _options())
        await db.commit()
        assert result.total_duration_ms == 800  # 2 words @150 wpm

        with pytest.raises(adt.AudioDrivenTimelineError) as caught:
            await adt.build_audio_driven_timeline(
                db,
                env.pid,
                [{"scene_index": 0, "video_asset_ref": "asset://video/a.mp4", "typo": 1}],
                _options(cut_name="other_cut"),
            )
        assert caught.value.code == "AUDIO_DRIVEN_UNKNOWN_FIELD"
