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
    return _TURNAROUND_DIR / f"{safe_name}{_TURNROUND_SPEC_SUFFIX}"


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


_COMFY_BASE_URL = "http://127.0.0.1:8188"
_HEX64 = frozenset("0123456789abcdefABCDEF")


def _comfy_post_prompt(prompt_body: dict, client_tag: str) -> str:
    """POST one prompt to ComfyUI and return its prompt_id (fail-closed)."""
    payload = {
        "prompt": prompt_body,
        "client_id": f"{client_tag}-{int(time.time())}",
    }
    resp = httpx.post(f"{_COMFY_BASE_URL}/prompt", json=payload, timeout=30.0)
    resp.raise_for_status()
    data = resp.json()
    prompt_id = str(data.get("prompt_id", ""))
    if not prompt_id:
        raise RuntimeError(f"ComfyUI did not return prompt_id: {data}")
    return prompt_id


def _extract_history_images(entry: Any) -> List[str]:
    """Collect output image names from one ComfyUI /history entry.

    Accepts the real ComfyUI shape (``outputs`` -> node -> ``images`` list of
    ``{filename, ...}``) and the simplified shape ``output.images`` as a
    mapping of filename -> metadata.
    """
    names: List[str] = []
    if not isinstance(entry, dict):
        return names
    for node_out in (entry.get("outputs") or {}).values():
        for img in (node_out or {}).get("images", []) or []:
            if isinstance(img, dict) and img.get("filename"):
                names.append(str(img["filename"]))
    images = (entry.get("output") or {}).get("images")
    if isinstance(images, dict):
        names.extend(str(k) for k in images)
    elif isinstance(images, list):
        for img in images:
            if isinstance(img, dict) and img.get("filename"):
                names.append(str(img["filename"]))
            elif isinstance(img, str):
                names.append(img)
    return names


def _find_spec_by_task_id(task_id: str) -> Optional[TurnaroundSpec]:
    for p in sorted(_TURNAROUND_DIR.glob(f"*{_TURNROUND_SPEC_SUFFIX}")):
        try:
            spec = TurnaroundSpec.from_dict(json.loads(p.read_text(encoding="utf-8")))
        except (json.JSONDecodeError, KeyError, TypeError, OSError):
            continue
        if spec.task_id == task_id:
            return spec
    return None


# ---------------------------------------------------------------------------
# Turnaround ComfyUI workflow (real /prompt API node graph)
# ---------------------------------------------------------------------------
#
# Live testing (FP_LIVE_DRAMA_01) showed the legacy stub body
# ``{"seed", "text", "view"}`` is not a ComfyUI node graph and ComfyUI
# answers POST /prompt with HTTP 500.  The turnaround now submits a real
# API-format workflow loaded from an in-repo template with the user-fixed
# 3-view defaults (2304x1536 @ 6 steps) injected per request.

#: Directory holding committed ComfyUI workflow templates (next to this file).
_TURNAROUND_WORKFLOW_DIR = (
    Path(__file__).resolve().parent
    / "director_modes"
    / "templates"
    / "comfyui_workflows"
)
#: Default template: MiniMax-H3-Image pDMD 6-step text-to-image.
_TURNAROUND_WORKFLOW_DEFAULT = "minimax-h3-image-pdmd-6step-t2i.json"
#: Env override for the workflow file -- the loader is never bound to a
#: single model path; point this at any UI-graph or API-format workflow.
_TURNAROUND_WORKFLOW_ENV = "FILMPRINT_TURNAROUND_WORKFLOW"

#: User-fixed turnaround defaults: full-body 3-view is always 2304x1536 @ 6 steps.
TURNAROUND_DEFAULT_WIDTH = 2304
TURNAROUND_DEFAULT_HEIGHT = 1536
TURNAROUND_DEFAULT_STEPS = 6

#: UI-graph-only node types (no class_type; must never reach /prompt).
_NON_EXECUTABLE_NODE_TYPES = frozenset({"MarkdownNote", "Note"})
#: UI virtual nodes (GetNode/SetNode) have no API-format representation.
_VIRTUAL_NODE_TYPES = frozenset({"GetNode", "SetNode"})
#: UI-only pseudo widgets that must be stripped from API inputs.
_PSEUDO_WIDGET_KEYS = frozenset({"control_after_generate"})


def _turnaround_workflow_path() -> Path:
    """Resolve the turnaround workflow file (env override wins)."""
    override = os.environ.get(_TURNAROUND_WORKFLOW_ENV, "").strip()
    if override:
        candidate = Path(override)
        if not candidate.is_absolute():
            candidate = _TURNAROUND_WORKFLOW_DIR / override
        return candidate
    return _TURNAROUND_WORKFLOW_DIR / _TURNAROUND_WORKFLOW_DEFAULT


def _load_workflow_json(path: Path) -> dict:
    """Load a ComfyUI workflow JSON (fail-closed on missing/invalid file)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as e:
        raise RuntimeError(f"turnaround workflow file not found: {path.name}") from e
    except (json.JSONDecodeError, OSError) as e:
        raise RuntimeError(f"turnaround workflow file unreadable: {path.name}") from e
    if not isinstance(data, dict):
        raise RuntimeError(f"turnaround workflow must be a JSON object: {path.name}")
    return data


def _workflow_to_api_nodes(data: dict) -> dict:
    """Normalize a workflow to the ComfyUI ``/prompt`` API node-map format.

    Accepts an API-format node map (``{"<id>": {"class_type", "inputs"}}``)
    or a ComfyUI UI graph export (``{"nodes": [...], "links": [...]}``) and
    returns an API-format node map.  Fail-closed: unsupported virtual nodes,
    unresolvable links, or zero executable nodes raise ``RuntimeError``.
    """
    if data and all(isinstance(v, dict) and "class_type" in v for v in data.values()):
        out: dict = {}
        for nid, node in data.items():
            inputs = node.get("inputs")
            if not isinstance(inputs, dict):
                raise RuntimeError(f"workflow node '{nid}' has no inputs mapping")
            out[str(nid)] = {
                "class_type": str(node["class_type"]),
                "inputs": {
                    str(k): v
                    for k, v in inputs.items()
                    if str(k) not in _PSEUDO_WIDGET_KEYS
                },
            }
        return out

    nodes = data.get("nodes")
    links = data.get("links")
    if not isinstance(nodes, list) or not isinstance(links, list):
        raise RuntimeError("unsupported workflow format (need UI graph or API node map)")

    link_src: dict = {}
    for link in links:
        if isinstance(link, list) and len(link) >= 4:
            link_src[int(link[0])] = (int(link[1]), int(link[2]))

    api: dict = {}
    for node in nodes:
        if not isinstance(node, dict):
            continue
        ntype = str(node.get("type", ""))
        if ntype in _NON_EXECUTABLE_NODE_TYPES:
            continue
        if ntype in _VIRTUAL_NODE_TYPES:
            raise RuntimeError(f"workflow uses unsupported virtual node '{ntype}'")
        if int(node.get("mode", 0)) != 0:
            continue  # muted/bypassed UI node: never execute
        named = node.get("widgets_values_named")
        if not isinstance(named, dict):
            named = {}
        inputs: dict = {}
        widget_slot = 0  # positional fallback over widget inputs
        for entry in node.get("inputs") or []:
            if not isinstance(entry, dict):
                continue
            link_id = entry.get("link")
            if link_id is not None:
                src = link_src.get(int(link_id))
                if src is None:
                    raise RuntimeError(f"workflow link {link_id} cannot be resolved")
                inputs[str(entry.get("name"))] = [str(src[0]), src[1]]
            elif entry.get("widget") is not None:
                wname = str((entry.get("widget") or {}).get("name") or entry.get("name"))
                if wname in named:
                    inputs[wname] = named[wname]
                else:
                    wvals = node.get("widgets_values") or []
                    if widget_slot < len(wvals):
                        inputs[wname] = wvals[widget_slot]
                widget_slot += 1
        api[str(node.get("id"))] = {
            "class_type": ntype,
            "inputs": {k: v for k, v in inputs.items() if k not in _PSEUDO_WIDGET_KEYS},
        }
    if not api:
        raise RuntimeError("workflow conversion produced no executable nodes")
    return api


def _inject_turnaround_params(
    nodes: dict,
    prompt: str,
    seed: int,
    *,
    width: int = TURNAROUND_DEFAULT_WIDTH,
    height: int = TURNAROUND_DEFAULT_HEIGHT,
    steps: int = TURNAROUND_DEFAULT_STEPS,
) -> dict:
    """Inject prompt/seed/size/steps into an API node map (fail-closed).

    Injection targets are located by widget-input name (``text``,
    ``noise_seed``/``seed``, ``width``+``height``, ``steps``) so the loader
    is not bound to one model or workflow layout.
    """
    text_node = seed_node = size_node = steps_node = None
    for nid in sorted(nodes):
        inputs = nodes[nid].get("inputs") or {}
        if text_node is None and "text" in inputs:
            text_node = nid
        if seed_node is None and ("noise_seed" in inputs or "seed" in inputs):
            seed_node = nid
        if size_node is None and "width" in inputs and "height" in inputs:
            size_node = nid
        if steps_node is None and "steps" in inputs:
            steps_node = nid

    missing: List[str] = []
    if text_node is None:
        missing.append("text")
    if seed_node is None:
        missing.append("noise_seed/seed")
    if size_node is None:
        missing.append("width/height")
    if steps_node is None:
        missing.append("steps")
    if missing:
        raise RuntimeError(
            f"turnaround workflow missing injection targets: {', '.join(missing)}"
        )

    nodes[text_node]["inputs"]["text"] = prompt
    seed_key = "noise_seed" if "noise_seed" in nodes[seed_node]["inputs"] else "seed"
    nodes[seed_node]["inputs"][seed_key] = int(seed)
    nodes[size_node]["inputs"]["width"] = int(width)
    nodes[size_node]["inputs"]["height"] = int(height)
    nodes[steps_node]["inputs"]["steps"] = int(steps)
    return nodes


def _build_turnaround_prompt_body(
    prompt: str,
    seed: int,
    *,
    width: int = TURNAROUND_DEFAULT_WIDTH,
    height: int = TURNAROUND_DEFAULT_HEIGHT,
    steps: int = TURNAROUND_DEFAULT_STEPS,
) -> dict:
    """Build the ComfyUI ``/prompt`` node-map body for one turnaround view."""
    data = _load_workflow_json(_turnaround_workflow_path())
    nodes = _workflow_to_api_nodes(data)
    return _inject_turnaround_params(
        nodes, prompt, seed, width=width, height=height, steps=steps
    )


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

        effective_seed = seed if seed is not None else int(time.time())

        # Build per-view prompt IDs (3 views: front, side, back).  Each view
        # submits a real ComfyUI API node-graph workflow; the view marker is
        # appended to the prompt so the three generations differ.
        prompt_ids: List[str] = []
        for view in ["front", "side", "back"]:
            try:
                body = _build_turnaround_prompt_body(
                    f"{prompt} ({view} view)", effective_seed
                )
                prompt_ids.append(_comfy_post_prompt(body, "turnaround"))
            except Exception as e:  # any ComfyUI/workflow error -> fail-closed
                raise RuntimeError(
                    f"ComfyUI submission failed for view '{view}': {e}"
                ) from e

        # Persist the spec on disk
        spec = TurnaroundSpec(
            project_id=project_id,
            character_id=character_id,
            prompt=prompt,
            costume_version=costume_version,
            views=["front", "side", "back"],
            seed=seed,
            status="queued",
            task_id=f"turnaround-{prompt_ids[0]}",  # unique: ComfyUI prompt ids are unique
            prompt_ids=prompt_ids,
        )
        _write_spec(spec)

        return {
            "status": "queued",
            "task_id": spec.task_id,
            "prompt_ids": prompt_ids,
        }

    # ------------------------------------------------------------------
    # get_turnaround_status
    # ------------------------------------------------------------------

    def get_turnaround_status(self, task_id: str) -> dict[str, Any]:
        """Report progress of a turnaround task by querying ComfyUI history.

        Returns ``{"status", "task_id", "image_paths"}``.  ``status`` is
        ``"completed"`` once every requested view has produced an image,
        otherwise ``"pending"`` (also for unknown task ids -- never raises
        for a missing task, and never claims completion without images).
        """
        spec = _find_spec_by_task_id(task_id)
        if spec is None:
            return {"status": "pending", "task_id": task_id, "image_paths": []}

        image_paths: List[str] = []
        error: Optional[str] = None
        for pid in spec.prompt_ids:
            try:
                resp = httpx.get(f"{_COMFY_BASE_URL}/history/{pid}", timeout=30.0)
                resp.raise_for_status()
                data = resp.json() or {}
            except Exception as e:  # ComfyUI unreachable -> stay pending
                error = str(e)
                continue
            entry = data.get(str(pid), data) if isinstance(data, dict) else {}
            for name in _extract_history_images(entry):
                if name not in image_paths:
                    image_paths.append(name)

        done = len(image_paths) >= len(spec.views)
        result: dict[str, Any] = {
            "status": "completed" if done else "pending",
            "task_id": task_id,
            "image_paths": image_paths,
        }
        if error and not done:
            result["error"] = error
        return result

    # ------------------------------------------------------------------
    # approve_and_lock_turnaround
    # ------------------------------------------------------------------

    def approve_and_lock_turnaround(
        self,
        project_id: int,
        character_id: int,
        costume_version: str,
        approved_images: List[dict],
    ) -> dict[str, Any]:
        """Record a human approval and write an immutable sha256 lock.

        Raises:
            ValueError: empty / oversized list, malformed image record or sha256.
            RuntimeError: no spec for the character, costume mismatch, or the
                character is already locked (locks are immutable).
        """
        if not isinstance(approved_images, list) or not approved_images:
            raise ValueError("approved_images must be a non-empty list")
        if len(approved_images) > MAX_REFERENCE_IMAGES:
            raise ValueError(
                f"approved_images ({len(approved_images)}) exceeds "
                f"MAX_REFERENCE_IMAGES ({MAX_REFERENCE_IMAGES})"
            )
        now = time.time()
        records: List[dict] = []
        for img in approved_images:
            filename = img.get("filename") if isinstance(img, dict) else None
            sha = img.get("sha256") if isinstance(img, dict) else None
            if not filename:
                raise ValueError("approved image is missing filename")
            if not (isinstance(sha, str) and len(sha) == 64 and set(sha) <= _HEX64):
                raise ValueError(f"invalid sha256 for {filename!r}")
            records.append(
                {"filename": str(filename), "sha256": sha.lower(), "received_at": now}
            )

        spec = _read_spec(project_id, character_id)
        if spec is None:
            raise RuntimeError(
                f"character {character_id} has no turnaround spec in project {project_id}"
            )
        if spec.costume_version != costume_version:
            raise RuntimeError(
                f"costume_version mismatch: spec has {spec.costume_version!r}, "
                f"got {costume_version!r}"
            )
        if spec.status == "locked" or _read_lock(project_id, character_id) is not None:
            raise RuntimeError(f"character {character_id} is already locked")

        lock = LockRecord(
            project_id=project_id,
            character_id=character_id,
            costume_version=costume_version,
            approved_images=records,
            locked_at=now,
        )
        lock.lock_hash = lock.compute_lock_hash()
        _write_lock(lock)
        spec.status = "locked"
        spec.updated_at = now
        _write_spec(spec)
        return {"status": "locked", "lock_hash": lock.lock_hash}

    # ------------------------------------------------------------------
    # generate_shot_keyframe (fail-closed)
    # ------------------------------------------------------------------

    def generate_shot_keyframe(
        self,
        project_id: int,
        shot_id: str,
        character_ids: List[int],
        prompt: str,
    ) -> dict[str, Any]:
        """Queue a shot keyframe, only if every character is locked with 3 views.

        Raises:
            RuntimeError: any character lacks a spec, is not locked, or has
                fewer than 3 approved images; or ComfyUI submission fails.
            ValueError: ``character_ids`` is empty.
        """
        if not character_ids:
            raise ValueError("character_ids must be a non-empty list")

        reference_images: List[dict] = []
        for cid in character_ids:
            spec = _read_spec(project_id, cid)
            if spec is None:
                raise RuntimeError(f"character {cid} has no turnaround spec")
            lock = _read_lock(project_id, cid)
            if spec.status != "locked" or lock is None:
                raise RuntimeError(f"character {cid} is not locked")
            if len(lock.approved_images) < 3:
                raise RuntimeError(
                    f"character {cid} has only {len(lock.approved_images)} "
                    f"approved images; need 3"
                )
            reference_images.append(
                {
                    "character_id": cid,
                    "lock_hash": lock.lock_hash,
                    "images": [i["filename"] for i in lock.approved_images],
                }
            )

        try:
            pid = _comfy_post_prompt(
                {
                    "text": prompt,
                    "shot_id": shot_id,
                    "references": reference_images,
                },
                "keyframe",
            )
        except Exception as e:  # fail-closed
            raise RuntimeError(
                f"ComfyUI submission failed for shot '{shot_id}': {e}"
            ) from e
        return {
            "status": "queued",
            "task_id": f"keyframe-{shot_id}-{pid}",
            "prompt_ids": [pid],
        }


# ---------------------------------------------------------------------------
# K03-B：槽位匯出／digest 輔助（純函式、唯讀；既有 3 視圖行為與 persist 格式 100% 不變）
#
# 血緣：槽位/digest 設計 adapted 自 FILMPRINT ShuZhidaoyan character_workshop.py
# （SLOT_SPECS／compute_asset_set_digest；详见 character_slot_model.py 檔頭）。
# 以下函式僅「讀」既有 spec/lock JSON 並計算 digest——不寫任何狀態、不改既有格式。
# ---------------------------------------------------------------------------

_VIEW_ALIASES: Dict[str, str] = {
    "front": "front",
    "side": "side",
    "back": "back",
    "three_quarter": "three_quarter",
    "45": "three_quarter",
    "45°": "three_quarter",
    "full": "full_body",
    "full_body": "full_body",
    "half": "half_body",
    "half_body": "half_body",
    "face": "face_closeup",
    "closeup": "face_closeup",
    "face_closeup": "face_closeup",
    "expression": "expression",
    "pose": "pose",
}


def slot_keys_for_views(views: List[str]) -> List[str]:
    """把 turnaround 視圖名映射到 K03 槽位鍵。

    front/side/back 為必填身份槽（相容既有 3 視圖）；已知別名一併映射；
    未知名以 strip+lowercase 原樣通過（不拒絕——擴充槽由呼叫端自理，模型層只認 SLOT_KEYS）。
    """
    out: List[str] = []
    for view in views or []:
        v = str(view or "").strip()
        mapped = _VIEW_ALIASES.get(v.lower(), v.lower())
        if mapped not in out:
            out.append(mapped)
    return out


def build_turnaround_slot_entries(
    approved_images: List[dict],
    views: Optional[List[str]] = None,
) -> Dict[str, Dict[str, str]]:
    """把既有 LockRecord.approved_images 轉成槽位 entries（``{asset_id, digest}``）。

    配對規則：檔名（小寫）含視圖名／別名→該槽；否則依 ``views``（預設 front/side/back）
    **順序**對位（既有 lock 只保證 ≥3 張已批圖，無顯式視圖標籤——順序對位是文件化假設，
    名稱匹配優先）。缺 sha256 的圖略過（digest 必要）。多於視圖數的圖略過。
    """
    slot_keys = slot_keys_for_views(views or ["front", "side", "back"])
    images = [img for img in (approved_images or []) if isinstance(img, dict)]
    entries: Dict[str, Dict[str, str]] = {}
    used: set[int] = set()
    for slot_key in slot_keys:
        match: Optional[int] = None
        for idx, img in enumerate(images):
            if idx in used:
                continue
            fname = str(img.get("filename") or "").lower()
            aliases = [k for k, v in _VIEW_ALIASES.items() if v == slot_key]
            if any(a in fname for a in aliases):
                match = idx
                break
        if match is None:
            for idx, img in enumerate(images):
                if idx not in used:
                    match = idx
                    break
        if match is None:
            continue
        img = images[match]
        sha = img.get("sha256")
        if not (isinstance(sha, str) and len(sha) == 64):
            continue
        used.add(match)
        entries[slot_key] = {"asset_id": str(img.get("filename") or ""), "digest": sha.lower()}
    return entries


def compute_turnaround_digests(
    project_id: int,
    character_id: int,
    identity_fields: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """唯讀計算角色的身份／造型／asset_set digest（不寫任何狀態）。

    - ``identity_digest``：核心身份欄位（face/hair/body/skin/age/voice）——turnaround 本身不存
      身份欄位，由呼叫端傳入 ``identity_fields``（未傳＝空身份 digest＝確定性值；換裝不影響）。
    - ``costume_digest``：以 ``spec.costume_version`` 作 costume 欄位——costume_version 變→此 digest 變。
    - ``asset_set_digest``：已批圖槽位 entries＋上 두 digest（固定槽序、規範化 JSON）。
    - 無 spec→RuntimeError（與服务既有惯例一致）；無 lock→locked=False、entries 空、digest 仍確定。
    """
    from app.services.character_slot_model import (
        compute_asset_set_digest,
        compute_costume_digest,
        compute_identity_digest,
    )

    spec = _read_spec(project_id, character_id)
    if spec is None:
        raise RuntimeError(
            f"character {character_id} has no turnaround spec in project {project_id}"
        )
    lock = _read_lock(project_id, character_id)
    entries = build_turnaround_slot_entries(lock.approved_images if lock else [], spec.views)
    identity_digest = compute_identity_digest(identity_fields)
    costume_digest = compute_costume_digest({"costume": spec.costume_version})
    asset_set_digest = compute_asset_set_digest(
        entries, identity_digest=identity_digest, costume_digest=costume_digest
    )
    return {
        "project_id": project_id,
        "character_id": character_id,
        "locked": lock is not None,
        "status": spec.status,
        "views": list(spec.views),
        "costume_version": spec.costume_version,
        "identity_digest": identity_digest,
        "costume_digest": costume_digest,
        "asset_set_digest": asset_set_digest,
        "slot_entries": entries,
    }
