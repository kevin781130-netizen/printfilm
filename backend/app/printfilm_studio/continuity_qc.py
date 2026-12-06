"""UNI-05 Continuity, Media Probe, and Targeted Retake Quality Control.

Extends PrintFilm's existing canvas production state and asset version history
without introducing a second project store or external graph engine.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import time
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PIL import Image, UnidentifiedImageError

from app.printfilm_studio.canvas.codec import decode_canvas_document, encode_canvas_document
from app.printfilm_studio.production_pipeline import (
    ProductionPipelineError,
    regenerate_shot,
)

NINE_SLOT_ROLES: tuple[str, ...] = (
    "front",
    "left_profile",
    "right_profile",
    "back",
    "closeup_face",
    "full_body",
    "costume",
    "expression_sheet",
    "action_pose",
)

MAX_TARGETED_RETAKES = 5


@dataclass(frozen=True)
class MediaProbeResult:
    valid: bool
    kind: str  # image | video | unknown
    mime_type: str
    size_bytes: int
    sha256: str
    width: int | None = None
    height: int | None = None
    duration_sec: float | None = None
    error_code: str = ""
    error_message: str = ""


@dataclass(frozen=True)
class QcIssue:
    code: str
    severity: str  # error | warning
    shot_id: str
    message: str


@dataclass
class QcReport:
    shot_id: str
    passed: bool
    issues: list[QcIssue] = field(default_factory=list)
    probe: MediaProbeResult | None = None
    recommended_action: str = "accept"  # accept | targeted_retake | confirm_upstream


def configure_character_nine_slots(
    document: dict[str, Any],
    *,
    project_id: int,
    asset_id: str,
    slots: dict[str, str],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Populate up to 9 canonical character reference slots on an existing character asset."""
    doc = decode_canvas_document(document)
    assets = (doc.get("production") or {}).get("assets") or {}
    asset = assets.get(asset_id)
    if not asset or asset.get("kind") != "character":
        raise ProductionPipelineError("CHARACTER_NOT_FOUND", f"character asset {asset_id!r} does not exist")
    if len(slots) > 9:
        raise ProductionPipelineError("TOO_MANY_REFERENCE_SLOTS", "character template allows at most 9 slots")
    validated: dict[str, str] = {}
    for role, url in slots.items():
        if role not in NINE_SLOT_ROLES:
            raise ProductionPipelineError(
                "INVALID_SLOT_ROLE",
                f"unknown character slot {role!r}; allowed: {', '.join(NINE_SLOT_ROLES)}",
            )
        if not isinstance(url, str) or not url.strip():
            raise ProductionPipelineError("INVALID_SLOT_URL", f"slot {role!r} requires a non-empty URL")
        validated[role] = url.strip()
    asset["reference_template"] = validated
    asset["reference_slots"] = [validated[r] for r in NINE_SLOT_ROLES if r in validated]
    asset["updated_at"] = time.time()
    return encode_canvas_document(doc), deepcopy(asset)


def lock_character_revision(
    document: dict[str, Any], *, project_id: int, asset_id: str, revision: int | None = None
) -> tuple[dict[str, Any], int]:
    """Lock a character's revision at the project level for cross-shot continuity."""
    doc = decode_canvas_document(document)
    prod = doc.setdefault("production", {})
    asset = (prod.get("assets") or {}).get(asset_id)
    if not asset or asset.get("kind") != "character":
        raise ProductionPipelineError("CHARACTER_NOT_FOUND", f"character asset {asset_id!r} does not exist")
    target_rev = int(revision if revision is not None else asset["revision"])
    valid_revs = {int(asset["revision"])} | {int(h["revision"]) for h in asset.get("history") or []}
    if target_rev not in valid_revs:
        raise ProductionPipelineError(
            "INVALID_REVISION",
            f"character {asset_id!r} has no revision {target_rev}",
        )
    locks = prod.setdefault("character_revision_locks", {})
    locks[asset_id] = target_rev
    return encode_canvas_document(doc), target_rev


def _detect_video_container(header: bytes) -> str | None:
    if len(header) >= 12 and header[4:8] == b"ftyp":
        return "video/mp4"
    if len(header) >= 4 and header[:4] == b"\x1a\x45\xdf\xa3":
        return "video/webm"
    return None


def _ffprobe_video(path: Path) -> tuple[int | None, int | None, float | None, bool]:
    """Run ffprobe when installed to verify a real video stream."""
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return None, None, None, False
    try:
        proc = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=width,height,duration",
                "-show_entries",
                "format=duration",
                "-of",
                "json",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return None, None, None, False
    if proc.returncode != 0:
        return None, None, None, True
    try:
        payload = json.loads(proc.stdout or "{}")
    except ValueError:
        return None, None, None, True
    streams = payload.get("streams") or []
    if not streams:
        return None, None, None, True
    stream = streams[0]
    width = int(stream["width"]) if stream.get("width") else None
    height = int(stream["height"]) if stream.get("height") else None
    raw_dur = stream.get("duration") or (payload.get("format") or {}).get("duration")
    duration = float(raw_dur) if raw_dur is not None else None
    return width, height, duration, True


def probe_media_file(path: Path | str, *, expected_kind: str) -> MediaProbeResult:
    """Verify output bytes, real media container/image headers, and reject wrong media."""
    file_path = Path(path)
    if not file_path.is_file():
        return MediaProbeResult(
            valid=False, kind="unknown", mime_type="", size_bytes=0, sha256="",
            error_code="MISSING_FILE", error_message=f"media file does not exist: {file_path}",
        )
    raw = file_path.read_bytes()
    if not raw:
        return MediaProbeResult(
            valid=False, kind="unknown", mime_type="", size_bytes=0, sha256="",
            error_code="EMPTY_FILE", error_message="media file is 0 bytes",
        )
    digest = hashlib.sha256(raw).hexdigest()

    if expected_kind == "image":
        try:
            with Image.open(file_path) as img:
                img.verify()
            with Image.open(file_path) as img:
                width, height = img.size
                fmt = (img.format or "").lower()
        except (UnidentifiedImageError, OSError, ValueError):
            return MediaProbeResult(
                valid=False, kind="unknown", mime_type="", size_bytes=len(raw), sha256=digest,
                error_code="WRONG_MEDIA_TYPE", error_message="file is not a valid decodable image",
            )
        if width <= 0 or height <= 0:
            return MediaProbeResult(
                valid=False, kind="image", mime_type=f"image/{fmt or 'unknown'}", size_bytes=len(raw), sha256=digest,
                error_code="INVALID_DIMENSIONS", error_message="image has zero dimensions",
            )
        return MediaProbeResult(
            valid=True, kind="image", mime_type=f"image/{fmt or 'png'}",
            size_bytes=len(raw), sha256=digest, width=width, height=height,
        )

    if expected_kind == "video":
        mime = _detect_video_container(raw[:32])
        if mime is None:
            return MediaProbeResult(
                valid=False, kind="unknown", mime_type="", size_bytes=len(raw), sha256=digest,
                error_code="WRONG_MEDIA_TYPE",
                error_message="file header does not match a supported video container (MP4/WebM)",
            )
        width, height, duration, probed = _ffprobe_video(file_path)
        if probed and (width is None or height is None):
            # Container header existed, but ffprobe confirmed no decodable video stream.
            return MediaProbeResult(
                valid=False, kind="video", mime_type=mime, size_bytes=len(raw), sha256=digest,
                error_code="CORRUPT_VIDEO_STREAM",
                error_message="ffprobe found no valid video stream in output file",
            )
        return MediaProbeResult(
            valid=True, kind="video", mime_type=mime,
            size_bytes=len(raw), sha256=digest, width=width, height=height, duration_sec=duration,
        )

    return MediaProbeResult(
        valid=False, kind="unknown", mime_type="", size_bytes=len(raw), sha256=digest,
        error_code="UNSUPPORTED_EXPECTED_KIND", error_message=f"unsupported expected_kind: {expected_kind}",
    )


def audit_project_continuity(document: dict[str, Any]) -> list[QcIssue]:
    """Audit character revision locking, scene continuity, and stale asset drift across all shots."""
    doc = decode_canvas_document(document)
    prod = doc.get("production") or {}
    assets = prod.get("assets") or {}
    shots = prod.get("shots") or {}
    locks = prod.get("character_revision_locks") or {}
    issues: list[QcIssue] = []

    character_seen_revs: dict[str, dict[int, list[str]]] = {}
    for shot_id, shot in sorted(shots.items()):
        if shot.get("stale"):
            issues.append(
                QcIssue(
                    code="STALE_ASSET",
                    severity="error",
                    shot_id=shot_id,
                    message=shot.get("stale_reason") or "upstream asset changed",
                )
            )
        bound = shot.get("asset_revisions") or {}
        if not bound:
            issues.append(
                QcIssue(
                    code="MISSING_REFERENCE",
                    severity="error",
                    shot_id=shot_id,
                    message="shot has no bound character or scene asset references",
                )
            )
        for aid, rev in bound.items():
            asset = assets.get(aid)
            if not asset:
                issues.append(
                    QcIssue(
                        code="MISSING_REFERENCE",
                        severity="error",
                        shot_id=shot_id,
                        message=f"referenced asset {aid!r} is missing from project",
                    )
                )
                continue
            if int(asset["revision"]) != int(rev):
                issues.append(
                    QcIssue(
                        code="STALE_ASSET",
                        severity="error",
                        shot_id=shot_id,
                        message=f"asset {aid!r} bound at rev {rev}, current rev is {asset['revision']}",
                    )
                )
            if asset.get("kind") == "character":
                character_seen_revs.setdefault(aid, {}).setdefault(int(rev), []).append(shot_id)
                if aid in locks and int(locks[aid]) != int(rev):
                    issues.append(
                        QcIssue(
                            code="CHARACTER_REVISION_MISMATCH",
                            severity="error",
                            shot_id=shot_id,
                            message=f"character {aid!r} locked at rev {locks[aid]}, shot uses rev {rev}",
                        )
                    )

    for char_id, rev_map in character_seen_revs.items():
        if len(rev_map) > 1:
            summary = ", ".join(f"rev {r}: {sids}" for r, sids in sorted(rev_map.items()))
            for sids in rev_map.values():
                for sid in sids:
                    issues.append(
                        QcIssue(
                            code="CHARACTER_REVISION_DRIFT",
                            severity="error",
                            shot_id=sid,
                            message=f"character {char_id!r} drifts across shots ({summary})",
                        )
                    )
    return issues


def evaluate_shot_qc(
    document: dict[str, Any],
    *,
    shot_id: str,
    media_path: Path | str | None = None,
    expected_kind: str = "video",
) -> QcReport:
    """Run continuity + media probe QC for a single shot and recommend an explicit action."""
    doc = decode_canvas_document(document)
    shot = ((doc.get("production") or {}).get("shots") or {}).get(shot_id)
    if not shot:
        raise ProductionPipelineError("SHOT_NOT_FOUND", f"shot {shot_id!r} does not exist")

    all_issues = [item for item in audit_project_continuity(doc) if item.shot_id == shot_id]
    probe: MediaProbeResult | None = None
    if media_path is not None:
        probe = probe_media_file(media_path, expected_kind=expected_kind)
        if not probe.valid:
            all_issues.append(
                QcIssue(
                    code=probe.error_code or "INVALID_MEDIA",
                    severity="error",
                    shot_id=shot_id,
                    message=probe.error_message,
                )
            )
    elif expected_kind == "video":
        video = shot.get("video")
        if not isinstance(video, dict) or not video.get("output_url"):
            all_issues.append(
                QcIssue(
                    code="MISSING_VIDEO_OUTPUT",
                    severity="error",
                    shot_id=shot_id,
                    message="shot has no recorded video output",
                )
            )

    passed = len(all_issues) == 0
    action = "accept"
    if not passed:
        codes = {issue.code for issue in all_issues}
        if "STALE_ASSET" in codes or "CHARACTER_REVISION_MISMATCH" in codes:
            action = "confirm_upstream"
        else:
            action = "targeted_retake"
    return QcReport(shot_id=shot_id, passed=passed, issues=all_issues, probe=probe, recommended_action=action)


def execute_targeted_retake(
    document: dict[str, Any],
    *,
    project_id: int,
    shot_id: str,
    reason: str,
    max_retakes: int = MAX_TARGETED_RETAKES,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Perform an explicit, bounded targeted retake for one shot while preserving original outputs."""
    doc = decode_canvas_document(document)
    shot = ((doc.get("production") or {}).get("shots") or {}).get(shot_id)
    if not shot:
        raise ProductionPipelineError("SHOT_NOT_FOUND", f"shot {shot_id!r} does not exist")
    retakes = list(shot.get("retake_log") or [])
    if len(retakes) >= max_retakes:
        raise ProductionPipelineError(
            "RETAKE_LIMIT_EXCEEDED",
            f"shot {shot_id!r} reached max targeted retakes ({max_retakes}); manual director review required",
        )
    updated_doc, updated_shot = regenerate_shot(doc, project_id=project_id, shot_id=shot_id)
    target = updated_doc["production"]["shots"][shot_id]
    retakes.append(
        {
            "attempt": len(retakes) + 1,
            "reason": (reason or "qc_failed").strip(),
            "timestamp": time.time(),
            "preserved_history_count": len(target.get("video_history") or []),
        }
    )
    target["retake_log"] = retakes
    return encode_canvas_document(updated_doc), deepcopy(target)
