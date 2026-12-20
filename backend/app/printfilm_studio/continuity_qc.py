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
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from PIL import Image, UnidentifiedImageError

from app.printfilm_studio.canvas.codec import decode_canvas_document, encode_canvas_document
from app.printfilm_studio.project_paths import PROJECT_FILE_REQUIRED_MESSAGE, ProjectPathError, resolve_project_file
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


QC_STATUS_PASS = "PASS"
QC_STATUS_FAIL = "FAIL"
QC_STATUS_NOT_RUN = "NOT_RUN"
QC_STATUS_EXTERNAL_BLOCKED = "EXTERNAL_BLOCKED"
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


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
    codec: str = ""
    frame_rate: float | None = None
    frame_count: int | None = None
    container_format: str = ""
    frame_decoded: bool | None = None
    png_signature_valid: bool | None = None
    qc_status: str = QC_STATUS_NOT_RUN  # PASS | FAIL | NOT_RUN | EXTERNAL_BLOCKED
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
    status: str = QC_STATUS_NOT_RUN  # PASS | FAIL | NOT_RUN | EXTERNAL_BLOCKED
    issues: list[QcIssue] = field(default_factory=list)
    probe: MediaProbeResult | None = None
    recommended_action: str = "run_media_probe"  # accept | targeted_retake | confirm_upstream | external_blocked | run_media_probe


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


def _parse_frame_rate(raw: Any) -> float | None:
    text = str(raw or "").strip()
    if not text or text in {"0/0", "N/A"}:
        return None
    if "/" in text:
        num_s, den_s = text.split("/", 1)
        try:
            num, den = float(num_s), float(den_s)
        except ValueError:
            return None
        if den <= 0 or num <= 0:
            return None
        return round(num / den, 4)
    try:
        val = float(text)
    except ValueError:
        return None
    return round(val, 4) if val > 0 else None


def _ffprobe_video(
    path: Path,
) -> tuple[int | None, int | None, float | None, str, float | None, int | None, str, bool]:
    """Run ffprobe when installed to verify codec, container, resolution, duration, frame rate, and frame count."""
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return None, None, None, "", None, None, "", False
    try:
        proc = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=codec_name,width,height,duration,r_frame_rate,avg_frame_rate,nb_frames",
                "-show_entries",
                "format=duration,format_name",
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
        return None, None, None, "", None, None, "", False
    if proc.returncode != 0:
        return None, None, None, "", None, None, "", True
    try:
        payload = json.loads(proc.stdout or "{}")
    except ValueError:
        return None, None, None, "", None, None, "", True
    streams = payload.get("streams") or []
    if not streams:
        return None, None, None, "", None, None, "", True
    stream = streams[0]
    fmt_info = payload.get("format") or {}
    width = int(stream["width"]) if stream.get("width") else None
    height = int(stream["height"]) if stream.get("height") else None
    codec = str(stream.get("codec_name") or "").strip()
    container_format = str(fmt_info.get("format_name") or "").strip()
    fps = _parse_frame_rate(stream.get("avg_frame_rate")) or _parse_frame_rate(stream.get("r_frame_rate"))
    raw_frames = stream.get("nb_frames")
    try:
        frame_count = int(raw_frames) if raw_frames not in (None, "", "N/A") else None
    except (TypeError, ValueError):
        frame_count = None
    raw_dur = stream.get("duration") or fmt_info.get("duration")
    try:
        duration = float(raw_dur) if raw_dur is not None else None
    except (TypeError, ValueError):
        duration = None
    if frame_count is None and duration is not None and fps is not None and duration > 0 and fps > 0:
        frame_count = max(1, int(round(duration * fps)))
    return width, height, duration, codec, fps, frame_count, container_format, True


def _ffmpeg_decode_first_frame(path: Path) -> bool | None:
    """Actually decode at least one video frame via ffmpeg; returns None if ffmpeg is unavailable."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None
    try:
        proc = subprocess.run(
            [
                ffmpeg,
                "-v",
                "error",
                "-i",
                str(path),
                "-frames:v",
                "1",
                "-f",
                "null",
                "-",
            ],
            capture_output=True,
            text=True,
            timeout=20,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return proc.returncode == 0


def probe_media_file(
    path: Path | str,
    *,
    expected_kind: str,
    require_png_signature: bool = False,
    verify_frame_decode: bool = True,
    project_id: int | None = None,
    trusted_roots: Sequence[Path | str] = (),
) -> MediaProbeResult:
    """Verify output bytes, real media container/image headers, frame decode, and reject wrong media.

    ``project_id`` 有值時（來源為可被使用者寫入的文件欄位），路徑必須先通過 project_paths 的專案歸屬檢查
    （目前專案目錄、逐層 lstat 拒絕符號連結／junction）；不合法與不存在回傳相同的無效結果，不洩漏存在性，
    且不會對該路徑做任何讀取／解碼／ffprobe。``None`` 維持舊行為（伺服器自行產生的路徑）。
    """
    if project_id is not None:
        try:
            path = resolve_project_file(project_id, str(path), extra_roots=trusted_roots)
        except ProjectPathError:
            return MediaProbeResult(
                valid=False, kind="unknown", mime_type="", size_bytes=0, sha256="",
                qc_status=QC_STATUS_FAIL,
                error_code="INVALID_PROJECT_FILE", error_message=PROJECT_FILE_REQUIRED_MESSAGE,
            )
    file_path = Path(path)
    if not file_path.is_file():
        return MediaProbeResult(
            valid=False, kind="unknown", mime_type="", size_bytes=0, sha256="",
            qc_status=QC_STATUS_FAIL,
            error_code="MISSING_FILE", error_message=f"media file does not exist: {file_path}",
        )
    raw = file_path.read_bytes()
    if not raw:
        return MediaProbeResult(
            valid=False, kind="unknown", mime_type="", size_bytes=0, sha256="",
            qc_status=QC_STATUS_FAIL,
            error_code="EMPTY_FILE", error_message="media file is 0 bytes",
        )
    digest = hashlib.sha256(raw).hexdigest()

    if expected_kind == "image":
        has_png_sig = raw[:8] == PNG_SIGNATURE
        if require_png_signature and not has_png_sig:
            return MediaProbeResult(
                valid=False, kind="unknown", mime_type="", size_bytes=len(raw), sha256=digest,
                png_signature_valid=False, qc_status=QC_STATUS_FAIL,
                error_code="INVALID_PNG_SIGNATURE",
                error_message="file does not begin with a valid 8-byte PNG signature",
            )
        try:
            with Image.open(file_path) as img:
                img.verify()
            with Image.open(file_path) as img:
                img.load()
                width, height = img.size
                fmt = (img.format or "").lower()
        except (UnidentifiedImageError, OSError, ValueError, SyntaxError):
            return MediaProbeResult(
                valid=False, kind="unknown", mime_type="", size_bytes=len(raw), sha256=digest,
                png_signature_valid=has_png_sig if require_png_signature else None,
                qc_status=QC_STATUS_FAIL,
                error_code="WRONG_MEDIA_TYPE", error_message="file is not a valid decodable image",
            )
        if fmt == "png" and not has_png_sig:
            return MediaProbeResult(
                valid=False, kind="image", mime_type="image/png", size_bytes=len(raw), sha256=digest,
                png_signature_valid=False, qc_status=QC_STATUS_FAIL,
                error_code="INVALID_PNG_SIGNATURE", error_message="PNG signature mismatch",
            )
        if width <= 0 or height <= 0:
            return MediaProbeResult(
                valid=False, kind="image", mime_type=f"image/{fmt or 'unknown'}", size_bytes=len(raw), sha256=digest,
                png_signature_valid=has_png_sig if fmt == "png" else None,
                qc_status=QC_STATUS_FAIL,
                error_code="INVALID_DIMENSIONS", error_message="image has zero dimensions",
            )
        return MediaProbeResult(
            valid=True, kind="image", mime_type=f"image/{fmt or 'png'}",
            size_bytes=len(raw), sha256=digest, width=width, height=height,
            png_signature_valid=has_png_sig if (fmt == "png" or require_png_signature) else None,
            qc_status=QC_STATUS_PASS,
        )

    if expected_kind == "video":
        mime = _detect_video_container(raw[:32])
        if mime is None:
            return MediaProbeResult(
                valid=False, kind="unknown", mime_type="", size_bytes=len(raw), sha256=digest,
                qc_status=QC_STATUS_FAIL,
                error_code="WRONG_MEDIA_TYPE",
                error_message="file header does not match a supported video container (MP4/WebM)",
            )
        width, height, duration, codec, fps, frame_count, container_format, probed = _ffprobe_video(file_path)
        if probed and (width is None or height is None):
            return MediaProbeResult(
                valid=False, kind="video", mime_type=mime, size_bytes=len(raw), sha256=digest,
                codec=codec, frame_rate=fps, frame_count=frame_count, container_format=container_format,
                qc_status=QC_STATUS_FAIL,
                error_code="CORRUPT_VIDEO_STREAM",
                error_message="ffprobe found no valid video stream in output file",
            )
        decoded: bool | None = None
        if verify_frame_decode:
            decoded = _ffmpeg_decode_first_frame(file_path)
            if decoded is False:
                return MediaProbeResult(
                    valid=False, kind="video", mime_type=mime, size_bytes=len(raw), sha256=digest,
                    width=width, height=height, duration_sec=duration, codec=codec, frame_rate=fps,
                    frame_count=frame_count, container_format=container_format,
                    frame_decoded=False, qc_status=QC_STATUS_FAIL,
                    error_code="FRAME_DECODE_FAILED",
                    error_message="ffmpeg failed to decode a video frame from output file",
                )
        if not probed or (verify_frame_decode and decoded is None):
            return MediaProbeResult(
                valid=True, kind="video", mime_type=mime,
                size_bytes=len(raw), sha256=digest, width=width, height=height,
                duration_sec=duration, codec=codec, frame_rate=fps,
                frame_count=frame_count, container_format=container_format, frame_decoded=decoded,
                qc_status=QC_STATUS_EXTERNAL_BLOCKED,
                error_code="FFMPEG_NOT_AVAILABLE",
                error_message="ffprobe/ffmpeg not available for full stream & frame decode verification",
            )
        return MediaProbeResult(
            valid=True, kind="video", mime_type=mime,
            size_bytes=len(raw), sha256=digest, width=width, height=height,
            duration_sec=duration, codec=codec, frame_rate=fps,
            frame_count=frame_count, container_format=container_format, frame_decoded=decoded,
            qc_status=QC_STATUS_PASS,
        )

    return MediaProbeResult(
        valid=False, kind="unknown", mime_type="", size_bytes=len(raw), sha256=digest,
        qc_status=QC_STATUS_FAIL,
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
    require_media_probe: bool = True,
    project_id: int | None = None,
    trusted_roots: Sequence[Path | str] = (),
) -> QcReport:
    """Run continuity + media probe QC for a single shot with explicit PASS/FAIL/NOT_RUN/EXTERNAL_BLOCKED status."""
    doc = decode_canvas_document(document)
    shot = ((doc.get("production") or {}).get("shots") or {}).get(shot_id)
    if not shot:
        raise ProductionPipelineError("SHOT_NOT_FOUND", f"shot {shot_id!r} does not exist")

    all_issues = [item for item in audit_project_continuity(doc) if item.shot_id == shot_id]
    probe: MediaProbeResult | None = None
    if media_path is not None:
        probe = probe_media_file(
            media_path, expected_kind=expected_kind, project_id=project_id, trusted_roots=trusted_roots
        )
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

    if all_issues:
        codes = {issue.code for issue in all_issues}
        action = (
            "confirm_upstream"
            if ("STALE_ASSET" in codes or "CHARACTER_REVISION_MISMATCH" in codes)
            else "targeted_retake"
        )
        return QcReport(
            shot_id=shot_id,
            passed=False,
            status=QC_STATUS_FAIL,
            issues=all_issues,
            probe=probe,
            recommended_action=action,
        )

    if probe is not None and probe.qc_status == QC_STATUS_EXTERNAL_BLOCKED:
        return QcReport(
            shot_id=shot_id,
            passed=False,
            status=QC_STATUS_EXTERNAL_BLOCKED,
            issues=[],
            probe=probe,
            recommended_action="external_blocked",
        )

    if media_path is None and require_media_probe:
        return QcReport(
            shot_id=shot_id,
            passed=False,
            status=QC_STATUS_NOT_RUN,
            issues=[],
            probe=None,
            recommended_action="run_media_probe",
        )

    return QcReport(
        shot_id=shot_id,
        passed=True,
        status=QC_STATUS_PASS,
        issues=[],
        probe=probe,
        recommended_action="accept",
    )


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
