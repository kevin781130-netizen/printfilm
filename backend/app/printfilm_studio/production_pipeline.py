"""UNI-04 Four-stage short-drama production pipeline built on PrintFilm Canvas.

Stages:
  1. Asset (character / scene assets with explicit confirmation & revisions)
  2. Storyboard (shots bound to confirmed assets & locked asset revisions)
  3. 3D Previs (director3d canvas node + real software-rendered PNG artifact)
  4. Video Generation (capability-aware video binding referencing real artifacts)

All state lives inside the existing PrintFilm Canvas document (no second
project store) so reopen, resume, upstream invalidation, and single-shot
regeneration work through the existing canvas persistence boundary.
"""
from __future__ import annotations

import hashlib
import math
import re
import time
import uuid
from collections.abc import Sequence
from copy import deepcopy
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from app.printfilm_studio.canvas.codec import decode_canvas_document, encode_canvas_document
from app.printfilm_studio.project_paths import PROJECT_FILE_REQUIRED_MESSAGE, ProjectPathError, resolve_project_file
from app.services import storage
from app.services.media_models import MediaValidationError, get_strategy


from app.printfilm_studio.shot_grammar import (  # noqa: E402  H3-1
    ShotGrammarError,
    beat_table_view,
    coerce_beat_id,
    coerce_camera_angle,
    coerce_camera_movement,
    coerce_shot_size,
    normalize_beat_table,
)
from app.printfilm_studio.six_section import SixSectionError, coerce_six_section, render_h3_prompt  # noqa: E402  H3-2
from app.printfilm_studio.dialogue import (  # noqa: E402  H3-3
    DialogueError, coerce_continuity, coerce_dialogue, render_dialogue_block)
from app.printfilm_studio.slot_allocator import (  # noqa: E402  H3-4
    SlotError, allocate_slots, coerce_reference_bundle, revalidate_stored, slot_view)


class ProductionPipelineError(ValueError):
    """Domain validation error for four-stage production workflow transitions."""

    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None):
        self.code = code
        self.details = dict(details or {})
        super().__init__(f"{code}: {message}")


# shot_id 只允許安全識別碼：禁止路徑分隔符、"."、".." 與絕對路徑／磁碟機前綴。
_SAFE_SHOT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


def validate_shot_id(shot_id: str) -> str:
    """驗證並回傳安全的 shot_id；含路徑分隔符、點號或過長時拋出 INVALID_SHOT_ID。"""
    sid = (shot_id or "").strip() if isinstance(shot_id, str) else ""
    if not sid:
        raise ProductionPipelineError("INVALID_SHOT_ID", "shot_id is required")
    if not _SAFE_SHOT_ID_RE.fullmatch(sid):
        raise ProductionPipelineError(
            "INVALID_SHOT_ID",
            "shot_id must match [A-Za-z0-9][A-Za-z0-9_-]{0,63} (no path separators or dots)",
        )
    return sid


def _confined_path(base_dir: Path, filename: str) -> Path:
    """組合輸出路徑並確認 resolve 後仍位於 base_dir 之內，否則拒絕寫入。"""
    base = base_dir.resolve()
    dest = (base / filename).resolve()
    if dest.parent != base:
        raise ProductionPipelineError("PATH_OUTSIDE_PROJECT", "output path escapes the authorized project directory")
    return dest


# 影片任務狀態（shot["video_task"]["status"]）：pending/generating 為進行中，其餘為終態。
VIDEO_TASK_ACTIVE = frozenset({"pending", "generating"})
VIDEO_TASK_TERMINAL = frozenset({"completed", "qc_failed", "failed", "cancelled", "stale"})
_FAILURE_STATUSES = frozenset({"failed", "cancelled", "qc_failed"})


def _require_task_id(task_id: Any) -> str:
    tid = task_id.strip() if isinstance(task_id, str) else ""
    if not tid or len(tid) > 128:
        raise ProductionPipelineError("INVALID_TASK_ID", "task_id is required (1-128 chars)")
    return tid


def _stale_active_video_task(shot: dict[str, Any], reason: str) -> None:
    """上游（資產／Previs／分鏡修訂）變更時，進行中的任務標為 stale；之後晚到的輸出一律拒收。"""
    task = shot.get("video_task")
    if isinstance(task, dict) and task.get("status") in VIDEO_TASK_ACTIVE:
        task["status"] = "stale"
        task["stale_reason"] = reason[:300]
        task["updated_at"] = time.time()


def _get_shot(doc: dict[str, Any], shot_id: str) -> dict[str, Any]:
    shot = doc["production"]["shots"].get(shot_id)
    if not shot:
        raise ProductionPipelineError("SHOT_NOT_FOUND", f"shot {shot_id!r} does not exist")
    return shot


def mark_video_pending(
    document: dict[str, Any],
    *,
    project_id: int,
    shot_id: str,
    task_id: str,
    expected_previs_sha256: str,
    expected_storyboard_revision: int,
    expected_first_frame_sha256: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """派發前登記影片任務（同一 Shot 同時僅允許一個進行中任務）；相同 task_id 重複登記為冪等。

    當 shot 有 current first_frame 時，expected_first_frame_sha256 必填且必須吻合
    （缺→FIRST_FRAME_REQUIRED；不符→STALE_FIRST_FRAME）；舊文件（無 first_frame）不受影響。"""
    shot_id = validate_shot_id(shot_id)
    tid = _require_task_id(task_id)
    doc = _ensure_production_state(document, project_id)
    shot = _get_shot(doc, shot_id)
    if shot.get("stale"):
        raise ProductionPipelineError(
            "STALE_UPSTREAM_ASSET", f"shot {shot_id!r} is stale ({shot.get('stale_reason')})"
        )
    previs = shot.get("previs")
    if not isinstance(previs, dict) or not previs.get("sha256") or previs.get("stale"):
        raise ProductionPipelineError("PREVIS_REQUIRED", f"shot {shot_id!r} requires a current previs before video generation")
    if not expected_previs_sha256 or expected_previs_sha256 != previs["sha256"]:
        raise ProductionPipelineError("STALE_VIDEO_TASK", f"previs of shot {shot_id!r} changed before dispatch")
    if expected_storyboard_revision is None or int(expected_storyboard_revision) != int(shot["revision"]):
        raise ProductionPipelineError("STALE_VIDEO_TASK", f"storyboard revision of shot {shot_id!r} changed before dispatch")
    first_frame = shot.get("first_frame")
    if first_frame is not None:
        if not isinstance(first_frame, dict) or first_frame.get("stale"):
            raise ProductionPipelineError("STALE_FIRST_FRAME", f"first_frame of shot {shot_id!r} is stale or invalid")
        if expected_first_frame_sha256 is None:
            raise ProductionPipelineError("FIRST_FRAME_REQUIRED", f"expected_first_frame_sha256 is required when first_frame of shot {shot_id!r} exists")
        if expected_first_frame_sha256 != first_frame.get("sha256"):
            raise ProductionPipelineError("STALE_FIRST_FRAME", f"first_frame of shot {shot_id!r} changed before dispatch")

    history = shot.setdefault("video_task_history", [])
    current = shot.get("video_task")
    if isinstance(current, dict):
        if current.get("task_id") == tid:
            return encode_canvas_document(doc), deepcopy(current)
        if current.get("status") in VIDEO_TASK_ACTIVE:
            raise ProductionPipelineError(
                "SHOT_TASK_IN_FLIGHT",
                f"shot {shot_id!r} already has an active video task {current.get('task_id')!r}",
            )
        history.append(deepcopy(current))
    if any(isinstance(h, dict) and h.get("task_id") == tid for h in history):
        raise ProductionPipelineError("STALE_VIDEO_TASK", f"task {tid!r} was already used for shot {shot_id!r}")

    now = time.time()
    record = {
        "task_id": tid,
        "project_id": int(project_id),
        "shot_id": shot_id,
        "status": "pending",
        "previs_sha256": previs["sha256"],
        "storyboard_revision": int(shot["revision"]),
        "created_at": now,
        "updated_at": now,
        "error_type": "",
        "error_message": "",
    }
    if first_frame is not None:
        record["first_frame_sha256"] = expected_first_frame_sha256
    shot["video_task"] = record
    return encode_canvas_document(doc), deepcopy(record)


def mark_video_generating(
    document: dict[str, Any], *, project_id: int, shot_id: str, task_id: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    """pending → generating；終態不降級、相同狀態冪等；非當前任務一律拒絕。"""
    shot_id = validate_shot_id(shot_id)
    tid = _require_task_id(task_id)
    doc = _ensure_production_state(document, project_id)
    shot = _get_shot(doc, shot_id)
    current = shot.get("video_task")
    if not isinstance(current, dict) or current.get("task_id") != tid:
        raise ProductionPipelineError("STALE_VIDEO_TASK", f"task {tid!r} is not the current video task of shot {shot_id!r}")
    if current.get("status") == "pending":
        current["status"] = "generating"
        current["updated_at"] = time.time()
    return encode_canvas_document(doc), deepcopy(current)


def mark_video_failed(
    document: dict[str, Any],
    *,
    project_id: int,
    shot_id: str,
    task_id: str,
    error_type: str,
    error_message: str,
    status: str = "failed",
    qc_report: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """持久化任務失敗／取消／QC 失敗；已完成任務不降級，終態重複送達為冪等，非當前任務拒絕。"""
    if status not in _FAILURE_STATUSES:
        raise ProductionPipelineError("INVALID_VIDEO_TASK_STATUS", f"status must be one of {sorted(_FAILURE_STATUSES)}")
    shot_id = validate_shot_id(shot_id)
    tid = _require_task_id(task_id)
    doc = _ensure_production_state(document, project_id)
    shot = _get_shot(doc, shot_id)
    current = shot.get("video_task")
    if not isinstance(current, dict) or current.get("task_id") != tid:
        raise ProductionPipelineError("STALE_VIDEO_TASK", f"task {tid!r} is not the current video task of shot {shot_id!r}")
    if current.get("status") in VIDEO_TASK_TERMINAL:
        return encode_canvas_document(doc), deepcopy(current)
    now = time.time()
    current["status"] = status
    current["error_type"] = str(error_type or "")[:64]
    current["error_message"] = str(error_message or "")[:500]
    current["updated_at"] = now
    current["finished_at"] = now
    if qc_report is not None:
        current["qc_report"] = deepcopy(qc_report)
    return encode_canvas_document(doc), deepcopy(current)


def _video_is_current(shot: dict[str, Any]) -> bool:
    """影片是否仍對應目前的 previs SHA256 與分鏡修訂號（僅看 stale 旗標不足以防舊檔誤判完成）。"""
    video = shot.get("video")
    previs = shot.get("previs")
    if not isinstance(video, dict) or not video.get("output_url") or video.get("stale"):
        return False
    if not isinstance(previs, dict) or previs.get("stale"):
        return False
    if video.get("previs_sha256") != previs.get("sha256"):
        return False
    return int(video.get("storyboard_revision") or 0) == int(shot.get("revision") or 0)


def _ensure_production_state(document: dict[str, Any], project_id: int) -> dict[str, Any]:
    doc = decode_canvas_document(document)
    prod = doc.setdefault("production", {})
    if not isinstance(prod, dict):
        prod = {}
        doc["production"] = prod
    prod.setdefault("schema_version", 1)
    prod["project_id"] = int(project_id)
    prod.setdefault("assets", {})
    prod.setdefault("shots", {})
    return doc


def _upsert_canvas_node(doc: dict[str, Any], node: dict[str, Any]) -> None:
    nodes = doc["nodes"]
    for idx, existing in enumerate(nodes):
        if existing["id"] == node["id"]:
            nodes[idx] = node
            return
    nodes.append(node)


def _ensure_canvas_edge(doc: dict[str, Any], source: str, target: str) -> None:
    if source == target:
        return
    edge_id = f"{source}->{target}"
    if any(e["id"] == edge_id or (e["source"] == source and e["target"] == target) for e in doc["edges"]):
        return
    doc["edges"].append({"id": edge_id, "source": source, "target": target})


def _invalidate_downstream_for_asset(
    doc: dict[str, Any], asset_id: str, old_revision: int, new_revision: int
) -> list[str]:
    """Mark downstream shots, previs, and video outputs stale when an upstream asset changes."""
    affected: list[str] = []
    reason = f"asset {asset_id} updated from rev {old_revision} to rev {new_revision}"
    shots: dict[str, Any] = doc["production"]["shots"]
    for shot_id, shot in shots.items():
        bound = shot.get("asset_revisions") or {}
        if asset_id not in bound:
            continue
        if int(bound[asset_id]) == int(new_revision):
            continue
        shot["stale"] = True
        shot["stale_reason"] = reason
        _stale_active_video_task(shot, reason)
        if isinstance(shot.get("previs"), dict):
            shot["previs"]["stale"] = True
            shot["previs"]["stale_reason"] = reason
        if isinstance(shot.get("video"), dict):
            shot["video"]["stale"] = True
            shot["video"]["stale_reason"] = reason
        affected.append(shot_id)
    return affected


def upsert_asset(
    document: dict[str, Any],
    *,
    project_id: int,
    asset_id: str,
    kind: str,
    name: str,
    media_url: str,
    prompt: str = "",
    reference_slots: list[str] | None = None,
) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
    """Create or update a character/scene asset; updating bumps revision and invalidates downstream."""
    if kind not in {"character", "scene"}:
        raise ProductionPipelineError("INVALID_ASSET_KIND", "asset kind must be character or scene")
    aid = (asset_id or "").strip()
    if not aid:
        raise ProductionPipelineError("INVALID_ASSET_ID", "asset_id is required")
    url = (media_url or "").strip()
    if not url:
        raise ProductionPipelineError("MISSING_ASSET_MEDIA", "asset media_url is required")

    doc = _ensure_production_state(document, project_id)
    assets: dict[str, Any] = doc["production"]["assets"]
    previous = assets.get(aid)
    affected: list[str] = []
    if previous is not None:
        old_rev = int(previous.get("revision") or 1)
        new_rev = old_rev + 1
        history = list(previous.get("history") or [])
        history.append(
            {
                "revision": old_rev,
                "media_url": previous.get("media_url"),
                "prompt": previous.get("prompt", ""),
                "updated_at": previous.get("updated_at"),
            }
        )
        affected = _invalidate_downstream_for_asset(doc, aid, old_rev, new_rev)
    else:
        new_rev = 1
        history = []

    record = {
        "asset_id": aid,
        "project_id": int(project_id),
        "kind": kind,
        "name": (name or aid).strip(),
        "media_url": url,
        "prompt": prompt.strip(),
        "revision": new_rev,
        "status": "draft",
        "reference_slots": list(reference_slots or [])[:9],
        "history": history,
        "updated_at": time.time(),
    }
    assets[aid] = record
    _upsert_canvas_node(
        doc,
        {
            "id": f"asset:{aid}",
            "type": kind,
            "position": {"x": 80, "y": 80 + len(assets) * 180},
            "data": {
                "label": record["name"],
                "productionAssetId": aid,
                "assetRevision": new_rev,
                "mediaUrl": url,
                "status": "draft",
            },
        },
    )
    return encode_canvas_document(doc), deepcopy(record), affected


def confirm_asset(
    document: dict[str, Any], *, project_id: int, asset_id: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Confirm an asset so it may be referenced by storyboard shots."""
    doc = _ensure_production_state(document, project_id)
    asset = doc["production"]["assets"].get(asset_id)
    if not asset:
        raise ProductionPipelineError("ASSET_NOT_FOUND", f"asset {asset_id!r} does not exist")
    if not asset.get("media_url"):
        raise ProductionPipelineError("MISSING_ASSET_MEDIA", f"asset {asset_id!r} has no media_url")
    asset["status"] = "confirmed"
    asset["confirmed_at"] = time.time()
    for node in doc["nodes"]:
        if node["id"] == f"asset:{asset_id}":
            node["data"]["status"] = "confirmed"
    return encode_canvas_document(doc), deepcopy(asset)


_VALID_EXECUTION_MODES = frozenset({"image", "video", "skip"})
_VALID_APPROVAL_STATUSES = frozenset({"draft", "approved", "retake_requested"})
_TARGET_DURATION_MIN = 2.0
_TARGET_DURATION_MAX = 15.0


def _coerce_execution_mode(value: Any) -> str:
    mode = str(value or "video").strip().lower()
    if mode not in _VALID_EXECUTION_MODES:
        raise ProductionPipelineError(
            "INVALID_EXECUTION_MODE",
            f"execution_mode must be one of {sorted(_VALID_EXECUTION_MODES)}, got {value!r}",
        )
    return mode


def _coerce_target_duration_sec(value: Any) -> float:
    try:
        secs = float(value)
    except (TypeError, ValueError) as exc:
        raise ProductionPipelineError(
            "INVALID_TARGET_DURATION", f"target_duration_sec must be a float, got {value!r}"
        ) from exc
    if not (_TARGET_DURATION_MIN <= secs <= _TARGET_DURATION_MAX):
        raise ProductionPipelineError(
            "INVALID_TARGET_DURATION",
            f"target_duration_sec must be in [{_TARGET_DURATION_MIN}, {_TARGET_DURATION_MAX}], got {secs}",
        )
    return secs


def _coerce_approval_status(value: Any) -> str:
    status = str(value or "draft").strip().lower()
    if status not in _VALID_APPROVAL_STATUSES:
        raise ProductionPipelineError(
            "INVALID_APPROVAL_STATUS",
            f"approval_status must be one of {sorted(_VALID_APPROVAL_STATUSES)}, got {value!r}",
        )
    return status


def get_dispatchable_shots(doc: dict[str, Any], project_id: int) -> list[dict[str, Any]]:
    """回傳可派發生成的鏡頭清單：僅限 approval_status == 'approved' 且 execution_mode != 'skip'。

    完全向下相容：舊資料若無這兩個欄位，execution_mode 預設 'video'（可派發）、
    approval_status 預設 'draft'（不可派發），故舊分鎮預設不會被誤派發。
    """
    prod = doc.get("production") or {}
    shots = prod.get("shots") or {}
    dispatchable: list[dict[str, Any]] = []
    for shot in shots.values():
        if not isinstance(shot, dict):
            continue
        if shot.get("approval_status") != "approved":
            continue
        if shot.get("execution_mode") == "skip":
            continue
        dispatchable.append(shot)
    return dispatchable


def update_shot_director_fields(
    document: dict[str, Any],
    *,
    project_id: int,
    shot_id: str,
    execution_mode: str | None = None,
    target_duration_sec: float | None = None,
    approval_status: str | None = None,
    shot_size: str | None = None,
    camera_angle: str | None = None,
    camera_movement: str | None = None,
    beat_id: str | None = None,
    six_section: Any = None,
    dialogue: Any = None,
    continuity: Any = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """更新單鏡的導演審批／派發欄位（完全向下相容，未傳入者不動）。

    H3-1：shot_size／camera_angle／camera_movement（鏡位三維）與 beat_id（回溯節拍）；非法值一律拒收，
    beat_id 在尚未建表時 BEATS_NOT_BUILT、指向不存在的節拍時 BEAT_NOT_FOUND（皆不寫入任何欄位）。
    """
    sid = validate_shot_id(shot_id)
    doc = _ensure_production_state(document, project_id)
    shot = _get_shot(doc, sid)
    try:
        grammar = {}
        if shot_size is not None:
            grammar["shot_size"] = coerce_shot_size(shot_size)
        if camera_angle is not None:
            grammar["camera_angle"] = coerce_camera_angle(camera_angle)
        if camera_movement is not None:
            grammar["camera_movement"] = coerce_camera_movement(camera_movement)
        if beat_id is not None:
            bid = coerce_beat_id(beat_id)
            view = beat_table_view(doc["production"])
            if view["status"] != "ready":
                raise ProductionPipelineError("BEATS_NOT_BUILT", "beat table is not built; build it before binding a shot to a beat")
            if bid not in {b["beat_id"] for b in view["beats"]}:
                raise ProductionPipelineError("BEAT_NOT_FOUND", f"beat {bid!r} is not in the beat table")
            grammar["beat_id"] = bid
        if six_section is not None:
            # H3-2：六段整組替換（恰六鍵、非空），非法則整體不動。
            grammar["six_section"] = coerce_six_section(six_section)
        clear: list[str] = []
        if dialogue is not None:
            # H3-3：對白掛在已綁節拍的鏡頭上（含本次同時綁定）；時序以本次新時長（若有）為準。`[]` 為清空。
            lines = coerce_dialogue(dialogue, _coerce_target_duration_sec(target_duration_sec)
                                    if target_duration_sec is not None else shot.get("target_duration_sec"))
            if lines:
                view = beat_table_view(doc["production"])
                if view["status"] != "ready":
                    raise ProductionPipelineError("BEATS_NOT_BUILT", "beat table is not built; dialogue hangs on a beat")
                bound = grammar.get("beat_id", shot.get("beat_id"))
                if bound is None:
                    raise ProductionPipelineError("SHOT_BEAT_REQUIRED", "bind the shot to a beat before adding dialogue")
                if bound not in {b["beat_id"] for b in view["beats"]}:
                    raise ProductionPipelineError("BEAT_NOT_FOUND", f"beat {bound!r} is not in the beat table")
                grammar["dialogue"] = lines
            else:
                clear.append("dialogue")
        elif target_duration_sec is not None and shot.get("dialogue"):
            # W3030（P2 寫入路徑防禦）：只改時長、未重送對白時，已存對白必須仍在新時長內；否則拒收且不寫入任何欄位。
            # 同一次呼叫重送（或以 [] 清空）對白者，走上方分支以新時長驗證。
            try:
                coerce_dialogue(shot["dialogue"], _coerce_target_duration_sec(target_duration_sec))
            except DialogueError as exc:
                if exc.code == "DIALOGUE_TIMING_INVALID":
                    raise DialogueError(
                        "DIALOGUE_TIMING_INVALID",
                        f"stored dialogue no longer fits the new duration; re-save or clear dialogue first ({exc.message})",
                    ) from None
                raise DialogueError(
                    "DIALOGUE_INVALID_STORED", "stored dialogue is corrupted; re-save or clear it before changing duration") from None
        if continuity is not None:
            # H3-3：跨切連戲 <scenetrans>；follows_shot_id 須為存在且順序在前的鏡頭。`{}` 為清空。
            value = coerce_continuity(continuity, doc["production"].get("shots") or {}, sid)
            if value is None:
                clear.append("continuity")
            else:
                grammar["continuity"] = value
    except (ShotGrammarError, SixSectionError, DialogueError) as exc:
        raise ProductionPipelineError(exc.code, exc.message) from None
    # 全部驗證通過後才寫入（任一欄位非法則整體不動）。
    if execution_mode is not None:
        shot["execution_mode"] = _coerce_execution_mode(execution_mode)
    if target_duration_sec is not None:
        shot["target_duration_sec"] = _coerce_target_duration_sec(target_duration_sec)
    if approval_status is not None:
        shot["approval_status"] = _coerce_approval_status(approval_status)
    shot.update(grammar)
    for key in clear:
        shot.pop(key, None)
    shot["updated_at"] = time.time()
    return encode_canvas_document(doc), deepcopy(shot)


def build_shot_h3_prompt(document: dict[str, Any], *, project_id: int, shot_id: str) -> str:
    """H3-2：唯讀渲染單鏡六段純文字 prompt；六段未齊（SIX_SECTION_NOT_BUILT）或鏡頭不可回溯（SHOT_NOT_TRACEABLE）一律拒絕。"""
    sid = validate_shot_id(shot_id)
    doc = _ensure_production_state(deepcopy(document), project_id)
    shot = _get_shot(doc, sid)
    view = beat_table_view(doc["production"])
    beat_ids = {b["beat_id"] for b in view["beats"]} if view["status"] == "ready" else set()
    try:
        # H3-3：對白 <d>／(S1) 與連戲 <scenetrans> 附在六段之後；兩者皆無時輸出與 H3-2 相同。
        return render_h3_prompt(shot, beat_ids) + render_dialogue_block(shot, doc["production"].get("shots") or {}, sid)
    except (SixSectionError, DialogueError) as exc:
        raise ProductionPipelineError(exc.code, exc.message) from None


def set_shot_reference_bundle(
    document: dict[str, Any], *, project_id: int, shot_id: str, items: Any
) -> tuple[dict[str, Any], dict[str, Any]]:
    """H3-4：整組替換單鏡 reference_bundle（`[]` 清空）。非法／缺必備項／受保護項超槽 → 422，不寫入任何欄位。"""
    sid = validate_shot_id(shot_id)
    doc = _ensure_production_state(document, project_id)
    shot = _get_shot(doc, sid)
    try:
        bundle = coerce_reference_bundle(items)
        if bundle:
            allocate_slots(bundle)
    except SlotError as exc:
        raise ProductionPipelineError(exc.code, exc.message) from None
    if bundle:
        shot["reference_bundle"] = bundle
    else:
        shot.pop("reference_bundle", None)
    shot["updated_at"] = time.time()
    return encode_canvas_document(doc), {"shot_id": sid, **slot_view(shot)}


def build_shot_slot_allocation(document: dict[str, Any], *, project_id: int, shot_id: str) -> dict[str, Any]:
    """H3-4：唯讀輸出單鏡 9/3/3 分配結果；已存 bundle 損壞（SLOT_INVALID_STORED）一律拒絕，未建誠實回 not_built。"""
    sid = validate_shot_id(shot_id)
    doc = _ensure_production_state(deepcopy(document), project_id)
    shot = _get_shot(doc, sid)
    try:
        alloc = revalidate_stored(shot)
    except SlotError as exc:
        raise ProductionPipelineError(exc.code, exc.message) from None
    return {"shot_id": sid, "status": "not_built" if alloc is None else alloc["status"], "allocation": alloc}


def set_beat_table(document: dict[str, Any], *, project_id: int, beats: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """建立／替換節拍表。替換後若有鏡頭的 beat_id 不在新表 → BEAT_IN_USE（不寫入）。"""
    try:
        table = normalize_beat_table(beats)
    except ShotGrammarError as exc:
        raise ProductionPipelineError(exc.code, exc.message) from None
    doc = _ensure_production_state(document, project_id)
    prod = doc["production"]
    ids = {b["beat_id"] for b in table}
    orphaned = sorted(
        sid for sid, shot in (prod.get("shots") or {}).items()
        if isinstance(shot, dict) and shot.get("beat_id") is not None and shot.get("beat_id") not in ids
    )
    if orphaned:
        raise ProductionPipelineError("BEAT_IN_USE", f"shots still reference beats missing from the new table: {orphaned[:10]}")
    prod["beats"] = table
    prod["beats_revision"] = int(prod.get("beats_revision") or 0) + 1
    return encode_canvas_document(doc), beat_table_view(prod)


def create_storyboard_shot(
    document: dict[str, Any],
    *,
    project_id: int,
    shot_id: str,
    order: int,
    title: str,
    prompt: str,
    asset_ids: list[str],
    duration: int = 5,
    camera: str = "medium_shot",
    execution_mode: str = "video",
    target_duration_sec: float = 5.0,
    approval_status: str = "draft",
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Bind confirmed assets and their exact revisions into a storyboard shot.

    新增三個導演審批／派發欄位（完全向下相容，舊資料不受影響）：
      - execution_mode: 'image' | 'video' | 'skip'（預設 'video'）
      - target_duration_sec: float，範圍 2.0–15.0（預設 5.0）
      - approval_status: 'draft' | 'approved' | 'retake_requested'（預設 'draft'）
    """
    sid = validate_shot_id(shot_id)
    if not asset_ids:
        raise ProductionPipelineError("ASSET_REQUIRED", "storyboard shot must reference at least one confirmed asset")
    doc = _ensure_production_state(document, project_id)
    assets = doc["production"]["assets"]

    locked_revisions: dict[str, int] = {}
    for aid in asset_ids:
        asset = assets.get(aid)
        if not asset:
            raise ProductionPipelineError("ASSET_NOT_FOUND", f"referenced asset {aid!r} does not exist")
        if asset.get("status") != "confirmed":
            raise ProductionPipelineError(
                "ASSET_NOT_CONFIRMED",
                f"asset {aid!r} must be confirmed before entering storyboard",
            )
        locked_revisions[aid] = int(asset["revision"])

    previous = doc["production"]["shots"].get(sid)
    revision = int(previous.get("revision", 0)) + 1 if previous else 1
    shot = {
        "shot_id": sid,
        "project_id": int(project_id),
        "order": int(order),
        "title": (title or sid).strip(),
        "prompt": (prompt or "").strip(),
        "duration": int(duration),
        "camera": camera.strip() or "medium_shot",
        "execution_mode": _coerce_execution_mode(execution_mode),
        "target_duration_sec": _coerce_target_duration_sec(target_duration_sec),
        "approval_status": _coerce_approval_status(approval_status),
        "asset_ids": list(dict.fromkeys(asset_ids)),
        "asset_revisions": locked_revisions,
        "revision": revision,
        "stale": False,
        "stale_reason": "",
        "previs": None,
        "video": None,
        "video_history": list(previous.get("video_history") or []) if previous else [],
        "updated_at": time.time(),
    }
    if previous:
        # 分鏡被重建（修訂號 +1）：進行中任務作廢並與歷史任務一併保留。
        task_history = list(previous.get("video_task_history") or [])
        old_task = previous.get("video_task")
        if isinstance(old_task, dict):
            _stale_active_video_task(previous, "storyboard shot re-created")
            task_history.append(deepcopy(old_task))
        shot["video_task_history"] = task_history
        if previous.get("previs_history"):
            shot["previs_history"] = list(previous["previs_history"])
    doc["production"]["shots"][sid] = shot
    shot_node_id = f"shot:{sid}"
    _upsert_canvas_node(
        doc,
        {
            "id": shot_node_id,
            "type": "text",
            "position": {"x": 480, "y": 80 + int(order) * 180},
            "data": {
                "label": shot["title"],
                "shotId": sid,
                "text": shot["prompt"],
                "assetRevisions": locked_revisions,
                "status": "completed",
            },
        },
    )
    for aid in shot["asset_ids"]:
        _ensure_canvas_edge(doc, f"asset:{aid}", shot_node_id)
    return encode_canvas_document(doc), deepcopy(shot)


def _render_simple_3d_previs_png(
    destination: Path,
    *,
    shot_id: str,
    scene_spec: dict[str, Any],
    width: int = 640,
    height: int = 360,
) -> tuple[int, str]:
    """Render a deterministic, non-blank 3D software previs frame using Pillow."""
    bg = str(scene_spec.get("background") or "#1a1f2e")
    camera = scene_spec.get("camera") or {}
    yaw = math.radians(float(camera.get("yaw", 25.0)))
    pitch = math.radians(float(camera.get("pitch", 20.0)))
    distance = max(2.0, float(camera.get("distance", 8.0)))
    fov = max(20.0, min(110.0, float(camera.get("fov", 50.0))))
    focal = (width * 0.5) / math.tan(math.radians(fov * 0.5))

    img = Image.new("RGB", (width, height), bg)
    draw = ImageDraw.Draw(img)

    def project(x: float, y: float, z: float) -> tuple[float, float] | None:
        # Rotate world point around camera yaw/pitch
        cx, sx = math.cos(yaw), math.sin(yaw)
        cp, sp = math.cos(pitch), math.sin(pitch)
        rx = x * cx - z * sx
        rz = x * sx + z * cx
        ry = y * cp - rz * sp
        tz = y * sp + rz * cp + distance
        if tz <= 0.2:
            return None
        px = width * 0.5 + (rx * focal) / tz
        py = height * 0.55 - (ry * focal) / tz
        return (px, py)

    # Draw 3D ground grid
    for g in range(-4, 5):
        p1, p2 = project(g, 0.0, -4.0), project(g, 0.0, 4.0)
        if p1 and p2:
            draw.line([p1, p2], fill="#384461", width=1)
        p3, p4 = project(-4.0, 0.0, g), project(4.0, 0.0, g)
        if p3 and p4:
            draw.line([p3, p4], fill="#384461", width=1)

    # Draw 3D objects (characters / props)
    objects = scene_spec.get("objects") or [
        {"name": "Hero", "kind": "person", "x": 0.0, "y": 0.0, "z": 0.0, "scale": 1.0, "color": "#b7a0ce"}
    ]
    for obj in objects:
        ox = float(obj.get("x", 0.0))
        oy = float(obj.get("y", 0.0))
        oz = float(obj.get("z", 0.0))
        scale = max(0.2, float(obj.get("scale", 1.0)))
        color = str(obj.get("color") or "#b7a0ce")
        h = (1.7 if obj.get("kind") == "person" else 1.0) * scale
        w = 0.45 * scale
        base = project(ox, oy, oz)
        top = project(ox, oy + h, oz)
        left = project(ox - w, oy + h * 0.5, oz)
        right = project(ox + w, oy + h * 0.5, oz)
        if base and top and left and right:
            x0 = min(left[0], right[0], base[0] - 8)
            x1 = max(left[0], right[0], base[0] + 8)
            y0 = min(top[1], base[1])
            y1 = max(top[1], base[1])
            draw.rectangle([x0, y0, x1, y1], fill=color, outline="#ffffff", width=2)

    # Subtle framing reticle and shot label
    draw.rectangle([12, 12, width - 12, height - 12], outline="#6272a4", width=1)
    draw.text((20, 18), f"PREVIS 3D | {shot_id}", fill="#f8f8f2")

    destination.parent.mkdir(parents=True, exist_ok=True)
    img.save(destination, format="PNG")
    raw_bytes = destination.read_bytes()
    if len(raw_bytes) <= 0:
        raise ProductionPipelineError("PREVIS_EMPTY_OUTPUT", "3D previs render produced empty file")
    digest = hashlib.sha256(raw_bytes).hexdigest()
    return len(raw_bytes), digest


def render_previs_3d(
    document: dict[str, Any],
    *,
    project_id: int,
    shot_id: str,
    scene_spec: dict[str, Any] | None = None,
    output_dir: Path | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Stage 3: Activate director3d node and produce a persisted 3D previs artifact bound to shot."""
    shot_id = validate_shot_id(shot_id)
    doc = _ensure_production_state(document, project_id)
    shot = doc["production"]["shots"].get(shot_id)
    if not shot:
        raise ProductionPipelineError("SHOT_NOT_FOUND", f"shot {shot_id!r} does not exist")
    if shot.get("stale"):
        raise ProductionPipelineError(
            "STALE_UPSTREAM_ASSET",
            f"shot {shot_id!r} is stale ({shot.get('stale_reason')}); re-confirm storyboard first",
        )

    spec = deepcopy(scene_spec or {})
    spec.setdefault("camera", {"yaw": 25.0, "pitch": 20.0, "distance": 8.0, "fov": 50.0})
    spec.setdefault(
        "objects",
        [{"name": "Subject", "kind": "person", "x": 0.0, "y": 0.0, "z": 0.0, "scale": 1.0, "color": "#b7a0ce"}],
    )
    target_dir = output_dir or storage.project_dir(project_id)
    # 檔名由已驗證的 shot_id + 修訂號 + 毫秒時間 + 隨機尾碼組成；舊 Artifact 永不被覆寫。
    filename = f"previs_{shot_id}_rev{shot['revision']}_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}.png"
    dest = _confined_path(Path(target_dir), filename)
    size_bytes, sha256 = _render_simple_3d_previs_png(dest, shot_id=shot_id, scene_spec=spec)
    artifact_url = (
        storage.publish_local(dest, sync=True)
        if output_dir is None
        else str(dest)
    )

    previs = {
        "shot_id": shot_id,
        "project_id": int(project_id),
        "storyboard_revision": int(shot["revision"]),
        "asset_revisions": dict(shot["asset_revisions"]),
        "artifact_path": str(dest),
        "artifact_url": artifact_url,
        "size_bytes": size_bytes,
        "sha256": sha256,
        "scene": spec,
        "stale": False,
        "stale_reason": "",
        "rendered_at": time.time(),
    }
    old_previs = shot.get("previs")
    if isinstance(old_previs, dict) and old_previs.get("sha256") != sha256:
        # 預演內容改變：舊預演存入歷史（保留舊檔案），下游影片標記 stale 並需重新生成。
        shot.setdefault("previs_history", []).append(deepcopy(old_previs))
        reason = (
            f"previs changed from sha256 {str(old_previs.get('sha256', ''))[:12]} "
            f"to {sha256[:12]}; regenerate video"
        )
        video = shot.get("video")
        if isinstance(video, dict):
            video["stale"] = True
            video["stale_reason"] = reason
        _stale_active_video_task(shot, reason)
    shot["previs"] = previs

    previs_node_id = f"director3d:{shot_id}"
    _upsert_canvas_node(
        doc,
        {
            "id": previs_node_id,
            "type": "director3d",
            "position": {"x": 880, "y": 80 + int(shot["order"]) * 180},
            "data": {
                "label": f"{shot['title']} · 3D 预演",
                "shotId": shot_id,
                "scene": spec,
                "mediaUrl": artifact_url,
                "artifactSha256": sha256,
                "assetRevisions": dict(shot["asset_revisions"]),
                "status": "completed",
            },
        },
    )
    _ensure_canvas_edge(doc, f"shot:{shot_id}", previs_node_id)
    return encode_canvas_document(doc), deepcopy(previs)


def prepare_video_generation(
    document: dict[str, Any],
    *,
    project_id: int,
    shot_id: str,
    model_id: str,
    resolution: str = "480p",
    aspect_ratio: str = "16:9",
    generate_audio: bool = False,
    reference_videos: list[str] | None = None,
    trusted_roots: Sequence[Path | str] = (),
) -> dict[str, Any]:
    """Stage 4: Build capability-checked video generation payload from real previs & asset bindings.

    ``trusted_roots`` 僅供伺服器設定的額外媒體根目錄（例如 previs 輸出目錄）；絕不可來自文件內容。
    Previs 路徑來自可被使用者寫入的 Canvas 文件，必須屬於目前專案（FP-HARDEN-PATHS）。
    """
    doc = _ensure_production_state(document, project_id)
    shot = doc["production"]["shots"].get(shot_id)
    if not shot:
        raise ProductionPipelineError("SHOT_NOT_FOUND", f"shot {shot_id!r} does not exist")
    if shot.get("stale"):
        raise ProductionPipelineError(
            "STALE_UPSTREAM_ASSET",
            f"shot {shot_id!r} is stale ({shot.get('stale_reason')})",
        )
    previs = shot.get("previs")
    if not isinstance(previs, dict) or not previs.get("artifact_url"):
        raise ProductionPipelineError(
            "PREVIS_REQUIRED",
            f"shot {shot_id!r} requires a saved 3D previs artifact before video generation",
        )
    if previs.get("stale"):
        raise ProductionPipelineError(
            "STALE_PREVIS",
            f"3D previs for shot {shot_id!r} is stale ({previs.get('stale_reason')})",
        )
    try:
        artifact_path = resolve_project_file(project_id, str(previs.get("artifact_path") or ""), extra_roots=trusted_roots)
        empty = artifact_path.stat().st_size <= 0
    except (ProjectPathError, OSError):
        empty = True
    if empty:
        # 他專案／越界／符號連結／缺檔／空檔一律同一錯誤，不透露檔案是否存在。
        raise ProductionPipelineError("MISSING_PREVIS_ARTIFACT", PROJECT_FILE_REQUIRED_MESSAGE)

    assets = doc["production"]["assets"]
    ref_images: list[str] = []
    for aid, locked_rev in shot["asset_revisions"].items():
        asset = assets.get(aid)
        if not asset:
            raise ProductionPipelineError("MISSING_REFERENCE", f"bound asset {aid!r} does not exist")
        if int(asset["revision"]) != int(locked_rev):
            raise ProductionPipelineError(
                "ASSET_REVISION_MISMATCH",
                f"asset {aid!r} changed from locked rev {locked_rev} to rev {asset['revision']}",
            )
        ref_images.append(asset["media_url"])

    strategy = get_strategy(model_id)
    if strategy.capability != "video":
        raise ProductionPipelineError("INVALID_VIDEO_MODEL", f"model {model_id!r} is not a video strategy")

    # Enforce real model capabilities: never claim unsupported reference video or audio support.
    req_videos = list(reference_videos or [])
    if req_videos and strategy.max_reference_videos <= 0:
        raise ProductionPipelineError(
            "UNSUPPORTED_REFERENCE_VIDEO",
            f"video model {model_id!r} does not support reference_videos",
        )
    if generate_audio and not strategy.supports_generate_audio:
        raise ProductionPipelineError(
            "UNSUPPORTED_AUDIO",
            f"video model {model_id!r} does not support generate_audio",
        )

    try:
        normalized = strategy.normalize_and_validate(
            {
                "prompt": shot["prompt"],
                "duration": shot["duration"],
                "resolution": resolution,
                "aspect_ratio": aspect_ratio,
                "generate_audio": generate_audio,
                "reference_images": [previs["artifact_url"], *ref_images][: strategy.max_reference_images],
                "reference_videos": req_videos,
            }
        )
    except MediaValidationError as exc:
        raise ProductionPipelineError("CAPABILITY_VALIDATION_FAILED", str(exc)) from exc

    return {
        "project_id": int(project_id),
        "shot_id": shot_id,
        "model_id": model_id,
        "storyboard_revision": int(shot["revision"]),
        "asset_revisions": dict(shot["asset_revisions"]),
        "previs_artifact_url": previs["artifact_url"],
        "previs_sha256": previs["sha256"],
        "parameters": normalized,
    }


def record_video_output(
    document: dict[str, Any],
    *,
    project_id: int,
    shot_id: str,
    task_id: str,
    output_url: str,
    model_id: str,
    media_path: Path | str | None = None,
    expected_previs_sha256: str | None = None,
    expected_storyboard_revision: int | None = None,
    strict: bool = False,
    trusted_roots: Sequence[Path | str] = (),
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Persist stage-4 video task output on the shot and canvas node while enforcing real QC when media_path is provided.

    - 冪等：同一 task_id 重複送達回傳既有結果、不重複加入 video_history；
      已被取代而進入 video_history 的舊 task_id 一律拒收（STALE_VIDEO_OUTPUT）。
    - strict=True（自動回寫）：缺少 task_id／expected_*／media_path 即 fail closed；Shot 必須有現行 Previs
      （檔案存在且 SHA256 吻合）；task_id 必須是該 Shot 進行中的 video_task 且綁定的 Previs/修訂與 expected 一致；
      QC 必須為 PASS 才寫入。
    """
    from app.printfilm_studio.continuity_qc import (
        QC_STATUS_FAIL,
        QC_STATUS_NOT_RUN,
        QC_STATUS_PASS,
        evaluate_shot_qc,
    )

    if strict:
        raw_pid = (document.get("production") or {}).get("project_id") if isinstance(document, dict) else None
        if raw_pid is not None and int(raw_pid) != int(project_id):
            raise ProductionPipelineError("PROJECT_MISMATCH", f"document belongs to project {raw_pid}, not {project_id}")
    shot_id = validate_shot_id(shot_id)
    doc = _ensure_production_state(document, project_id)
    shot = _get_shot(doc, shot_id)
    tid = task_id.strip() if isinstance(task_id, str) else ""
    if strict:
        if not tid:
            raise ProductionPipelineError("INCOMPLETE_BINDING", "task_id is required for automatic write-back")
        if not expected_previs_sha256 or expected_storyboard_revision is None:
            raise ProductionPipelineError(
                "INCOMPLETE_BINDING", "expected_previs_sha256 and expected_storyboard_revision are required"
            )
        if media_path is None:
            raise ProductionPipelineError("INCOMPLETE_BINDING", "media_path is required so the artifact can be QC'd")

    # 晚到的舊任務輸出（previs 或分鏡修訂已變更）不得覆蓋新版本。
    current_previs_sha = (shot.get("previs") or {}).get("sha256", "")
    if expected_previs_sha256 is not None and expected_previs_sha256 != current_previs_sha:
        raise ProductionPipelineError(
            "STALE_VIDEO_OUTPUT",
            f"video output for shot {shot_id!r} was generated from an outdated previs",
        )
    if expected_storyboard_revision is not None and int(expected_storyboard_revision) != int(shot["revision"]):
        raise ProductionPipelineError(
            "STALE_VIDEO_OUTPUT",
            f"video output for shot {shot_id!r} was generated from an outdated storyboard revision",
        )

    # 冪等：同一 task_id 重複送達回傳既有結果；已被取代的舊 task_id 拒收。
    existing = shot.get("video")
    if tid and isinstance(existing, dict) and existing.get("task_id") == tid:
        return encode_canvas_document(doc), deepcopy(existing)
    if tid and any(isinstance(h, dict) and h.get("task_id") == tid for h in shot.get("video_history") or []):
        raise ProductionPipelineError("STALE_VIDEO_OUTPUT", f"task {tid!r} was superseded for shot {shot_id!r}")

    video_task = shot.get("video_task")
    if strict:
        previs = shot.get("previs")
        if not isinstance(previs, dict) or previs.get("stale") or not previs.get("sha256"):
            raise ProductionPipelineError("PREVIS_REQUIRED", f"shot {shot_id!r} has no current previs; refusing video")
        try:
            previs_file = resolve_project_file(project_id, str(previs.get("artifact_path") or ""), extra_roots=trusted_roots)
            previs_ok = hashlib.sha256(previs_file.read_bytes()).hexdigest() == previs["sha256"]
        except (ProjectPathError, OSError):
            # 路徑不屬於本專案／不存在／無法讀取：與 ProjectPathError 同一訊息，不透露他專案檔案是否存在。
            raise ProductionPipelineError("PREVIS_ARTIFACT_MISMATCH", PROJECT_FILE_REQUIRED_MESSAGE) from None
        if not previs_ok:
            raise ProductionPipelineError("PREVIS_ARTIFACT_MISMATCH", f"previs artifact of shot {shot_id!r} is missing or altered")
        if not isinstance(video_task, dict) or video_task.get("task_id") != tid:
            raise ProductionPipelineError("STALE_VIDEO_TASK", f"task {tid!r} is not the current video task of shot {shot_id!r}")
        if video_task.get("status") not in VIDEO_TASK_ACTIVE:
            raise ProductionPipelineError(
                "STALE_VIDEO_TASK", f"task {tid!r} is {video_task.get('status')!r}; late output rejected"
            )
        if (
            video_task.get("previs_sha256") != expected_previs_sha256
            or int(video_task.get("storyboard_revision") or 0) != int(expected_storyboard_revision)
        ):
            raise ProductionPipelineError("STALE_VIDEO_OUTPUT", f"task {tid!r} is bound to a different previs/revision")

    # first_frame 綁定校驗：任務已綁 first_frame_sha256 時，當前 first_frame 必須存在、非 stale 且一致。
    video_task = shot.get("video_task")
    bound_ff_sha = video_task.get("first_frame_sha256") if isinstance(video_task, dict) else None
    if bound_ff_sha is not None:
        ff = shot.get("first_frame")
        if not isinstance(ff, dict) or ff.get("stale") or ff.get("sha256") != bound_ff_sha:
            raise ProductionPipelineError("STALE_FIRST_FRAME", f"first_frame of shot {shot_id!r} is stale or changed")

    qc_status = QC_STATUS_NOT_RUN
    qc_summary: dict[str, Any] = {
        "status": QC_STATUS_NOT_RUN,
        "passed": False,
        "recommended_action": "run_media_probe",
        "issues": [],
    }
    probe_meta: dict[str, Any] = {}
    if media_path is not None:
        report = evaluate_shot_qc(
            doc,
            shot_id=shot_id,
            media_path=media_path,
            expected_kind="video",
            require_media_probe=True,
            project_id=project_id,
            trusted_roots=trusted_roots,
        )
        qc_status = report.status
        qc_summary = {
            "status": report.status,
            "passed": report.passed,
            "recommended_action": report.recommended_action,
            "issues": [
                {"code": i.code, "severity": i.severity, "message": i.message}
                for i in report.issues
            ],
        }
        if report.probe is not None:
            probe_meta = {
                "sha256": report.probe.sha256,
                "size_bytes": report.probe.size_bytes,
                "mime_type": report.probe.mime_type,
                "width": report.probe.width,
                "height": report.probe.height,
                "duration_sec": report.probe.duration_sec,
                "codec": report.probe.codec,
                "frame_rate": report.probe.frame_rate,
                "frame_count": report.probe.frame_count,
                "container_format": report.probe.container_format,
                "frame_decoded": report.probe.frame_decoded,
                "error_code": report.probe.error_code,
            }
        if report.status == QC_STATUS_FAIL:
            first_msg = report.issues[0].message if report.issues else "video artifact failed QC"
            raise ProductionPipelineError(
                "VIDEO_QC_FAILED",
                f"shot {shot_id!r} output failed QC ({first_msg})",
                details={"qc_report": qc_summary, "probe": probe_meta},
            )
        if strict and report.status != QC_STATUS_PASS:
            raise ProductionPipelineError(
                "VIDEO_QC_NOT_PASSED",
                f"shot {shot_id!r} QC status is {report.status}; automatic write-back requires PASS",
                details={"qc_report": qc_summary, "probe": probe_meta},
            )

    if isinstance(shot.get("video"), dict) and shot["video"].get("output_url"):
        shot.setdefault("video_history", []).append(deepcopy(shot["video"]))

    video_record = {
        "shot_id": shot_id,
        "project_id": int(project_id),
        "task_id": tid or task_id,
        "model_id": model_id,
        "output_url": output_url,
        "media_path": str(media_path) if media_path is not None else "",
        "storyboard_revision": int(shot["revision"]),
        "asset_revisions": dict(shot["asset_revisions"]),
        "previs_sha256": (shot.get("previs") or {}).get("sha256", ""),
        "qc_status": qc_status,
        "qc_report": qc_summary,
        "probe": probe_meta,
        "stale": False,
        "stale_reason": "",
        "completed_at": time.time(),
    }
    if bound_ff_sha is not None:
        video_record["first_frame_sha256"] = bound_ff_sha
    shot["video"] = video_record
    if isinstance(video_task, dict) and video_task.get("task_id") == tid and tid:
        now = time.time()
        video_task["status"] = "completed"
        video_task["updated_at"] = now
        video_task["finished_at"] = now
        video_task["artifact_sha256"] = probe_meta.get("sha256", "")
    video_node_id = f"video:{shot_id}"
    node_status = "completed" if qc_status in {QC_STATUS_PASS, QC_STATUS_NOT_RUN} else "qc_blocked"
    _upsert_canvas_node(
        doc,
        {
            "id": video_node_id,
            "type": "video",
            "position": {"x": 1280, "y": 80 + int(shot["order"]) * 180},
            "data": {
                "label": f"{shot['title']} · 视频",
                "shotId": shot_id,
                "taskId": task_id,
                "mediaUrl": output_url,
                "assetRevisions": dict(shot["asset_revisions"]),
                "qcStatus": qc_status,
                "status": node_status,
            },
        },
    )
    _ensure_canvas_edge(doc, f"director3d:{shot_id}", video_node_id)
    return encode_canvas_document(doc), deepcopy(video_record)


def _require_first_frame_record(shot: dict[str, Any]) -> dict[str, Any] | None:
    """Return the shot's current first_frame record; reject missing/stale/invalid values."""
    ff = shot.get("first_frame")
    if ff is None:
        return None
    if not isinstance(ff, dict) or ff.get("stale"):
        raise ProductionPipelineError("STALE_FIRST_FRAME", "first_frame is stale or invalid")
    return ff


def _require_first_frame_sha(first_frame: dict[str, Any]) -> str:
    sha = first_frame.get("sha256")
    if not isinstance(sha, str) or not sha:
        raise ProductionPipelineError("INVALID_FIRST_FRAME_SHA", "first_frame sha256 is required")
    return sha


def first_frame_is_approved(shot: dict[str, Any]) -> bool:
    """True only when first_frame exists, is not stale, is approved, and approved_sha256 matches its sha256."""
    ff = shot.get("first_frame")
    if not isinstance(ff, dict) or ff.get("stale"):
        return False
    if ff.get("approval_state") != "approved":
        return False
    return ff.get("approved_sha256") == ff.get("sha256")


def set_first_frame(
    document: dict[str, Any],
    *,
    project_id: int,
    shot_id: str,
    first_frame: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Set (or replace) the shot's first_frame record.

    Writing a new sha256 atomically resets approval_state to 'pending' and clears
    approved_sha256/approved_at/approver; changing the sha also marks any active
    video task stale (first_frame changed).
    """
    shot_id = validate_shot_id(shot_id)
    if not isinstance(first_frame, dict):
        raise ProductionPipelineError("INVALID_FIRST_FRAME", "first_frame must be a dict")
    new_sha = _require_first_frame_sha(first_frame)
    doc = _ensure_production_state(document, project_id)
    shot = _get_shot(doc, shot_id)
    if shot.get("stale"):
        raise ProductionPipelineError(
            "STALE_UPSTREAM_ASSET", f"shot {shot_id!r} is stale ({shot.get('stale_reason')})"
        )
    old_ff = _require_first_frame_record(shot)
    old_sha = old_ff.get("sha256") if old_ff is not None else None
    if old_ff is None or old_sha != new_sha:
        _stale_active_video_task(shot, "first_frame changed")
    ff = deepcopy(old_ff) if old_ff is not None else {}
    ff.update(first_frame)
    ff.setdefault("stale", False)
    ff.setdefault("stale_reason", "")
    if old_sha is None or old_sha != new_sha:
        ff["approval_state"] = "pending"
        ff["approved_sha256"] = None
        ff["approved_at"] = None
        ff["approver"] = None
    shot["first_frame"] = ff
    shot["updated_at"] = time.time()
    return encode_canvas_document(doc), deepcopy(ff)


def approve_first_frame(
    document: dict[str, Any],
    *,
    project_id: int,
    shot_id: str,
    decision: str,
    expected_first_frame_sha256: str,
    approver: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Approve or reject the current first_frame; the expected sha must match the current first_frame.sha256."""
    if decision not in {"approved", "rejected"}:
        raise ProductionPipelineError(
            "INVALID_FIRST_FRAME_DECISION", f"decision must be 'approved' or 'rejected', got {decision!r}"
        )
    shot_id = validate_shot_id(shot_id)
    doc = _ensure_production_state(document, project_id)
    shot = _get_shot(doc, shot_id)
    ff = _require_first_frame_record(shot)
    if ff is None:
        raise ProductionPipelineError("FIRST_FRAME_NOT_FOUND", f"shot {shot_id!r} has no first_frame")
    current_sha = _require_first_frame_sha(ff)
    if expected_first_frame_sha256 != current_sha:
        raise ProductionPipelineError(
            "STALE_FIRST_FRAME", f"expected_first_frame_sha256 does not match first_frame sha256"
        )
    if ff.get("approval_state") == decision and ff.get("approved_sha256") == (expected_first_frame_sha256 if decision == "approved" else None):
        # Idempotent replay of the same decision.
        return encode_canvas_document(doc), deepcopy(ff)
    ff = deepcopy(ff)
    ff["approval_state"] = decision
    if decision == "approved":
        ff["approved_sha256"] = expected_first_frame_sha256
        ff["approved_at"] = time.time()
        ff["approver"] = approver
    else:
        ff["approved_sha256"] = None
        ff["approved_at"] = None
        ff["approver"] = approver
    shot["first_frame"] = ff
    shot["updated_at"] = time.time()
    return encode_canvas_document(doc), deepcopy(ff)


def regenerate_shot(
    document: dict[str, Any], *, project_id: int, shot_id: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Mark one shot for targeted regeneration without touching other completed shots."""
    doc = _ensure_production_state(document, project_id)
    shot = doc["production"]["shots"].get(shot_id)
    if not shot:
        raise ProductionPipelineError("SHOT_NOT_FOUND", f"shot {shot_id!r} does not exist")
    # Preserve original video output in history before clearing active video slot
    if isinstance(shot.get("video"), dict) and shot["video"].get("output_url"):
        shot.setdefault("video_history", []).append(deepcopy(shot["video"]))
    # Re-lock to current confirmed asset revisions
    assets = doc["production"]["assets"]
    for aid in shot["asset_ids"]:
        asset = assets.get(aid)
        if not asset or asset.get("status") != "confirmed":
            raise ProductionPipelineError("ASSET_NOT_CONFIRMED", f"asset {aid!r} must be confirmed before regeneration")
        shot["asset_revisions"][aid] = int(asset["revision"])
    _stale_active_video_task(shot, "shot regenerated (storyboard revision bumped)")
    shot["revision"] = int(shot["revision"]) + 1
    shot["stale"] = False
    shot["stale_reason"] = ""
    shot["previs"] = None
    shot["video"] = None
    return encode_canvas_document(doc), deepcopy(shot)


def resume_production(document: dict[str, Any]) -> dict[str, Any]:
    """Inspect a reopened canvas document and return exact pending/stale stages for resumption."""
    doc = decode_canvas_document(document)
    prod = doc.get("production") or {}
    assets = prod.get("assets") or {}
    shots = prod.get("shots") or {}

    unconfirmed_assets = [aid for aid, a in assets.items() if a.get("status") != "confirmed"]
    stale_shots = [sid for sid, s in shots.items() if s.get("stale")]
    needs_previs = [
        sid for sid, s in shots.items()
        if not s.get("stale") and (not isinstance(s.get("previs"), dict) or s["previs"].get("stale"))
    ]
    needs_video = [
        sid for sid, s in shots.items()
        if not s.get("stale")
        and isinstance(s.get("previs"), dict)
        and not s["previs"].get("stale")
        and not _video_is_current(s)
    ]
    completed_shots = [sid for sid, s in shots.items() if not s.get("stale") and _video_is_current(s)]
    qc_passed_shots = [
        sid for sid in completed_shots
        if (shots[sid].get("video") or {}).get("qc_status") == "PASS"
    ]
    qc_pending_shots = [
        sid for sid in completed_shots
        if (shots[sid].get("video") or {}).get("qc_status") != "PASS"
    ]
    def _task_shots(*statuses: str) -> list[str]:
        return sorted(
            sid for sid, sh in shots.items()
            if isinstance(sh.get("video_task"), dict) and sh["video_task"].get("status") in statuses
        )

    return {
        "project_id": prod.get("project_id"),
        "in_flight_shots": _task_shots(*VIDEO_TASK_ACTIVE),
        "qc_failed_shots": _task_shots("qc_failed"),
        "failed_shots": _task_shots("failed", "cancelled"),
        "unconfirmed_assets": sorted(unconfirmed_assets),
        "stale_shots": sorted(stale_shots),
        "needs_previs": sorted(needs_previs),
        "needs_video": sorted(needs_video),
        "completed_shots": sorted(completed_shots),
        "qc_passed_shots": sorted(qc_passed_shots),
        "qc_pending_shots": sorted(qc_pending_shots),
        "complete": not (unconfirmed_assets or stale_shots or needs_previs or needs_video) and bool(completed_shots),
        "qc_complete": not (unconfirmed_assets or stale_shots or needs_previs or needs_video or qc_pending_shots) and bool(qc_passed_shots),
    }


# K02-S1：劇本→分鏡來源追蹤（純函式實作於 story_source_tracking.py；此處僅薄層匯出，避免循環匯入故置於檔尾）
from app.printfilm_studio.story_source_tracking import (  # noqa: E402,F401
    apply_script_revision,
    compute_script_sha256,
    rebind_shot_source,
    register_script_revision,
    resolve_storyboard_gate,
)
