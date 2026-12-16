"""Non-destructive multi-track timeline service (KNIFE-12).

Clean-room scope (ARCREEL_GAP_MATRIX #11/#12/#13/#14,
DEPENDENCY_GRAPH section 4):

- Named edit cuts per project (``rough_cut``, ``directors_cut``, ...) with
  one optimistic-lock document revision per cut. Every cut/clip mutation
  carries ``expected_version`` and bumps the cut version, so two editors
  (human or Agent) can never silently overwrite each other's timeline.
- Multi-track clips (video / audio / music / subtitle, 1-based track index
  per kind) as *non-destructive references*: clips store opaque media/shot/
  clip identities, the source revision they were cut from, and source
  in/out + timeline placement in milliseconds. No source file is ever
  opened, copied or modified by this service.
- Export pinning contract: ``pin_timeline_cut`` freezes the exact cut
  revision into an immutable ``TimelinePin`` manifest + SHA-256 digest.
  KNIFE-14 studio assembly/export must consume pins, not live cuts, so an
  export re-run reproduces the pinned segment versions and in/out points
  regardless of later editing (see ``services/ffmpeg_compose.py`` /
  ``services/drama/episode_compose.py``, which today assemble from live
  rows and are intentionally left untouched by this knife).

Boundaries: ``project_id`` is ``drama_projects.id`` (the unified project
key). Authorization is the caller's job via existing project-access
helpers before mutating calls. Transactions belong to the caller:
functions flush but never commit. Pins are write-once - there is
deliberately no update/delete API for them, and a cut that has pins cannot
be deleted.
"""

from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models_drama import DramaProject
from app.models_timeline_v3 import TRACK_KINDS, TimelineClip, TimelineCut, TimelinePin

PIN_SCHEMA_VERSION = 1

_CUT_NAME_RE = re.compile(r"[a-z][a-z0-9_]{0,63}\Z")
_TRANSITION_RE = re.compile(r"[a-z][a-z0-9_-]{0,31}\Z")
_MAX_TITLE_LEN = 200
_MAX_TEXT_LEN = 2000
_MAX_MEDIA_REF_LEN = 512
_MAX_REF_LEN = 128
_MAX_SOURCE_VERSION_LEN = 128


class TimelineError(Exception):
    """Base error with a stable machine-readable ``code`` for API layers."""

    code = "TIMELINE_ERROR"

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        if code:
            self.code = code


class TimelineNotFoundError(TimelineError, LookupError):
    code = "TIMELINE_NOT_FOUND"


class TimelineDuplicateError(TimelineError):
    code = "TIMELINE_DUPLICATE"


class TimelineValidationError(TimelineError, ValueError):
    code = "TIMELINE_VALIDATION"


class TimelineOverlapError(TimelineValidationError):
    """An enabled clip would overlap another enabled clip on the same track."""

    code = "TIMELINE_OVERLAP_CONFLICT"


class TimelineCutPinnedError(TimelineError):
    """Delete refused because export pins reference this cut."""

    code = "TIMELINE_CUT_PINNED"


class TimelineVersionConflictError(TimelineError):
    """Optimistic-lock failure; carries both versions for caller handling."""

    code = "TIMELINE_VERSION_CONFLICT"

    def __init__(self, message: str, *, expected_version: int, current_version: int) -> None:
        super().__init__(message)
        self.expected_version = expected_version
        self.current_version = current_version


# ---------------------------------------------------------------------------
# validation helpers
# ---------------------------------------------------------------------------

def _clean_cut_name(value: Any) -> str:
    if not isinstance(value, str):
        raise TimelineValidationError("cut name must be a string")
    name = value.strip()
    if not _CUT_NAME_RE.fullmatch(name):
        raise TimelineValidationError(
            "cut name must be 1..64 chars: lowercase letter followed by lowercase letters, digits or '_'"
        )
    return name


def _clean_text(value: Any, field: str, *, max_len: int, allow_empty: bool = True) -> str:
    if not isinstance(value, str):
        raise TimelineValidationError(f"{field} must be a string")
    text = value.strip()
    if not allow_empty and not text:
        raise TimelineValidationError(f"{field} must not be empty")
    if len(text) > max_len:
        raise TimelineValidationError(f"{field} must be at most {max_len} characters")
    return text


def _require_int(value: Any, field: str, *, minimum: int) -> int:
    if type(value) is not int or value < minimum:
        raise TimelineValidationError(f"{field} must be an integer >= {minimum}")
    return value


def _validate_expected_version(value: Any) -> int:
    return _require_int(value, "expected_version", minimum=1)


def _check_version(cut: TimelineCut, expected_version: Any) -> int:
    expected = _validate_expected_version(expected_version)
    if int(cut.version) != expected:
        raise TimelineVersionConflictError(
            f"stale cut version: expected {expected}, current {cut.version}; reload and retry",
            expected_version=expected,
            current_version=int(cut.version),
        )
    return expected


def _clean_track_kind(value: Any) -> str:
    if value not in TRACK_KINDS:
        raise TimelineValidationError(f"track_kind must be one of {list(TRACK_KINDS)}")
    return str(value)


def _clean_properties(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise TimelineValidationError("properties must be an object")
    try:
        json.dumps(value)
    except (TypeError, ValueError) as exc:
        raise TimelineValidationError("properties must be JSON-serializable") from exc
    return deepcopy(value)


def _clean_clip_state(state: dict[str, Any]) -> dict[str, Any]:
    """Validate (and normalize) a complete candidate clip state."""
    cleaned: dict[str, Any] = {}
    cleaned["track_kind"] = _clean_track_kind(state.get("track_kind"))
    cleaned["track_index"] = _require_int(state.get("track_index"), "track_index", minimum=1)
    cleaned["media_ref"] = _clean_text(state.get("media_ref") or "", "media_ref", max_len=_MAX_MEDIA_REF_LEN)
    cleaned["shot_ref"] = _clean_text(state.get("shot_ref") or "", "shot_ref", max_len=_MAX_REF_LEN)
    cleaned["clip_ref"] = _clean_text(state.get("clip_ref") or "", "clip_ref", max_len=_MAX_REF_LEN)
    if not (cleaned["media_ref"] or cleaned["shot_ref"] or cleaned["clip_ref"]):
        raise TimelineValidationError("clip requires at least one of media_ref, shot_ref or clip_ref")
    cleaned["source_version"] = _clean_text(
        state.get("source_version") or "", "source_version", max_len=_MAX_SOURCE_VERSION_LEN
    )
    source_in = _require_int(state.get("source_in_ms"), "source_in_ms", minimum=0)
    source_out = _require_int(state.get("source_out_ms"), "source_out_ms", minimum=0)
    if source_out <= source_in:
        raise TimelineValidationError("source_out_ms must be greater than source_in_ms")
    cleaned["source_in_ms"] = source_in
    cleaned["source_out_ms"] = source_out
    cleaned["timeline_start_ms"] = _require_int(
        state.get("timeline_start_ms"), "timeline_start_ms", minimum=0
    )
    transition = state.get("transition")
    if not isinstance(transition, str) or not _TRANSITION_RE.fullmatch(transition.strip()):
        raise TimelineValidationError("transition must be a lowercase slug of at most 32 chars")
    cleaned["transition"] = transition.strip()
    duration = source_out - source_in
    trans_dur = _require_int(state.get("transition_duration_ms"), "transition_duration_ms", minimum=0)
    if trans_dur > duration:
        raise TimelineValidationError("transition_duration_ms must not exceed the clip duration")
    if cleaned["transition"] in ("cut", "none") and trans_dur != 0:
        raise TimelineValidationError(f"transition {cleaned['transition']!r} must have zero duration")
    cleaned["transition_duration_ms"] = trans_dur
    cleaned["label"] = _clean_text(state.get("label") or "", "label", max_len=_MAX_TITLE_LEN)
    enabled = state.get("enabled")
    if not isinstance(enabled, bool):
        raise TimelineValidationError("enabled must be a boolean")
    cleaned["enabled"] = enabled
    cleaned["properties"] = _clean_properties(state.get("properties"))
    return cleaned


async def _require_project(db: AsyncSession, project_id: Any) -> DramaProject:
    project = await db.get(DramaProject, _require_int(project_id, "project_id", minimum=1))
    if project is None:
        raise TimelineNotFoundError(f"project {project_id} not found")
    return project


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


# ---------------------------------------------------------------------------
# serializers (plain dicts, JSON deep-copied away from ORM state)
# ---------------------------------------------------------------------------

def _cut_out(row: TimelineCut) -> dict[str, Any]:
    return {
        "id": row.id,
        "project_id": row.project_id,
        "name": row.name,
        "title": row.title or "",
        "description": row.description or "",
        "version": int(row.version),
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }


def _clip_out(row: TimelineClip) -> dict[str, Any]:
    return {
        "id": row.id,
        "cut_id": row.cut_id,
        "track_kind": row.track_kind,
        "track_index": int(row.track_index),
        "media_ref": row.media_ref or "",
        "shot_ref": row.shot_ref or "",
        "clip_ref": row.clip_ref or "",
        "source_version": row.source_version or "",
        "source_in_ms": int(row.source_in_ms),
        "source_out_ms": int(row.source_out_ms),
        "duration_ms": int(row.source_out_ms) - int(row.source_in_ms),
        "timeline_start_ms": int(row.timeline_start_ms),
        "timeline_end_ms": int(row.timeline_start_ms) + int(row.source_out_ms) - int(row.source_in_ms),
        "transition": row.transition or "cut",
        "transition_duration_ms": int(row.transition_duration_ms),
        "label": row.label or "",
        "enabled": bool(row.enabled),
        "properties": deepcopy(row.properties or {}),
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }


def _pin_out(row: TimelinePin) -> dict[str, Any]:
    return {
        "id": row.id,
        "project_id": row.project_id,
        "cut_id": row.cut_id,
        "cut_name": row.cut_name,
        "cut_version": int(row.cut_version),
        "label": row.label or "",
        "manifest": deepcopy(row.manifest or {}),
        "digest": row.digest,
        "created_at": _iso(row.created_at),
    }


# ---------------------------------------------------------------------------
# cut loading / overlap checking
# ---------------------------------------------------------------------------

async def _load_cut(
    db: AsyncSession, project_id: int, name: str, *, lock: bool = False
) -> TimelineCut | None:
    stmt = select(TimelineCut).where(
        TimelineCut.project_id == project_id, TimelineCut.name == name
    )
    if lock:
        stmt = stmt.with_for_update()
    return await db.scalar(stmt)


async def _require_cut(
    db: AsyncSession, project_id: int, name: str, *, lock: bool = False
) -> TimelineCut:
    cut = await _load_cut(db, project_id, name, lock=lock)
    if cut is None:
        raise TimelineNotFoundError(f"timeline cut {name!r} not found in project {project_id}")
    return cut


async def _assert_no_overlap(
    db: AsyncSession, cut_id: int, state: dict[str, Any], *, exclude_clip_id: int | None = None
) -> None:
    """Enabled clips on the same track must not overlap in timeline time.

    Intervals are half-open [start, start+duration): touching at a boundary
    is allowed. Disabled clips are exempt (they model parked alternatives),
    and different tracks may freely overlap (picture-in-picture, music bed).
    """
    if not state["enabled"]:
        return
    cand_start = state["timeline_start_ms"]
    cand_end = cand_start + (state["source_out_ms"] - state["source_in_ms"])
    stmt = select(TimelineClip).where(
        TimelineClip.cut_id == cut_id,
        TimelineClip.track_kind == state["track_kind"],
        TimelineClip.track_index == state["track_index"],
        TimelineClip.enabled.is_(True),
    )
    if exclude_clip_id is not None:
        stmt = stmt.where(TimelineClip.id != exclude_clip_id)
    for other in (await db.scalars(stmt)).all():
        other_start = int(other.timeline_start_ms)
        other_end = other_start + int(other.source_out_ms) - int(other.source_in_ms)
        if cand_start < other_end and other_start < cand_end:
            raise TimelineOverlapError(
                f"clip would overlap clip {other.id} on track "
                f"{state['track_kind']}:{state['track_index']} "
                f"([{other_start}, {other_end}) vs [{cand_start}, {cand_end}))"
            )


def _bump(cut: TimelineCut, actor_id: int | None) -> None:
    cut.version = int(cut.version) + 1
    cut.updated_by = actor_id


# ---------------------------------------------------------------------------
# Named cuts: CRUD + copy/branch
# ---------------------------------------------------------------------------

async def get_timeline_cut(db: AsyncSession, project_id: int, name: str) -> TimelineCut | None:
    return await _load_cut(db, project_id, _clean_cut_name(name))


async def list_timeline_cuts(db: AsyncSession, project_id: int) -> list[TimelineCut]:
    await _require_project(db, project_id)
    return list(
        (
            await db.scalars(
                select(TimelineCut)
                .where(TimelineCut.project_id == project_id)
                .order_by(TimelineCut.name)
            )
        ).all()
    )


async def create_timeline_cut(
    db: AsyncSession,
    project_id: int,
    *,
    name: str,
    title: str = "",
    description: str = "",
    actor_id: int | None = None,
) -> TimelineCut:
    project = await _require_project(db, project_id)
    slug = _clean_cut_name(name)
    existing = await db.scalar(
        select(TimelineCut.id).where(
            TimelineCut.project_id == project.id, TimelineCut.name == slug
        )
    )
    if existing is not None:
        raise TimelineDuplicateError(f"timeline cut {slug!r} already exists in project {project.id}")
    row = TimelineCut(
        project_id=project.id,
        name=slug,
        title=_clean_text(title, "title", max_len=_MAX_TITLE_LEN),
        description=_clean_text(description, "description", max_len=_MAX_TEXT_LEN),
        version=1,
        created_by=actor_id,
        updated_by=actor_id,
    )
    try:
        async with db.begin_nested():
            db.add(row)
            await db.flush()
    except IntegrityError as exc:
        raise TimelineDuplicateError(
            f"timeline cut {slug!r} already exists in project {project.id}"
        ) from exc
    return row


async def update_timeline_cut(
    db: AsyncSession,
    project_id: int,
    name: str,
    *,
    expected_version: int,
    title: str | None = None,
    description: str | None = None,
    actor_id: int | None = None,
) -> TimelineCut:
    """Partial cut-metadata update. The slug ``name`` is immutable by design."""
    _validate_expected_version(expected_version)
    cut = await _require_cut(db, project_id, _clean_cut_name(name), lock=True)
    _check_version(cut, expected_version)
    if title is not None:
        cut.title = _clean_text(title, "title", max_len=_MAX_TITLE_LEN)
    if description is not None:
        cut.description = _clean_text(description, "description", max_len=_MAX_TEXT_LEN)
    _bump(cut, actor_id)
    await db.flush()
    return cut


async def delete_timeline_cut(
    db: AsyncSession, project_id: int, name: str, *, expected_version: int
) -> bool:
    """Delete a cut and its clips. Refused while export pins reference it."""
    _validate_expected_version(expected_version)
    cut = await _require_cut(db, project_id, _clean_cut_name(name), lock=True)
    _check_version(cut, expected_version)
    pinned = await db.scalar(select(TimelinePin.id).where(TimelinePin.cut_id == cut.id))
    if pinned is not None:
        raise TimelineCutPinnedError(
            f"timeline cut {cut.name!r} has export pins and cannot be deleted"
        )
    await db.delete(cut)
    await db.flush()
    return True


async def copy_timeline_cut(
    db: AsyncSession,
    project_id: int,
    *,
    source_name: str,
    new_name: str,
    new_title: str = "",
    expected_source_version: int | None = None,
    actor_id: int | None = None,
) -> TimelineCut:
    """Branch a cut: deep-copy every clip into a new named cut at version 1.

    The source cut is read-only here (its version does not change). Pass
    ``expected_source_version`` to fail with a version conflict instead of
    branching from a source revision you did not intend.
    """
    project = await _require_project(db, project_id)
    source = await _require_cut(db, project.id, _clean_cut_name(source_name))
    if expected_source_version is not None:
        _check_version(source, expected_source_version)
    slug = _clean_cut_name(new_name)
    existing = await db.scalar(
        select(TimelineCut.id).where(
            TimelineCut.project_id == project.id, TimelineCut.name == slug
        )
    )
    if existing is not None:
        raise TimelineDuplicateError(f"timeline cut {slug!r} already exists in project {project.id}")
    source_clips = list(
        (await db.scalars(select(TimelineClip).where(TimelineClip.cut_id == source.id).order_by(TimelineClip.id))).all()
    )
    row = TimelineCut(
        project_id=project.id,
        name=slug,
        title=_clean_text(new_title, "new_title", max_len=_MAX_TITLE_LEN),
        description=source.description or "",
        version=1,
        created_by=actor_id,
        updated_by=actor_id,
    )
    try:
        async with db.begin_nested():
            db.add(row)
            await db.flush()
            for clip in source_clips:
                db.add(
                    TimelineClip(
                        cut_id=row.id,
                        track_kind=clip.track_kind,
                        track_index=int(clip.track_index),
                        media_ref=clip.media_ref or "",
                        shot_ref=clip.shot_ref or "",
                        clip_ref=clip.clip_ref or "",
                        source_version=clip.source_version or "",
                        source_in_ms=int(clip.source_in_ms),
                        source_out_ms=int(clip.source_out_ms),
                        timeline_start_ms=int(clip.timeline_start_ms),
                        transition=clip.transition or "cut",
                        transition_duration_ms=int(clip.transition_duration_ms),
                        label=clip.label or "",
                        enabled=bool(clip.enabled),
                        properties=deepcopy(clip.properties or {}),
                    )
                )
            await db.flush()
    except IntegrityError as exc:
        raise TimelineDuplicateError(
            f"timeline cut {slug!r} already exists in project {project.id}"
        ) from exc
    return row


# ---------------------------------------------------------------------------
# Clips: non-destructive multi-track segments
# ---------------------------------------------------------------------------

async def get_timeline_clip(
    db: AsyncSession, project_id: int, cut_name: str, clip_id: int
) -> TimelineClip | None:
    cut = await _load_cut(db, project_id, _clean_cut_name(cut_name))
    if cut is None:
        return None
    return await db.scalar(
        select(TimelineClip).where(TimelineClip.cut_id == cut.id, TimelineClip.id == clip_id)
    )


async def list_timeline_clips(
    db: AsyncSession,
    project_id: int,
    cut_name: str,
    *,
    track_kind: str | None = None,
    track_index: int | None = None,
) -> list[TimelineClip]:
    cut = await _require_cut(db, project_id, _clean_cut_name(cut_name))
    stmt = select(TimelineClip).where(TimelineClip.cut_id == cut.id)
    if track_kind is not None:
        stmt = stmt.where(TimelineClip.track_kind == _clean_track_kind(track_kind))
    if track_index is not None:
        stmt = stmt.where(
            TimelineClip.track_index == _require_int(track_index, "track_index", minimum=1)
        )
    stmt = stmt.order_by(
        TimelineClip.track_kind, TimelineClip.track_index, TimelineClip.timeline_start_ms, TimelineClip.id
    )
    return list((await db.scalars(stmt)).all())


async def create_timeline_clip(
    db: AsyncSession,
    project_id: int,
    cut_name: str,
    *,
    expected_version: int,
    track_kind: str,
    source_in_ms: int,
    source_out_ms: int,
    timeline_start_ms: int,
    track_index: int = 1,
    media_ref: str = "",
    shot_ref: str = "",
    clip_ref: str = "",
    source_version: str = "",
    transition: str = "cut",
    transition_duration_ms: int = 0,
    label: str = "",
    enabled: bool = True,
    properties: Any = None,
    actor_id: int | None = None,
) -> TimelineClip:
    _validate_expected_version(expected_version)
    cut = await _require_cut(db, project_id, _clean_cut_name(cut_name), lock=True)
    _check_version(cut, expected_version)
    state = _clean_clip_state(
        {
            "track_kind": track_kind,
            "track_index": track_index,
            "media_ref": media_ref,
            "shot_ref": shot_ref,
            "clip_ref": clip_ref,
            "source_version": source_version,
            "source_in_ms": source_in_ms,
            "source_out_ms": source_out_ms,
            "timeline_start_ms": timeline_start_ms,
            "transition": transition,
            "transition_duration_ms": transition_duration_ms,
            "label": label,
            "enabled": enabled,
            "properties": properties,
        }
    )
    await _assert_no_overlap(db, cut.id, state)
    row = TimelineClip(cut_id=cut.id, **state)
    db.add(row)
    _bump(cut, actor_id)
    await db.flush()
    return row


async def _load_clip_in_cut(
    db: AsyncSession, cut: TimelineCut, clip_id: int
) -> TimelineClip:
    clip = await db.scalar(
        select(TimelineClip).where(TimelineClip.cut_id == cut.id, TimelineClip.id == clip_id)
    )
    if clip is None:
        raise TimelineNotFoundError(f"clip {clip_id} not found in cut {cut.name!r}")
    return clip


async def update_timeline_clip(
    db: AsyncSession,
    project_id: int,
    cut_name: str,
    clip_id: int,
    *,
    expected_version: int,
    track_kind: str | None = None,
    track_index: int | None = None,
    media_ref: str | None = None,
    shot_ref: str | None = None,
    clip_ref: str | None = None,
    source_version: str | None = None,
    source_in_ms: int | None = None,
    source_out_ms: int | None = None,
    timeline_start_ms: int | None = None,
    transition: str | None = None,
    transition_duration_ms: int | None = None,
    label: str | None = None,
    enabled: bool | None = None,
    properties: Any = None,
    actor_id: int | None = None,
) -> TimelineClip:
    """Partial clip update; ``None`` fields keep their current values."""
    _validate_expected_version(expected_version)
    cut = await _require_cut(db, project_id, _clean_cut_name(cut_name), lock=True)
    _check_version(cut, expected_version)
    clip = await _load_clip_in_cut(db, cut, clip_id)
    state = {
        "track_kind": clip.track_kind,
        "track_index": int(clip.track_index),
        "media_ref": clip.media_ref or "",
        "shot_ref": clip.shot_ref or "",
        "clip_ref": clip.clip_ref or "",
        "source_version": clip.source_version or "",
        "source_in_ms": int(clip.source_in_ms),
        "source_out_ms": int(clip.source_out_ms),
        "timeline_start_ms": int(clip.timeline_start_ms),
        "transition": clip.transition or "cut",
        "transition_duration_ms": int(clip.transition_duration_ms),
        "label": clip.label or "",
        "enabled": bool(clip.enabled),
        "properties": deepcopy(clip.properties or {}),
    }
    for field, value in (
        ("track_kind", track_kind),
        ("track_index", track_index),
        ("media_ref", media_ref),
        ("shot_ref", shot_ref),
        ("clip_ref", clip_ref),
        ("source_version", source_version),
        ("source_in_ms", source_in_ms),
        ("source_out_ms", source_out_ms),
        ("timeline_start_ms", timeline_start_ms),
        ("transition", transition),
        ("transition_duration_ms", transition_duration_ms),
        ("label", label),
        ("enabled", enabled),
        ("properties", properties),
    ):
        if value is not None:
            state[field] = value
    cleaned = _clean_clip_state(state)
    await _assert_no_overlap(db, cut.id, cleaned, exclude_clip_id=clip.id)
    for field, value in cleaned.items():
        setattr(clip, field, value)
    _bump(cut, actor_id)
    await db.flush()
    return clip


async def delete_timeline_clip(
    db: AsyncSession,
    project_id: int,
    cut_name: str,
    clip_id: int,
    *,
    expected_version: int,
    actor_id: int | None = None,
) -> bool:
    _validate_expected_version(expected_version)
    cut = await _require_cut(db, project_id, _clean_cut_name(cut_name), lock=True)
    _check_version(cut, expected_version)
    clip = await _load_clip_in_cut(db, cut, clip_id)
    await db.delete(clip)
    _bump(cut, actor_id)
    await db.flush()
    return True


# ---------------------------------------------------------------------------
# Export pinning contract (immutable; consumed by KNIFE-14 assembly/export)
# ---------------------------------------------------------------------------

def compute_pin_digest(manifest: dict[str, Any]) -> str:
    """SHA-256 over the canonical JSON encoding of a pin manifest."""
    canonical = json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _manifest_clip(row: TimelineClip) -> dict[str, Any]:
    clip = _clip_out(row)
    for volatile in ("id", "cut_id", "created_at", "updated_at"):
        clip.pop(volatile, None)
    return clip


def _build_manifest(cut: TimelineCut, clips: list[TimelineClip]) -> dict[str, Any]:
    manifest_clips = [_manifest_clip(row) for row in clips]

    def sort_key(clip: dict[str, Any]) -> tuple[Any, ...]:
        return (
            int(clip["timeline_start_ms"]),
            str(clip["track_kind"]),
            int(clip["track_index"]),
            str(clip["media_ref"]),
            str(clip["shot_ref"]),
            str(clip["clip_ref"]),
            str(clip["label"]),
            int(clip["source_in_ms"]),
            json.dumps(clip["properties"], sort_keys=True, ensure_ascii=False),
        )

    manifest_clips.sort(key=sort_key)
    return {
        "schema_version": PIN_SCHEMA_VERSION,
        "project_id": int(cut.project_id),
        "cut_name": cut.name,
        "cut_version": int(cut.version),
        "clip_count": len(manifest_clips),
        "clips": manifest_clips,
    }


async def pin_timeline_cut(
    db: AsyncSession,
    project_id: int,
    cut_name: str,
    *,
    expected_version: int,
    label: str = "",
    actor_id: int | None = None,
) -> TimelinePin:
    """Freeze the cut at ``expected_version`` into an immutable export pin.

    Pinning does not bump the cut version (it is not an edit). Re-pinning
    the same cut revision yields the identical manifest and digest, so an
    export re-run is byte-stable; editing the cut afterwards can never
    change an existing pin.
    """
    _validate_expected_version(expected_version)
    cut = await _require_cut(db, project_id, _clean_cut_name(cut_name), lock=True)
    _check_version(cut, expected_version)
    clips = list(
        (await db.scalars(select(TimelineClip).where(TimelineClip.cut_id == cut.id).order_by(TimelineClip.id))).all()
    )
    manifest = _build_manifest(cut, clips)
    row = TimelinePin(
        project_id=int(cut.project_id),
        cut_id=cut.id,
        cut_name=cut.name,
        cut_version=int(cut.version),
        label=_clean_text(label, "label", max_len=_MAX_TITLE_LEN),
        manifest=manifest,
        digest=compute_pin_digest(manifest),
        created_by=actor_id,
    )
    db.add(row)
    await db.flush()
    return row


async def get_timeline_pin(db: AsyncSession, project_id: int, pin_id: int) -> TimelinePin | None:
    return await db.scalar(
        select(TimelinePin).where(TimelinePin.project_id == project_id, TimelinePin.id == pin_id)
    )


async def list_timeline_pins(
    db: AsyncSession, project_id: int, *, cut_name: str | None = None
) -> list[TimelinePin]:
    await _require_project(db, project_id)
    stmt = select(TimelinePin).where(TimelinePin.project_id == project_id)
    if cut_name is not None:
        cut = await _require_cut(db, project_id, _clean_cut_name(cut_name))
        stmt = stmt.where(TimelinePin.cut_id == cut.id)
    return list((await db.scalars(stmt.order_by(TimelinePin.id))).all())


def verify_timeline_pin(pin: TimelinePin) -> bool:
    """Recompute the digest from the stored manifest (tamper detection)."""
    return compute_pin_digest(pin.manifest or {}) == pin.digest


async def verify_timeline_pin_by_id(db: AsyncSession, project_id: int, pin_id: int) -> bool:
    pin = await get_timeline_pin(db, project_id, pin_id)
    if pin is None:
        raise TimelineNotFoundError(f"timeline pin {pin_id} not found in project {project_id}")
    return verify_timeline_pin(pin)


__all__ = [
    "PIN_SCHEMA_VERSION",
    "TimelineClip",
    "TimelineCut",
    "TimelineCutPinnedError",
    "TimelineDuplicateError",
    "TimelineError",
    "TimelineNotFoundError",
    "TimelineOverlapError",
    "TimelinePin",
    "TimelineValidationError",
    "TimelineVersionConflictError",
    "compute_pin_digest",
    "copy_timeline_cut",
    "create_timeline_clip",
    "create_timeline_cut",
    "delete_timeline_clip",
    "delete_timeline_cut",
    "get_timeline_clip",
    "get_timeline_cut",
    "get_timeline_pin",
    "list_timeline_clips",
    "list_timeline_cuts",
    "list_timeline_pins",
    "pin_timeline_cut",
    "update_timeline_clip",
    "update_timeline_cut",
    "verify_timeline_pin",
    "verify_timeline_pin_by_id",
]
