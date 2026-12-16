"""Project Memory service (KNIFE-13): Character Bible, Episode Recap, Relationship Lock.

Clean-room, reduced scope per ``docs/architecture-upgrade/DEPENDENCY_GRAPH.md``
section 4: only bible + recap + relationship lock. Scene coordinates / gaze
(KNIFE-15), a second Agent Runtime, and a second Canvas are out of scope and
are not introduced here.

Boundaries:
- ``project_id`` is ``drama_projects.id``, the unified project key used by
  Canvas / MCP / DramaAsset / DramaEpisode.
- This service owns only Project Memory rows. It references DramaAsset /
  DramaEpisode by id (same-project checked) and never writes their params;
  character identity metadata stays owned by
  ``services/drama/character_identity.py``. The legacy free-text
  ``Project.character_bible`` column is untouched by this knife.
- Authorization is the caller's job: callers must have already established
  that the actor may access ``project_id`` via the existing project access
  helpers before invoking mutating functions. This service verifies the
  project (and referenced asset/episode) exists and belongs together, so a
  missing/cross-project reference fails closed instead of silently linking.
- Transaction ownership stays with the caller: functions flush but never
  commit. Wrap related writes in one transaction at the route/tool layer.
- Every mutating update/delete requires ``expected_version`` (optimistic
  lock); rows are loaded ``with_for_update`` so concurrent writers serialize
  on PostgreSQL (SQLite ignores the lock but the version check still holds).
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from copy import deepcopy
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models_drama import DramaAsset, DramaEpisode, DramaProject
from app.models_project_memory import (
    CharacterBible,
    CharacterBibleRevision,
    EpisodeRecap,
    RelationshipLock,
)

MEMORY_CONTEXT_SCHEMA_VERSION = 1

_UNSET = object()  # "leave unchanged" for nullable link fields on update

_MAX_KEY_LEN = 64
_MAX_NAME_LEN = 200
_MAX_TEXT_LEN = 2000
_MAX_SUMMARY_LEN = 20000
_MAX_LIST_ITEMS = 100
_MAX_ITEM_LEN = 500
_MAX_ANCHOR_VALUE_LEN = 500


class ProjectMemoryError(Exception):
    """Base error with a stable machine-readable ``code`` for API layers."""

    code = "PROJECT_MEMORY_ERROR"

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        if code:
            self.code = code


class ProjectMemoryNotFoundError(ProjectMemoryError, LookupError):
    code = "PROJECT_MEMORY_NOT_FOUND"


class ProjectMemoryDuplicateError(ProjectMemoryError):
    code = "PROJECT_MEMORY_DUPLICATE"


class ProjectMemoryValidationError(ProjectMemoryError, ValueError):
    code = "PROJECT_MEMORY_VALIDATION"


class ProjectMemoryVersionConflictError(ProjectMemoryError):
    """Optimistic-lock failure; carries both versions for caller handling."""

    code = "PROJECT_MEMORY_VERSION_CONFLICT"

    def __init__(self, message: str, *, expected_version: int, current_version: int) -> None:
        super().__init__(message)
        self.expected_version = expected_version
        self.current_version = current_version


# ---------------------------------------------------------------------------
# validation helpers
# ---------------------------------------------------------------------------

def _clean_character_key(value: Any, field: str = "character_key") -> str:
    if not isinstance(value, str):
        raise ProjectMemoryValidationError(f"{field} must be a string")
    key = value.strip()
    if not key or len(key) > _MAX_KEY_LEN:
        raise ProjectMemoryValidationError(f"{field} must be 1..{_MAX_KEY_LEN} characters")
    if any(ch.isspace() or ord(ch) < 32 for ch in key):
        raise ProjectMemoryValidationError(f"{field} must not contain whitespace or control characters")
    return key


def _clean_text(value: Any, field: str, *, max_len: int, allow_empty: bool = True) -> str:
    if not isinstance(value, str):
        raise ProjectMemoryValidationError(f"{field} must be a string")
    text = value.strip()
    if not allow_empty and not text:
        raise ProjectMemoryValidationError(f"{field} must not be empty")
    if len(text) > max_len:
        raise ProjectMemoryValidationError(f"{field} must be at most {max_len} characters")
    return text


def _clean_str_list(value: Any, field: str) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (str, bytes)) or not isinstance(value, Iterable):
        raise ProjectMemoryValidationError(f"{field} must be a list of strings")
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str):
            raise ProjectMemoryValidationError(f"{field} items must be strings")
        text = item.strip()
        if not text:
            continue
        if len(text) > _MAX_ITEM_LEN:
            raise ProjectMemoryValidationError(f"{field} items must be at most {_MAX_ITEM_LEN} characters")
        if text not in seen:  # dedupe, preserving order
            seen.add(text)
            cleaned.append(text)
    if len(cleaned) > _MAX_LIST_ITEMS:
        raise ProjectMemoryValidationError(f"{field} must contain at most {_MAX_LIST_ITEMS} items")
    return cleaned


def _clean_anchors(value: Any) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ProjectMemoryValidationError("appearance_anchors must be an object of anchor name to description")
    cleaned: dict[str, str] = {}
    for raw_key, raw_value in value.items():
        if not isinstance(raw_key, str) or not raw_key.strip():
            raise ProjectMemoryValidationError("appearance_anchors keys must be non-empty strings")
        anchor = raw_key.strip()
        if len(anchor) > _MAX_KEY_LEN:
            raise ProjectMemoryValidationError(f"appearance_anchors keys must be at most {_MAX_KEY_LEN} characters")
        cleaned[anchor] = _clean_text(
            raw_value, "appearance_anchors value", max_len=_MAX_ANCHOR_VALUE_LEN, allow_empty=False
        )
    if len(cleaned) > _MAX_LIST_ITEMS:
        raise ProjectMemoryValidationError(f"appearance_anchors must contain at most {_MAX_LIST_ITEMS} entries")
    return cleaned


def _clean_address_rules(value: Any, pair: tuple[str, str]) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ProjectMemoryValidationError("address_rules must be an object mapping character_key to address form")
    cleaned: dict[str, str] = {}
    for raw_key, raw_value in value.items():
        key = _clean_character_key(raw_key, "address_rules key")
        if key not in pair:
            raise ProjectMemoryValidationError("address_rules keys must be one of the locked character pair")
        cleaned[key] = _clean_text(raw_value, "address_rules value", max_len=_MAX_TEXT_LEN, allow_empty=False)
    return cleaned


def _clean_story_state(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ProjectMemoryValidationError("story_state must be an object")
    try:
        json.dumps(value)
    except (TypeError, ValueError) as exc:
        raise ProjectMemoryValidationError("story_state must be JSON-serializable") from exc
    return deepcopy(value)


def _require_positive_int(value: Any, field: str) -> int:
    if type(value) is not int or value < 1:
        raise ProjectMemoryValidationError(f"{field} must be a positive integer")
    return value


def _canonical_pair(a_key: Any, b_key: Any) -> tuple[str, str]:
    a = _clean_character_key(a_key, "character_a_key")
    b = _clean_character_key(b_key, "character_b_key")
    if a == b:
        raise ProjectMemoryValidationError("relationship lock requires two different characters")
    return (a, b) if a < b else (b, a)


def _check_version(row: Any, expected_version: Any) -> int:
    expected = _require_positive_int(expected_version, "expected_version")
    if int(row.version) != expected:
        raise ProjectMemoryVersionConflictError(
            f"stale version: expected {expected}, current {row.version}; reload and retry",
            expected_version=expected,
            current_version=int(row.version),
        )
    return expected


async def _require_project(db: AsyncSession, project_id: Any) -> DramaProject:
    project = await db.get(DramaProject, _require_positive_int(project_id, "project_id"))
    if project is None:
        raise ProjectMemoryNotFoundError(f"project {project_id} not found")
    return project


async def _validate_drama_asset(db: AsyncSession, project_id: int, asset_id: int) -> None:
    asset = await db.get(DramaAsset, asset_id)
    if asset is None:
        raise ProjectMemoryNotFoundError(f"drama asset {asset_id} not found")
    if int(asset.project_id) != project_id:
        raise ProjectMemoryValidationError(f"drama asset {asset_id} belongs to a different project")


async def _validate_drama_episode(db: AsyncSession, project_id: int, episode_id: int) -> None:
    episode = await db.get(DramaEpisode, episode_id)
    if episode is None:
        raise ProjectMemoryNotFoundError(f"drama episode {episode_id} not found")
    if int(episode.project_id) != project_id:
        raise ProjectMemoryValidationError(f"drama episode {episode_id} belongs to a different project")


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


# ---------------------------------------------------------------------------
# serializers (plain dicts; JSON structures deep-copied away from ORM state)
# ---------------------------------------------------------------------------

def _bible_snapshot(row: CharacterBible) -> dict[str, Any]:
    return {
        "character_key": row.character_key,
        "display_name": row.display_name,
        "appearance_anchors": deepcopy(row.appearance_anchors or {}),
        "personality_traits": deepcopy(row.personality_traits or []),
        "default_costume": row.default_costume or "",
        "invariants": deepcopy(row.invariants or []),
        "notes": row.notes or "",
        "drama_asset_id": row.drama_asset_id,
        "version": int(row.version),
    }


def _bible_out(row: CharacterBible) -> dict[str, Any]:
    out = _bible_snapshot(row)
    out["id"] = row.id
    out["project_id"] = row.project_id
    out["created_at"] = _iso(row.created_at)
    out["updated_at"] = _iso(row.updated_at)
    return out


def _recap_out(row: EpisodeRecap) -> dict[str, Any]:
    return {
        "id": row.id,
        "project_id": row.project_id,
        "episode_no": int(row.episode_no),
        "title": row.title or "",
        "summary": row.summary or "",
        "key_events": deepcopy(row.key_events or []),
        "open_threads": deepcopy(row.open_threads or []),
        "story_state": deepcopy(row.story_state or {}),
        "drama_episode_id": row.drama_episode_id,
        "version": int(row.version),
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }


def _relationship_out(row: RelationshipLock) -> dict[str, Any]:
    return {
        "id": row.id,
        "project_id": row.project_id,
        "character_a_key": row.character_a_key,
        "character_b_key": row.character_b_key,
        "relation_status": row.relation_status or "",
        "address_rules": deepcopy(row.address_rules or {}),
        "evolution_note": row.evolution_note or "",
        "version": int(row.version),
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }


# ---------------------------------------------------------------------------
# Character Bible
# ---------------------------------------------------------------------------

async def get_character_bible(
    db: AsyncSession, project_id: int, character_key: str
) -> CharacterBible | None:
    key = _clean_character_key(character_key)
    return await db.scalar(
        select(CharacterBible).where(
            CharacterBible.project_id == project_id, CharacterBible.character_key == key
        )
    )


async def list_character_bibles(
    db: AsyncSession, project_id: int, *, character_keys: Iterable[str] | None = None
) -> list[CharacterBible]:
    await _require_project(db, project_id)
    stmt = (
        select(CharacterBible)
        .where(CharacterBible.project_id == project_id)
        .order_by(CharacterBible.character_key)
    )
    if character_keys is not None:
        keys = [_clean_character_key(k) for k in character_keys]
        stmt = stmt.where(CharacterBible.character_key.in_(keys))
    return list((await db.scalars(stmt)).all())


async def create_character_bible(
    db: AsyncSession,
    project_id: int,
    *,
    character_key: str,
    display_name: str,
    appearance_anchors: Any = None,
    personality_traits: Any = None,
    default_costume: str = "",
    invariants: Any = None,
    notes: str = "",
    drama_asset_id: int | None = None,
    actor_id: int | None = None,
) -> CharacterBible:
    project = await _require_project(db, project_id)
    key = _clean_character_key(character_key)
    if drama_asset_id is not None:
        _require_positive_int(drama_asset_id, "drama_asset_id")
        await _validate_drama_asset(db, project.id, drama_asset_id)
    existing = await db.scalar(
        select(CharacterBible.id).where(
            CharacterBible.project_id == project.id, CharacterBible.character_key == key
        )
    )
    if existing is not None:
        raise ProjectMemoryDuplicateError(f"character bible already exists for key {key!r} in project {project.id}")
    row = CharacterBible(
        project_id=project.id,
        character_key=key,
        display_name=_clean_text(display_name, "display_name", max_len=_MAX_NAME_LEN, allow_empty=False),
        appearance_anchors=_clean_anchors(appearance_anchors),
        personality_traits=_clean_str_list(personality_traits, "personality_traits"),
        default_costume=_clean_text(default_costume, "default_costume", max_len=_MAX_TEXT_LEN),
        invariants=_clean_str_list(invariants, "invariants"),
        notes=_clean_text(notes, "notes", max_len=_MAX_TEXT_LEN),
        drama_asset_id=drama_asset_id,
        version=1,
        created_by=actor_id,
        updated_by=actor_id,
    )
    try:
        async with db.begin_nested():
            db.add(row)
            await db.flush()
            db.add(
                CharacterBibleRevision(
                    bible_id=row.id,
                    version=1,
                    snapshot=_bible_snapshot(row),
                    change_note="created",
                    actor_id=actor_id,
                )
            )
            await db.flush()
    except IntegrityError as exc:  # concurrent create race lost the unique constraint
        raise ProjectMemoryDuplicateError(
            f"character bible already exists for key {key!r} in project {project.id}"
        ) from exc
    return row


async def update_character_bible(
    db: AsyncSession,
    project_id: int,
    character_key: str,
    *,
    expected_version: int,
    display_name: str | None = None,
    appearance_anchors: Any = None,
    personality_traits: Any = None,
    default_costume: str | None = None,
    invariants: Any = None,
    notes: str | None = None,
    drama_asset_id: Any = _UNSET,
    actor_id: int | None = None,
    change_note: str = "",
) -> CharacterBible:
    """Partial update; ``None`` fields are unchanged, ``{}``/``[]``/``""`` clear them."""
    _require_positive_int(expected_version, "expected_version")
    key = _clean_character_key(character_key)
    row = await db.scalar(
        select(CharacterBible)
        .where(CharacterBible.project_id == project_id, CharacterBible.character_key == key)
        .with_for_update()
    )
    if row is None:
        raise ProjectMemoryNotFoundError(f"character bible {key!r} not found in project {project_id}")
    _check_version(row, expected_version)
    if display_name is not None:
        row.display_name = _clean_text(display_name, "display_name", max_len=_MAX_NAME_LEN, allow_empty=False)
    if appearance_anchors is not None:
        row.appearance_anchors = _clean_anchors(appearance_anchors)
    if personality_traits is not None:
        row.personality_traits = _clean_str_list(personality_traits, "personality_traits")
    if default_costume is not None:
        row.default_costume = _clean_text(default_costume, "default_costume", max_len=_MAX_TEXT_LEN)
    if invariants is not None:
        row.invariants = _clean_str_list(invariants, "invariants")
    if notes is not None:
        row.notes = _clean_text(notes, "notes", max_len=_MAX_TEXT_LEN)
    if drama_asset_id is not _UNSET:
        if drama_asset_id is not None:
            _require_positive_int(drama_asset_id, "drama_asset_id")
            await _validate_drama_asset(db, int(row.project_id), drama_asset_id)
        row.drama_asset_id = drama_asset_id
    row.version = int(row.version) + 1
    row.updated_by = actor_id
    db.add(
        CharacterBibleRevision(
            bible_id=row.id,
            version=int(row.version),
            snapshot=_bible_snapshot(row),
            change_note=_clean_text(change_note, "change_note", max_len=_MAX_TEXT_LEN),
            actor_id=actor_id,
        )
    )
    await db.flush()
    return row


async def delete_character_bible(
    db: AsyncSession, project_id: int, character_key: str, *, expected_version: int
) -> bool:
    """Delete a bible entry; its revision history cascades with it."""
    _require_positive_int(expected_version, "expected_version")
    key = _clean_character_key(character_key)
    row = await db.scalar(
        select(CharacterBible)
        .where(CharacterBible.project_id == project_id, CharacterBible.character_key == key)
        .with_for_update()
    )
    if row is None:
        raise ProjectMemoryNotFoundError(f"character bible {key!r} not found in project {project_id}")
    _check_version(row, expected_version)
    await db.delete(row)
    await db.flush()
    return True


async def list_character_bible_revisions(
    db: AsyncSession, project_id: int, character_key: str
) -> list[CharacterBibleRevision]:
    row = await get_character_bible(db, project_id, character_key)
    if row is None:
        raise ProjectMemoryNotFoundError(
            f"character bible {character_key!r} not found in project {project_id}"
        )
    return list(
        (
            await db.scalars(
                select(CharacterBibleRevision)
                .where(CharacterBibleRevision.bible_id == row.id)
                .order_by(CharacterBibleRevision.version)
            )
        ).all()
    )


# ---------------------------------------------------------------------------
# Episode Recap
# ---------------------------------------------------------------------------

async def get_episode_recap(
    db: AsyncSession, project_id: int, episode_no: int
) -> EpisodeRecap | None:
    return await db.scalar(
        select(EpisodeRecap).where(
            EpisodeRecap.project_id == project_id,
            EpisodeRecap.episode_no == _require_positive_int(episode_no, "episode_no"),
        )
    )


async def list_episode_recaps(
    db: AsyncSession, project_id: int, *, up_to_episode_no: int | None = None
) -> list[EpisodeRecap]:
    await _require_project(db, project_id)
    stmt = select(EpisodeRecap).where(EpisodeRecap.project_id == project_id)
    if up_to_episode_no is not None:
        stmt = stmt.where(EpisodeRecap.episode_no <= _require_positive_int(up_to_episode_no, "up_to_episode_no"))
    return list((await db.scalars(stmt.order_by(EpisodeRecap.episode_no))).all())


async def create_episode_recap(
    db: AsyncSession,
    project_id: int,
    *,
    episode_no: int,
    summary: str,
    title: str = "",
    key_events: Any = None,
    open_threads: Any = None,
    story_state: Any = None,
    drama_episode_id: int | None = None,
    actor_id: int | None = None,
) -> EpisodeRecap:
    project = await _require_project(db, project_id)
    no = _require_positive_int(episode_no, "episode_no")
    if drama_episode_id is not None:
        _require_positive_int(drama_episode_id, "drama_episode_id")
        await _validate_drama_episode(db, project.id, drama_episode_id)
    existing = await db.scalar(
        select(EpisodeRecap.id).where(
            EpisodeRecap.project_id == project.id, EpisodeRecap.episode_no == no
        )
    )
    if existing is not None:
        raise ProjectMemoryDuplicateError(f"episode recap already exists for episode {no} in project {project.id}")
    row = EpisodeRecap(
        project_id=project.id,
        episode_no=no,
        title=_clean_text(title, "title", max_len=_MAX_NAME_LEN),
        summary=_clean_text(summary, "summary", max_len=_MAX_SUMMARY_LEN, allow_empty=False),
        key_events=_clean_str_list(key_events, "key_events"),
        open_threads=_clean_str_list(open_threads, "open_threads"),
        story_state=_clean_story_state(story_state),
        drama_episode_id=drama_episode_id,
        version=1,
        created_by=actor_id,
        updated_by=actor_id,
    )
    try:
        async with db.begin_nested():
            db.add(row)
            await db.flush()
    except IntegrityError as exc:
        raise ProjectMemoryDuplicateError(
            f"episode recap already exists for episode {no} in project {project.id}"
        ) from exc
    return row


async def update_episode_recap(
    db: AsyncSession,
    project_id: int,
    episode_no: int,
    *,
    expected_version: int,
    summary: str | None = None,
    title: str | None = None,
    key_events: Any = None,
    open_threads: Any = None,
    story_state: Any = None,
    drama_episode_id: Any = _UNSET,
    actor_id: int | None = None,
) -> EpisodeRecap:
    """Partial update; ``None`` fields are unchanged, ``{}``/``[]``/``""`` clear them."""
    _require_positive_int(expected_version, "expected_version")
    no = _require_positive_int(episode_no, "episode_no")
    row = await db.scalar(
        select(EpisodeRecap)
        .where(EpisodeRecap.project_id == project_id, EpisodeRecap.episode_no == no)
        .with_for_update()
    )
    if row is None:
        raise ProjectMemoryNotFoundError(f"episode recap {no} not found in project {project_id}")
    _check_version(row, expected_version)
    if summary is not None:
        row.summary = _clean_text(summary, "summary", max_len=_MAX_SUMMARY_LEN, allow_empty=False)
    if title is not None:
        row.title = _clean_text(title, "title", max_len=_MAX_NAME_LEN)
    if key_events is not None:
        row.key_events = _clean_str_list(key_events, "key_events")
    if open_threads is not None:
        row.open_threads = _clean_str_list(open_threads, "open_threads")
    if story_state is not None:
        row.story_state = _clean_story_state(story_state)
    if drama_episode_id is not _UNSET:
        if drama_episode_id is not None:
            _require_positive_int(drama_episode_id, "drama_episode_id")
            await _validate_drama_episode(db, int(row.project_id), drama_episode_id)
        row.drama_episode_id = drama_episode_id
    row.version = int(row.version) + 1
    row.updated_by = actor_id
    await db.flush()
    return row


async def delete_episode_recap(
    db: AsyncSession, project_id: int, episode_no: int, *, expected_version: int
) -> bool:
    _require_positive_int(expected_version, "expected_version")
    no = _require_positive_int(episode_no, "episode_no")
    row = await db.scalar(
        select(EpisodeRecap)
        .where(EpisodeRecap.project_id == project_id, EpisodeRecap.episode_no == no)
        .with_for_update()
    )
    if row is None:
        raise ProjectMemoryNotFoundError(f"episode recap {no} not found in project {project_id}")
    _check_version(row, expected_version)
    await db.delete(row)
    await db.flush()
    return True


# ---------------------------------------------------------------------------
# Relationship Lock
# ---------------------------------------------------------------------------

async def get_relationship_lock(
    db: AsyncSession, project_id: int, character_a_key: str, character_b_key: str
) -> RelationshipLock | None:
    a_key, b_key = _canonical_pair(character_a_key, character_b_key)
    return await db.scalar(
        select(RelationshipLock).where(
            RelationshipLock.project_id == project_id,
            RelationshipLock.character_a_key == a_key,
            RelationshipLock.character_b_key == b_key,
        )
    )


async def list_relationship_locks(
    db: AsyncSession, project_id: int, *, character_key: str | None = None
) -> list[RelationshipLock]:
    await _require_project(db, project_id)
    stmt = (
        select(RelationshipLock)
        .where(RelationshipLock.project_id == project_id)
        .order_by(RelationshipLock.character_a_key, RelationshipLock.character_b_key)
    )
    if character_key is not None:
        key = _clean_character_key(character_key)
        stmt = stmt.where(
            or_(RelationshipLock.character_a_key == key, RelationshipLock.character_b_key == key)
        )
    return list((await db.scalars(stmt)).all())


async def create_relationship_lock(
    db: AsyncSession,
    project_id: int,
    *,
    character_a_key: str,
    character_b_key: str,
    relation_status: str,
    address_rules: Any = None,
    evolution_note: str = "",
    actor_id: int | None = None,
) -> RelationshipLock:
    """Create a lock for the (unordered) pair; reversed argument order is the same lock.

    Character keys are shared stable identifiers - a bible row need not exist
    yet, but callers should use the same keys as the Character Bible so the
    assembled Memory Context joins up.
    """
    project = await _require_project(db, project_id)
    a_key, b_key = _canonical_pair(character_a_key, character_b_key)
    existing = await db.scalar(
        select(RelationshipLock.id).where(
            RelationshipLock.project_id == project.id,
            RelationshipLock.character_a_key == a_key,
            RelationshipLock.character_b_key == b_key,
        )
    )
    if existing is not None:
        raise ProjectMemoryDuplicateError(
            f"relationship lock already exists for pair ({a_key!r}, {b_key!r}) in project {project.id}"
        )
    row = RelationshipLock(
        project_id=project.id,
        character_a_key=a_key,
        character_b_key=b_key,
        relation_status=_clean_text(
            relation_status, "relation_status", max_len=_MAX_NAME_LEN, allow_empty=False
        ),
        address_rules=_clean_address_rules(address_rules, (a_key, b_key)),
        evolution_note=_clean_text(evolution_note, "evolution_note", max_len=_MAX_TEXT_LEN),
        version=1,
        created_by=actor_id,
        updated_by=actor_id,
    )
    try:
        async with db.begin_nested():
            db.add(row)
            await db.flush()
    except IntegrityError as exc:
        raise ProjectMemoryDuplicateError(
            f"relationship lock already exists for pair ({a_key!r}, {b_key!r}) in project {project.id}"
        ) from exc
    return row


async def update_relationship_lock(
    db: AsyncSession,
    project_id: int,
    character_a_key: str,
    character_b_key: str,
    *,
    expected_version: int,
    relation_status: str | None = None,
    address_rules: Any = None,
    evolution_note: str | None = None,
    actor_id: int | None = None,
) -> RelationshipLock:
    """Partial update on the unordered pair; ``None`` fields are unchanged."""
    _require_positive_int(expected_version, "expected_version")
    a_key, b_key = _canonical_pair(character_a_key, character_b_key)
    row = await db.scalar(
        select(RelationshipLock)
        .where(
            RelationshipLock.project_id == project_id,
            RelationshipLock.character_a_key == a_key,
            RelationshipLock.character_b_key == b_key,
        )
        .with_for_update()
    )
    if row is None:
        raise ProjectMemoryNotFoundError(
            f"relationship lock ({a_key!r}, {b_key!r}) not found in project {project_id}"
        )
    _check_version(row, expected_version)
    if relation_status is not None:
        row.relation_status = _clean_text(
            relation_status, "relation_status", max_len=_MAX_NAME_LEN, allow_empty=False
        )
    if address_rules is not None:
        row.address_rules = _clean_address_rules(address_rules, (a_key, b_key))
    if evolution_note is not None:
        row.evolution_note = _clean_text(evolution_note, "evolution_note", max_len=_MAX_TEXT_LEN)
    row.version = int(row.version) + 1
    row.updated_by = actor_id
    await db.flush()
    return row


async def delete_relationship_lock(
    db: AsyncSession,
    project_id: int,
    character_a_key: str,
    character_b_key: str,
    *,
    expected_version: int,
) -> bool:
    _require_positive_int(expected_version, "expected_version")
    a_key, b_key = _canonical_pair(character_a_key, character_b_key)
    row = await db.scalar(
        select(RelationshipLock)
        .where(
            RelationshipLock.project_id == project_id,
            RelationshipLock.character_a_key == a_key,
            RelationshipLock.character_b_key == b_key,
        )
        .with_for_update()
    )
    if row is None:
        raise ProjectMemoryNotFoundError(
            f"relationship lock ({a_key!r}, {b_key!r}) not found in project {project_id}"
        )
    _check_version(row, expected_version)
    await db.delete(row)
    await db.flush()
    return True


# ---------------------------------------------------------------------------
# Read-only Memory Context assembly for director / Agent consumers
# ---------------------------------------------------------------------------

async def build_memory_context(
    db: AsyncSession,
    project_id: int,
    *,
    up_to_episode_no: int | None = None,
    character_keys: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Assemble a deterministic, read-only Memory Context snapshot for one project.

    - Bible entries sorted by character_key; optionally filtered to
      ``character_keys``.
    - Recaps sorted by episode_no, limited to ``episode_no <= up_to_episode_no``
      when given (the usual "inject prior episodes into the next one" shape).
    - Relationship locks sorted by canonical pair; with ``character_keys``
      given, locks touching at least one filtered character are included.
    - ``open_threads`` / ``invariants`` are flattened aggregates in stable
      order (episode order / bible order), duplicates removed.
    Returned structures are deep copies: mutating them cannot corrupt ORM rows.
    """
    project = await _require_project(db, project_id)
    keys = None
    if character_keys is not None:
        keys = [_clean_character_key(k) for k in character_keys]

    bibles = await list_character_bibles(db, project.id, character_keys=keys)
    recaps = await list_episode_recaps(db, project.id, up_to_episode_no=up_to_episode_no)
    locks_stmt = (
        select(RelationshipLock)
        .where(RelationshipLock.project_id == project.id)
        .order_by(RelationshipLock.character_a_key, RelationshipLock.character_b_key)
    )
    locks = list((await db.scalars(locks_stmt)).all())
    if keys is not None:
        key_set = set(keys)
        locks = [
            row for row in locks
            if row.character_a_key in key_set or row.character_b_key in key_set
        ]

    open_threads: list[str] = []
    seen_threads: set[str] = set()
    for recap in recaps:
        for thread in recap.open_threads or []:
            if thread not in seen_threads:
                seen_threads.add(thread)
                open_threads.append(thread)

    invariants: list[dict[str, str]] = []
    for bible in bibles:
        for invariant in bible.invariants or []:
            invariants.append({"character_key": bible.character_key, "invariant": invariant})

    bible_rows = [_bible_out(row) for row in bibles]
    recap_rows = [_recap_out(row) for row in recaps]
    lock_rows = [_relationship_out(row) for row in locks]
    return {
        "schema_version": MEMORY_CONTEXT_SCHEMA_VERSION,
        "project_id": project.id,
        "generated_at": datetime.now(UTC).isoformat(),
        "character_bible": bible_rows,
        "episode_recaps": recap_rows,
        "open_threads": open_threads,
        "relationship_locks": lock_rows,
        "invariants": invariants,
        "counts": {
            "characters": len(bible_rows),
            "episode_recaps": len(recap_rows),
            "relationship_locks": len(lock_rows),
            "open_threads": len(open_threads),
        },
    }


def _join_or_none(values: list[str]) -> str:
    return "; ".join(values) if values else "(none)"


def format_memory_context_text(context: dict[str, Any], *, max_chars: int = 12000) -> str:
    """Render a Memory Context dict as bounded plain text for prompt injection."""
    if type(max_chars) is not int or max_chars < 200:
        raise ProjectMemoryValidationError("max_chars must be an integer of at least 200")
    lines: list[str] = [f"# Project Memory (project_id={context.get('project_id')})", "", "## 人物聖經"]
    for entry in context.get("character_bible") or []:
        anchors = entry.get("appearance_anchors") or {}
        anchor_text = "; ".join(f"{k}={v}" for k, v in sorted(anchors.items())) or "(none)"
        lines.append(
            f"- {entry.get('character_key')}({entry.get('display_name')}): "
            f"外貌錨點: {anchor_text}; 性格: {_join_or_none(list(entry.get('personality_traits') or []))}; "
            f"常態服裝: {entry.get('default_costume') or '(none)'}; "
            f"不可違背約束: {_join_or_none(list(entry.get('invariants') or []))}"
        )
    lines += ["", "## 跨集前情"]
    for recap in context.get("episode_recaps") or []:
        title = recap.get("title") or ""
        heading = f"### Episode {recap.get('episode_no')}" + (f" {title}" if title else "")
        lines.append(heading)
        lines.append(f"- 摘要: {recap.get('summary') or '(none)'}")
        lines.append(f"- 關鍵事件: {_join_or_none(list(recap.get('key_events') or []))}")
        lines.append(f"- 未解伏筆: {_join_or_none(list(recap.get('open_threads') or []))}")
    lines += ["", "## 角色關係鎖"]
    for lock in context.get("relationship_locks") or []:
        rules = lock.get("address_rules") or {}
        rule_text = "; ".join(f"{k} 稱另一方為 {v}" for k, v in sorted(rules.items())) or "(none)"
        lines.append(
            f"- {lock.get('character_a_key')} <-> {lock.get('character_b_key')}: "
            f"{lock.get('relation_status') or '(none)'}; 稱呼規則: {rule_text}"
        )
    if context.get("open_threads"):
        lines += ["", "## 未解伏筆彙總", _join_or_none(list(context["open_threads"]))]
    text = "\n".join(lines)
    if len(text) > max_chars:
        marker = "\n...(truncated)"
        text = text[: max_chars - len(marker)] + marker
    return text


async def get_memory_context_text(
    db: AsyncSession,
    project_id: int,
    *,
    up_to_episode_no: int | None = None,
    character_keys: Iterable[str] | None = None,
    max_chars: int = 12000,
) -> str:
    context = await build_memory_context(
        db, project_id, up_to_episode_no=up_to_episode_no, character_keys=character_keys
    )
    return format_memory_context_text(context, max_chars=max_chars)


__all__ = [
    "MEMORY_CONTEXT_SCHEMA_VERSION",
    "ProjectMemoryDuplicateError",
    "ProjectMemoryError",
    "ProjectMemoryNotFoundError",
    "ProjectMemoryValidationError",
    "ProjectMemoryVersionConflictError",
    "build_memory_context",
    "create_character_bible",
    "create_episode_recap",
    "create_relationship_lock",
    "delete_character_bible",
    "delete_episode_recap",
    "delete_relationship_lock",
    "format_memory_context_text",
    "get_character_bible",
    "get_episode_recap",
    "get_memory_context_text",
    "get_relationship_lock",
    "list_character_bible_revisions",
    "list_character_bibles",
    "list_episode_recaps",
    "list_relationship_locks",
    "update_character_bible",
    "update_episode_recap",
    "update_relationship_lock",
]
