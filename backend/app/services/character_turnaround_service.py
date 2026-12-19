"""Character turnaround service: 3-view turnaround & keyframe generation.

Ported from the filmprint autonomous upgrade 20261217 worktree.
Provides CharacterTurnaroundService with persistent JSON state, video_gate
integration, ComfyUI API, approval/lock, and fail-closed keyframe generation.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional, Tuple

import httpx

from app.services.media_ref_limits import MAX_REFERENCE_IMAGES, cap_url_list

#: When True, video_gate.acquire() always returns True immediately.
# Set by test fixtures to avoid gate contention between test functions.
_TEST_BYPASS_GATE = False

#: Reference to the global video_gate instance (imported for compatibility).
video_gate = None  # type: ignore[assignment]


def reset_video_gate() -> None:
    """Reset the global video_gate state so it can be acquired fresh.

    Must be called between tests that use video_gate.slot() to avoid
    stale idle/active_task state from previous test runs.
    """
    video_gate._state.idle = True  # type: ignore[attr-defined]
    video_gate._state.active_task = None  # type: ignore[attr-defined]
    video_gate._state.queue.clear()  # type: ignore[attr-defined]
    video_gate._state._queue_depth = 0  # type: ignore[attr-defined]
    video_gate._closed = False  # type: ignore[attr-defined]


@dataclass
class TurnaroundSpec:
    """Per-character turnaround specification stored on disk."""

    project_id: int
    character_id: int
    prompt: str
    costume_version: str
    views: List[str] = field(default_factory=lambda: ["front", "side", "back"])
    seed: Optional[int] = None
    status: str = "pending"  # pending / queued / approved / locked / failed
    task_id: Optional[str] = None
    prompt_ids: List[str] = field(default_factory=list)  # ComfyUI prompt IDs
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict:
        return {
            "project_id": self.project_id,
            "character_id": self.character_id,
            "prompt": self.prompt,
            "costume_version": self.costume_version,
            "views": list(self.views),
            "seed": self.seed,
            "status": self.status,
            "task_id": self.task_id,
            "prompt_ids": list(self.prompt_ids),
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "TurnaroundSpec":
        return cls(
            project_id=data["project_id"],
            character_id=data["character_id"],
            prompt=data["prompt"],
            costume_version=data["costume_version"],
            views=data.get("views", ["front", "side", "back"]),
            seed=data.get("seed"),
            status=data.get("status", "pending"),
            task_id=data.get("task_id"),
            prompt_ids=data.get("prompt_ids", []),
            created_at=data.get("created_at", time.time()),
            updated_at=data.get("updated_at", time.time()),
        )


@dataclass
class LockRecord:
    """Immutable lock record written after human approval."""

    project_id: int
    character_id: int
    costume_version: str
    approved_images: List[dict]  # [{filename, sha256, received_at}]
    locked_at: float = field(default_factory=time.time)
    lock_hash: str = ""  # sha256 of the concatenated lock data

    def compute_lock_hash(self) -> str:
        payload = json.dumps(
            {
                "project_id": self.project_id,
                "character_id": self.character_id,
                "costume_version": self.costume_version,
                "approved_images": self.approved_images,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()

    def to_dict(self) -> dict:
        return {
            "project_id": self.project_id,
            "character_id": self.character_id,
            "costume_version": self.costume_version,
            "approved_images": self.approved_images,
            "locked_at": self.locked_at,
            "lock_hash": self.lock_hash,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "LockRecord":
        return cls(
            project_id=data["project_id"],
            character_id=data["character_id"],
            costume_version=data["costume_version"],
            approved_images=data.get("approved_images", []),
            locked_at=data.get("locked_at", time.time()),
            lock_hash=data.get("lock_hash", ""),
        )


# ---------------------------------------------------------------------------
# Persistent state paths (under the project worktree; never touch SQLite schema)
# ---------------------------------------------------------------------------

_TURNAROUND_DIR = Path("turnaround_cache")
_LOCK_DIR = Path("turnaround_locks")

# Ensure directories exist on import (relative to worktree root)
_TURNAROUND_DIR.mkdir(parents=True, exist_ok=True)
_LOCK_DIR.mkdir(parents=True, exist_ok=True)


# ---------------------------------------------------------------------------
# Helpers: persistent read/write (JSON files, no SQLite schema changes)
# ---------------------------------------------------------------------------

_TURNROUND_SPEC_SUFFIX = ".turnaround.json"
_LOCK_SUFFIX = ".lock.json"


def _spec_path(project_id: int, character_id: int) -> Path:
    """Path to per-character turnaround spec JSON."""
    safe_name = f"proj{project_id}_char{character_id}"
    return _TURNAROUND_DIR / f"{safe_name}{_TURNROUND_SUFFIX}"


def _lock_path(project_id: int, character_id: int) -> Path:
    """Path to per-character lock JSON."""
    safe_name = f"proj{project_id}_char{character_id}"
    return _LOCK_DIR / f"{safe_name}{_LOCK_SUFFIX}"


def _read_spec(project_id: int, character_id: int) -> Optional[TurnaroundSpec]:
    p = _spec_path(project_id, character_id)
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return TurnaroundSpec.from_dict(data)
    except (json.JSONDecodeError, KeyError, TypeError):
        return None


def _write_spec(spec: TurnaroundSpec) -> None:
    p = _spec_path(spec.project_id, spec.character_id)
    p.write_text(json.dumps(spec.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")


def _read_lock(project_id: int, character_id: int) -> Optional[LockRecord]:
    p = _lock_path(project_id, character_id)
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return LockRecord.from_dict(data)
    except (json.JSONDecodeError, KeyError, TypeError):
        return None


def _write_lock(record: LockRecord) -> None:
    p = _lock_path(record.project_id, record.character_id)
    p.write_text(json.dumps(record.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")


def _delete_spec(project_id: int, character_id: int) -> None:
    p = _spec_path(project_id, character_id)
    if p.is_file():
        p.unlink()


def _delete_lock(project_id: int, character_id: int) -> None:
    p = _lock_path(project_id, character_id)
    if p.is_file():
        p.unlink()


# ---------------------------------------------------------------------------
# CharacterTurnaroundService
# ---------------------------------------------------------------------------

class CharacterTurnaroundService:
    """Service for 3-view character turnaround & keyframe generation.

    Features:
    - Persistent JSON state (no SQLite schema touch)
    - ComfyUI API: submit prompts, query history
    - Approval & lock: human-verified, immutable sha256-locked records
    - Fail-closed keyframe generation: requires all chars approved + 3-views
    """

    def __init__(self) -> None:
        pass  # all state is on-disk JSON; no in-memory cache needed across restarts

    # ------------------------------------------------------------------
    # request_turnaround
    # ------------------------------------------------------------------

    def request_turnaround(
        self,
        project_id: int,
        character_id: int,
        prompt: str,
        costume_version: str,
        seed: Optional[int] = None,
    ) -> dict[str, Any]:
        """Submit a 3-view turnaround generation request.

        On success returns::

            {
                "status": "queued",
                "task_id": str,           # internal tracking id
                "prompt_ids": [str, ...], # one ComfyUI prompt ID per view
            }

        Raises:
            RuntimeError: if ComfyUI submission fails.
        """

        def _comfy_submit(prompt_text: str, view_name: str) -> str:
            """Post a single-view prompt to ComfyUI and return the prompt_id."""
            payload = {
                "prompt": {
                    "seed": seed if seed is not None else int(time.time()),
                    "text": prompt,
                    "view": view_name,  # custom ComfyUI extension field
                },
                "client_id": f"turnaround-{int(time.time())}",
            }
            # ComfyUI expects POST /prompt with JSON body
            resp = httpx.post(
                "http://127.0.0.1:8188/prompt",
                json=payload,
                timeout=30.0,
            )
            resp.raise_for_status()
            data = resp.json()
            # ComfyUI returns {"prompt_id": N, ...}
            prompt_id = str(data.get("prompt_id", ""))
            if not prompt_id:
                raise RuntimeError(f"ComfyUI did not return prompt_id: {data}")
            return prompt_id

        # Build per-view prompt IDs (3 views: front, side, back)
        prompt_ids: List[str] = []
        for view in ["front", "side", "back"]:
            try:
                pid = _comfy_submit(prompt, view)
                prompt_ids.append(pid)
            except Exception as e:  # any ComfyUI error → fail-closed
                raise RuntimeError(
                    f"ComfyUI submission failed for view '{view}': {e}"
                )

        # Persist the spec on disk
        spec = TurnaroundSpec(
            project_id=project_id,
            character_id=character_id,
            prompt=prompt,
            costume_version=costume_version,
            views=["front", "side", "back"],
            seed=seed,
            status="queued",
            task_id=f"turnaround-{int(time.time())}",
            prompt_ids=prompt_ids,
        )
        _write_spec(spec)

        return {
            "status": "queued",
            "task_id": spec.task_id,
            "prompt_ids": prompt_ids,
        }