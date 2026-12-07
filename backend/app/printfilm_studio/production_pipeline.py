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
from copy import deepcopy
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from app.printfilm_studio.canvas.codec import decode_canvas_document, encode_canvas_document
from app.services import storage
from app.services.media_models import MediaValidationError, get_strategy


class ProductionPipelineError(ValueError):
    """Domain validation error for four-stage production workflow transitions."""

    def __init__(self, code: str, message: str):
        self.code = code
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
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Bind confirmed assets and their exact revisions into a storyboard shot."""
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
) -> dict[str, Any]:
    """Stage 4: Build capability-checked video generation payload from real previs & asset bindings."""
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
    artifact_path = Path(str(previs.get("artifact_path") or ""))
    if not artifact_path.is_file() or artifact_path.stat().st_size <= 0:
        raise ProductionPipelineError("MISSING_PREVIS_ARTIFACT", "3D previs artifact file does not exist on disk")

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
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Persist stage-4 video task output on the shot and canvas node while enforcing real QC when media_path is provided."""
    from app.printfilm_studio.continuity_qc import (
        QC_STATUS_FAIL,
        QC_STATUS_NOT_RUN,
        QC_STATUS_PASS,
        evaluate_shot_qc,
    )

    doc = _ensure_production_state(document, project_id)
    shot = doc["production"]["shots"].get(shot_id)
    if not shot:
        raise ProductionPipelineError("SHOT_NOT_FOUND", f"shot {shot_id!r} does not exist")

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
            )

    if isinstance(shot.get("video"), dict) and shot["video"].get("output_url"):
        shot.setdefault("video_history", []).append(deepcopy(shot["video"]))

    video_record = {
        "shot_id": shot_id,
        "project_id": int(project_id),
        "task_id": task_id,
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
    shot["video"] = video_record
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
    return {
        "project_id": prod.get("project_id"),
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
