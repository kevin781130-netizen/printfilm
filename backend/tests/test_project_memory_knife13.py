"""KNIFE-13 Project Memory tests: Character Bible / Episode Recap / Relationship Lock.

Service-level (no HTTP layer in this knife): CRUD, optimistic-lock version
checks, canonical relationship pairs, cross-project isolation, read-only
Memory Context assembly + bounded text rendering. Scene coordinates / gaze
are deliberately NOT covered - deferred to KNIFE-15.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
import pytest_asyncio
from sqlalchemy import select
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
import app.models_project_memory  # noqa: F401
from app.database import Base
from app.models import User
from app.models_drama import DramaAsset, DramaEpisode, DramaProject
from app.models_project_memory import CharacterBibleRevision
from app.services import project_memory as pm


@pytest_asyncio.fixture
async def env(tmp_path):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{(tmp_path / 'knife13.db').as_posix()}", future=True
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    async with factory() as db:
        owner = User(email="knife13-owner@example.com", hashed_password="x", role="user")
        other = User(email="knife13-other@example.com", hashed_password="x", role="user")
        db.add_all([owner, other])
        await db.flush()
        proj = DramaProject(user_id=owner.id, title="Memory Project")
        proj2 = DramaProject(user_id=other.id, title="Other Project")
        db.add_all([proj, proj2])
        await db.flush()
        episode = DramaEpisode(project_id=proj.id, name="Episode 1")
        foreign_episode = DramaEpisode(project_id=proj2.id, name="Foreign Episode 1")
        asset = DramaAsset(project_id=proj.id, type="character", name="Hero")
        foreign_asset = DramaAsset(project_id=proj2.id, type="character", name="Foreign Hero")
        db.add_all([episode, foreign_episode, asset, foreign_asset])
        await db.commit()
        data = SimpleNamespace(
            factory=factory,
            owner_id=owner.id,
            other_id=other.id,
            pid=proj.id,
            other_pid=proj2.id,
            episode_id=episode.id,
            foreign_episode_id=foreign_episode.id,
            asset_id=asset.id,
            foreign_asset_id=foreign_asset.id,
        )
    yield data
    await engine.dispose()


async def _bible(db, pid, **over):
    body = dict(
        character_key="hero",
        display_name="林小雨",
        appearance_anchors={"face": "圓臉、左眉痣", "hair": "黑色高馬尾"},
        personality_traits=["冷靜", "重情"],
        default_costume="深藍制服",
        invariants=["左眉痣不可消失", "不說髒話"],
        drama_asset_id=None,
    )
    body.update(over)
    return await pm.create_character_bible(db, pid, **body)


# --- Character Bible ---------------------------------------------------------

async def test_bible_create_get_list_and_history(env):
    async with env.factory() as db:
        row = await _bible(db, env.pid, drama_asset_id=env.asset_id)
        await db.commit()
        loaded = await pm.get_character_bible(db, env.pid, "hero")
        assert loaded is not None and loaded.id == row.id
        assert loaded.version == 1
        assert loaded.appearance_anchors["hair"] == "黑色高馬尾"
        assert (await pm.list_character_bibles(db, env.pid))[0].character_key == "hero"
        revisions = await pm.list_character_bible_revisions(db, env.pid, "hero")
        assert [r.version for r in revisions] == [1]
        assert revisions[0].snapshot["display_name"] == "林小雨"
        assert revisions[0].snapshot["drama_asset_id"] == env.asset_id
        assert await pm.get_character_bible(db, env.pid, "missing") is None


async def test_bible_duplicate_and_validation(env):
    async with env.factory() as db:
        await _bible(db, env.pid)
        await db.commit()
        with pytest.raises(pm.ProjectMemoryDuplicateError):
            await _bible(db, env.pid)
        await db.rollback()
        with pytest.raises(pm.ProjectMemoryValidationError):
            await _bible(db, env.pid, character_key="bad key")
        with pytest.raises(pm.ProjectMemoryValidationError):
            await _bible(db, env.pid, character_key="ok2", display_name="  ")
        with pytest.raises(pm.ProjectMemoryValidationError):
            await _bible(db, env.pid, character_key="ok3", appearance_anchors=["not-a-dict"])
        with pytest.raises(pm.ProjectMemoryValidationError):
            await _bible(db, env.pid, character_key="ok4", appearance_anchors={"face": "  "})
        with pytest.raises(pm.ProjectMemoryNotFoundError):
            await _bible(db, 999999, character_key="ghost")
        with pytest.raises(pm.ProjectMemoryValidationError):  # cross-project asset link
            await _bible(db, env.pid, character_key="ok5", drama_asset_id=env.foreign_asset_id)
        with pytest.raises(pm.ProjectMemoryNotFoundError):
            await _bible(db, env.pid, character_key="ok6", drama_asset_id=999999)
        await db.rollback()


async def test_bible_update_optimistic_lock_and_history(env):
    async with env.factory() as db:
        await _bible(db, env.pid, drama_asset_id=env.asset_id)
        await db.commit()

        updated = await pm.update_character_bible(
            db, env.pid, "hero", expected_version=1,
            default_costume="紅色禮服", invariants=[], drama_asset_id=None,
            change_note="換季服裝",
        )
        await db.commit()
        assert updated.version == 2
        assert updated.default_costume == "紅色禮服"
        assert updated.invariants == []  # explicit [] clears, None would keep
        assert updated.drama_asset_id is None  # explicit None unlinks
        assert updated.display_name == "林小雨"  # untouched fields preserved

        with pytest.raises(pm.ProjectMemoryVersionConflictError) as caught:
            await pm.update_character_bible(db, env.pid, "hero", expected_version=1, notes="stale")
        assert caught.value.expected_version == 1
        assert caught.value.current_version == 2
        assert caught.value.code == "PROJECT_MEMORY_VERSION_CONFLICT"
        await db.rollback()

        revisions = await pm.list_character_bible_revisions(db, env.pid, "hero")
        assert [r.version for r in revisions] == [1, 2]
        assert revisions[1].snapshot["default_costume"] == "紅色禮服"
        assert revisions[1].change_note == "換季服裝"
        assert revisions[0].snapshot["invariants"] == ["左眉痣不可消失", "不說髒話"]

        with pytest.raises(pm.ProjectMemoryNotFoundError):
            await pm.update_character_bible(db, env.pid, "missing", expected_version=1, notes="x")
        await db.rollback()

    async with env.factory() as db:  # persisted across sessions
        loaded = await pm.get_character_bible(db, env.pid, "hero")
        assert loaded.version == 2 and loaded.notes == ""  # stale write never landed


async def test_bible_delete_version_guarded(env):
    async with env.factory() as db:
        await _bible(db, env.pid)
        await db.commit()
        with pytest.raises(pm.ProjectMemoryVersionConflictError):
            await pm.delete_character_bible(db, env.pid, "hero", expected_version=9)
        await db.rollback()
        assert await pm.delete_character_bible(db, env.pid, "hero", expected_version=1) is True
        await db.commit()
        assert await pm.get_character_bible(db, env.pid, "hero") is None
        assert (await db.scalars(select(CharacterBibleRevision))).all() == []  # history cascaded
        with pytest.raises(pm.ProjectMemoryNotFoundError):
            await pm.delete_character_bible(db, env.pid, "hero", expected_version=1)
        await db.rollback()


# --- Episode Recap -----------------------------------------------------------

async def test_recap_create_cleaning_list_and_update_lock(env):
    async with env.factory() as db:
        recap = await pm.create_episode_recap(
            db, env.pid, episode_no=2, title="風暴前夕", summary="主角決定離開小鎮。",
            key_events=[" 訂票 ", "訂票", "", "登車"], open_threads=["神秘信件是誰寄的"],
            drama_episode_id=env.episode_id,
        )
        await db.commit()
        assert recap.key_events == ["訂票", "登車"]  # stripped, empties dropped, deduped
        assert recap.drama_episode_id == env.episode_id

        with pytest.raises(pm.ProjectMemoryDuplicateError):
            await pm.create_episode_recap(db, env.pid, episode_no=2, summary="dup")
        await db.rollback()
        with pytest.raises(pm.ProjectMemoryValidationError):  # foreign episode link
            await pm.create_episode_recap(
                db, env.pid, episode_no=3, summary="x", drama_episode_id=env.foreign_episode_id
            )
        await db.rollback()
        with pytest.raises(pm.ProjectMemoryValidationError):  # episode_no must be >= 1
            await pm.create_episode_recap(db, env.pid, episode_no=0, summary="x")
        with pytest.raises(pm.ProjectMemoryValidationError):  # summary required
            await pm.create_episode_recap(db, env.pid, episode_no=4, summary="  ")
        await db.rollback()

        await pm.create_episode_recap(db, env.pid, episode_no=1, summary="開場。")
        await db.commit()
        assert [r.episode_no for r in await pm.list_episode_recaps(db, env.pid)] == [1, 2]
        assert [r.episode_no for r in await pm.list_episode_recaps(db, env.pid, up_to_episode_no=1)] == [1]

        updated = await pm.update_episode_recap(
            db, env.pid, 2, expected_version=1, open_threads=["神秘信件是誰寄的", "車票去向"], drama_episode_id=None
        )
        await db.commit()
        assert updated.version == 2 and updated.drama_episode_id is None
        assert updated.summary == "主角決定離開小鎮。"  # partial update keeps other fields

        with pytest.raises(pm.ProjectMemoryVersionConflictError):
            await pm.update_episode_recap(db, env.pid, 2, expected_version=1, summary="stale")
        await db.rollback()


async def test_recap_delete(env):
    async with env.factory() as db:
        await pm.create_episode_recap(db, env.pid, episode_no=1, summary="開場。")
        await db.commit()
        assert await pm.delete_episode_recap(db, env.pid, 1, expected_version=1) is True
        await db.commit()
        assert await pm.get_episode_recap(db, env.pid, 1) is None
        with pytest.raises(pm.ProjectMemoryNotFoundError):
            await pm.delete_episode_recap(db, env.pid, 1, expected_version=1)
        await db.rollback()


# --- Relationship Lock --------------------------------------------------------

async def test_relationship_canonical_pair_and_duplicate(env):
    async with env.factory() as db:
        lock = await pm.create_relationship_lock(
            db, env.pid, character_a_key="hero", character_b_key="mentor",
            relation_status="師徒", address_rules={"hero": "老師", "mentor": "小雨"},
            evolution_note="第1集結拜為師",
        )
        await db.commit()
        assert (lock.character_a_key, lock.character_b_key) == ("hero", "mentor")  # canonical order

        fetched = await pm.get_relationship_lock(db, env.pid, "mentor", "hero")  # reversed lookup
        assert fetched is not None and fetched.id == lock.id

        with pytest.raises(pm.ProjectMemoryDuplicateError):  # reversed pair is the same lock
            await pm.create_relationship_lock(
                db, env.pid, character_a_key="mentor", character_b_key="hero", relation_status="師徒"
            )
        await db.rollback()
        with pytest.raises(pm.ProjectMemoryValidationError):  # self-pair forbidden
            await pm.create_relationship_lock(
                db, env.pid, character_a_key="hero", character_b_key="hero", relation_status="自己"
            )
        with pytest.raises(pm.ProjectMemoryValidationError):  # address rule for outsider
            await pm.create_relationship_lock(
                db, env.pid, character_a_key="hero", character_b_key="rival",
                relation_status="敵對", address_rules={"stranger": "喂"},
            )
        await db.rollback()


async def test_relationship_update_and_list_filter(env):
    async with env.factory() as db:
        await pm.create_relationship_lock(
            db, env.pid, character_a_key="hero", character_b_key="mentor", relation_status="師徒"
        )
        await pm.create_relationship_lock(
            db, env.pid, character_a_key="hero", character_b_key="rival", relation_status="敵對"
        )
        await db.commit()
        updated = await pm.update_relationship_lock(
            db, env.pid, "mentor", "hero", expected_version=1,  # order-independent target
            relation_status="盟友", evolution_note="第3集並肩作戰後關係演化",
        )
        await db.commit()
        assert updated.version == 2 and updated.relation_status == "盟友"
        assert [r.character_b_key for r in await pm.list_relationship_locks(db, env.pid, character_key="hero")] == [
            "mentor", "rival",
        ]
        assert [r.character_b_key for r in await pm.list_relationship_locks(db, env.pid, character_key="mentor")] == ["mentor"]
        with pytest.raises(pm.ProjectMemoryVersionConflictError):
            await pm.update_relationship_lock(
                db, env.pid, "hero", "mentor", expected_version=1, relation_status="stale"
            )
        await db.rollback()
        assert await pm.delete_relationship_lock(db, env.pid, "rival", "hero", expected_version=1) is True
        await db.commit()
        assert await pm.get_relationship_lock(db, env.pid, "hero", "rival") is None


# --- Cross-project isolation ---------------------------------------------------

async def test_cross_project_isolation(env):
    async with env.factory() as db:
        await _bible(db, env.pid)
        await _bible(db, env.other_pid, display_name="外人版")
        await pm.create_episode_recap(db, env.pid, episode_no=1, summary="本專案第一集。")
        await pm.create_episode_recap(db, env.other_pid, episode_no=1, summary="別專案第一集。")
        await pm.create_relationship_lock(
            db, env.pid, character_a_key="hero", character_b_key="mentor", relation_status="師徒"
        )
        await db.commit()

        assert (await pm.get_character_bible(db, env.pid, "hero")).display_name == "林小雨"
        assert (await pm.get_character_bible(db, env.other_pid, "hero")).display_name == "外人版"
        assert (await pm.get_episode_recap(db, env.pid, 1)).summary == "本專案第一集。"
        assert await pm.get_relationship_lock(db, env.other_pid, "hero", "mentor") is None
        with pytest.raises(pm.ProjectMemoryNotFoundError):  # key exists only in the other project
            await pm.update_character_bible(db, env.pid, "ghost", expected_version=1, notes="x")
        await db.rollback()


async def test_missing_project_and_bad_versions(env):
    async with env.factory() as db:
        for make in (
            lambda: pm.create_character_bible(db, 999999, character_key="hero", display_name="X"),
            lambda: pm.create_episode_recap(db, 999999, episode_no=1, summary="x"),
            lambda: pm.create_relationship_lock(
                db, 999999, character_a_key="a", character_b_key="b", relation_status="x"
            ),
        ):
            with pytest.raises(pm.ProjectMemoryNotFoundError):
                await make()
            await db.rollback()
        with pytest.raises(pm.ProjectMemoryValidationError):  # bool is not a valid version
            await pm.delete_episode_recap(db, env.pid, 1, expected_version=True)
        await db.rollback()
        with pytest.raises(pm.ProjectMemoryValidationError):  # version 0 invalid
            await pm.delete_character_bible(db, env.pid, "hero", expected_version=0)
        await db.rollback()


# --- Memory Context assembly ---------------------------------------------------

async def _seed_context(env, db):
    await _bible(db, env.pid)
    await _bible(db, env.pid, character_key="mentor", display_name="周老師",
                 appearance_anchors={"face": "方臉"}, personality_traits=["嚴厲"],
                 default_costume="灰色西裝", invariants=["從不遲到"])
    await pm.create_episode_recap(
        db, env.pid, episode_no=1, summary="小雨入學，遇見周老師。",
        key_events=["入學"], open_threads=["神秘信件是誰寄的"],
    )
    await pm.create_episode_recap(
        db, env.pid, episode_no=2, summary="小雨決定離開小鎮。",
        key_events=["登車"], open_threads=["神秘信件是誰寄的", "車票去向"],
    )
    await pm.create_episode_recap(db, env.pid, episode_no=3, summary="第三集尚未教到。")
    await pm.create_relationship_lock(
        db, env.pid, character_a_key="mentor", character_b_key="hero",
        relation_status="師徒", address_rules={"hero": "老師", "mentor": "小雨"},
    )
    await pm.create_relationship_lock(
        db, env.pid, character_a_key="hero", character_b_key="rival", relation_status="敵對"
    )
    await db.commit()


async def test_memory_context_assembly_filters_and_isolation(env):
    async with env.factory() as db:
        await _seed_context(env, db)

        ctx = await pm.build_memory_context(db, env.pid, up_to_episode_no=2)
        assert ctx["schema_version"] == 1 and ctx["project_id"] == env.pid
        assert [c["character_key"] for c in ctx["character_bible"]] == ["hero", "mentor"]
        assert [r["episode_no"] for r in ctx["episode_recaps"]] == [1, 2]  # episode 3 excluded
        assert ctx["open_threads"] == ["神秘信件是誰寄的", "車票去向"]  # flattened + deduped
        assert {"character_key": "hero", "invariant": "左眉痣不可消失"} in ctx["invariants"]
        assert ctx["counts"] == {
            "characters": 2, "episode_recaps": 2, "relationship_locks": 2, "open_threads": 2,
        }

        filtered = await pm.build_memory_context(db, env.pid, character_keys=["mentor"])
        assert [c["character_key"] for c in filtered["character_bible"]] == ["mentor"]
        assert [(l["character_a_key"], l["character_b_key"]) for l in filtered["relationship_locks"]] == [
            ("hero", "mentor")
        ]
        assert [r["episode_no"] for r in filtered["episode_recaps"]] == [1, 2, 3]  # recaps unfiltered

        with pytest.raises(pm.ProjectMemoryNotFoundError):
            await pm.build_memory_context(db, 999999)

        # Mutating the assembled context must not corrupt stored rows.
        ctx["character_bible"][0]["invariants"].append("污染")
        ctx["episode_recaps"][0]["key_events"].append("污染")
        fresh = await pm.get_character_bible(db, env.pid, "hero")
        assert "污染" not in fresh.invariants
        fresh_recap = await pm.get_episode_recap(db, env.pid, 1)
        assert "污染" not in fresh_recap.key_events


async def test_memory_context_text_and_truncation(env):
    async with env.factory() as db:
        await _seed_context(env, db)
        text = await pm.get_memory_context_text(db, env.pid, up_to_episode_no=2)
        assert "林小雨" in text and "左眉痣不可消失" in text
        assert "神秘信件是誰寄的" in text
        assert "mentor 稱另一方為 小雨" in text and "hero 稱另一方為 老師" in text
        assert "第三集" not in text  # beyond up_to_episode_no

        context = await pm.build_memory_context(db, env.pid)
        truncated = pm.format_memory_context_text(context, max_chars=300)
        assert len(truncated) <= 300 and truncated.endswith("(truncated)")
        with pytest.raises(pm.ProjectMemoryValidationError):
            pm.format_memory_context_text(context, max_chars=50)
