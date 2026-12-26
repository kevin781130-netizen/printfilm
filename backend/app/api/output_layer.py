"""S-b 輸出層：無字幕母帶 concat ＋ cutpilot_handoff builder（僅專案擁有者；CPU/ffmpeg；絕不啟動 GPU）。

觸發面接線（缺口審計 G2）：批次計畫的 ``cutpilot_handoff`` 原為 ``deferred_to_output_layer``；
本模組提供最小 REST 觸發＋狀態查詢，把 ``services/cutpilot_handoff`` 的既有 builder/concat 接出來：

- ``POST /api/projects/{id}/output-layer``：owner gate（``get_owned_project_id``）→ 讀取批次計畫
  （僅 clean-feed：``burn_subtitles`` 必須為 False）→ 從製作畫布文件解析逐鏡影片產物
  （``shot.video.media_path``，非 stale、檔案存在、QC 參數一致——全部取自後端，不捏造 sha/revision）
  → 背景工作以 ffmpeg concat 串接母帶＋build handoff→ 狀態寫入 ``output_job.json``。
- ``GET  /api/projects/{id}/output-layer?batch_job_id=...``：工作狀態（none/running/completed/failed）。

fail-closed：計畫缺失／burned 計畫／作用中或已完成工作／產物缺失、stale、參數不一致 →
404/409，绝不假裝成功；回應與狀態檔**不含任何本機路徑**（failed 只回穩定碼＋通用訊息，
原始例外訊息可能含檔案路徑，一律不轉出）。可注入依賴（檔案解析器／工作執行器）供測試，
Production 預設使用 ``resolve_project_file`` 與真實 concat/build。
"""
from __future__ import annotations

import json
import math
import os
import re
import time
from fractions import Fraction
from pathlib import Path
from typing import Any, Callable

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.model_options import get_owned_project_id
from app.database import get_db
from app.services.cutpilot_handoff import (
    HANDOFF_NAME,
    CutpilotHandoffError,
    build_cutpilot_handoff,
    concat_shots_to_master,
    write_cutpilot_handoff,
)

router = APIRouter(prefix="/projects", tags=["output-layer"])

_BATCH_ID_RE = re.compile(r"^[0-9a-f]{32}$")
JOB_NAME = "output_job.json"
MASTER_NAME = "master.mp4"
PLAN_NAME = "plan.json"
# failed 狀態只回穩定碼＋通用訊息（原始例外訊息可能含本機路徑，绝不轉出）。
_SAFE_MESSAGES = {
    "CONCAT_EMPTY": "no shot files to concatenate",
    "CONCAT_MISSING": "some shot video files are missing",
    "CONCAT_FAILED": "ffmpeg concat failed",
    "MISSING_MASTER": "clean-feed master not found",
    "OFF_GRID": "shot durations are off the tick frame grid",
    "SHOTS_INVALID": "plan shots are invalid for handoff build",
    "TOO_LARGE": "handoff exceeds CutPilot size limit",
}


class OutputLayerError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


def _root() -> Path:
    env = os.environ.get("FILMPRINT_BATCH_ROOT", "").strip()
    return Path(env) if env else Path(os.environ.get("FILMPRINT_DATA_DIR", "data")) / "batches"


class OutputLayerBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    batch_job_id: str = Field(pattern=r"^[0-9a-f]{32}$")


def _batch_dir(root: Path, project_id: int, batch_id: str) -> Path:
    if type(project_id) is not int or project_id <= 0 or not _BATCH_ID_RE.match(batch_id):
        raise OutputLayerError("PLAN_NOT_FOUND", "batch plan not found")
    return root / str(project_id) / batch_id


def _load_plan(root: Path, project_id: int, batch_id: str) -> dict[str, Any]:
    batch_dir = _batch_dir(root, project_id, batch_id)
    plan_file = batch_dir / PLAN_NAME
    try:
        plan = json.loads(plan_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise OutputLayerError("PLAN_NOT_FOUND", "batch plan not found") from None
    if not isinstance(plan, dict):
        raise OutputLayerError("PLAN_NOT_FOUND", "batch plan not found")
    for key in ("batch_job_id", "project_id", "shots", "burn_subtitles", "model_selection", "payload_sha256"):
        if key not in plan:
            raise OutputLayerError("PLAN_INVALID", "batch plan is missing required fields")
    if not isinstance(plan["shots"], list) or not plan["shots"]:
        raise OutputLayerError("PLAN_INVALID", "batch plan has no shots")
    return plan


def _read_state(state_file: Path) -> dict[str, Any]:
    try:
        state = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"status": "none"}
    if not isinstance(state, dict) or state.get("status") not in ("running", "completed", "failed"):
        return {"status": "none"}
    return state


def _write_state(state_file: Path, state: dict[str, Any]) -> None:
    state_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_file.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(state, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, state_file)


def _frame_ratio(value: Any) -> tuple[int, int] | None:
    """probe 的 frame_rate → (fps_num, fps_den)；int/float/"a[/b]"/"a.b" 皆可，其餘 None。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return (value, 1) if value > 0 else None
    if isinstance(value, float):
        if not math.isfinite(value) or value <= 0:
            return None
        frac = Fraction(value).limit_denominator(1001)
        return (frac.numerator, frac.denominator)
    if isinstance(value, str):
        try:
            frac = Fraction(value.strip())
        except (ValueError, ZeroDivisionError):
            return None
        if frac <= 0:
            return None
        return (frac.numerator, frac.denominator)
    return None


def default_resolve_video_file(project_id: int, shot_id: str, media_path: str) -> Path:
    """ Production 預設解析器：resolve_project_file 安全解析＋存在檢查（失敗統一碼，不洩路徑）。"""
    from app.printfilm_studio.project_paths import ProjectPathError, resolve_project_file

    try:
        resolved = resolve_project_file(project_id, media_path)
    except (ProjectPathError, OSError, ValueError):
        raise OutputLayerError("SHOT_VIDEO_FILE_MISSING", f"shot {shot_id} video file is missing") from None
    if not resolved.is_file():
        raise OutputLayerError("SHOT_VIDEO_FILE_MISSING", f"shot {shot_id} video file is missing")
    return resolved


async def _collect_shot_videos(db: AsyncSession, project_id: int, plan_shots: list[Any]) -> tuple[list[str], dict[str, int]]:
    """從製作畫布文件取逐鏡 media_path＋QC 參數（不捏造）；任何缺口 fail-closed。"""
    from app.models_printfilm_studio import PrintfilmStudioCanvasDocument

    row = await db.scalar(
        select(PrintfilmStudioCanvasDocument).where(
            PrintfilmStudioCanvasDocument.project_id == project_id)
    )
    if row is None:
        raise OutputLayerError("PRODUCTION_CANVAS_NOT_FOUND", "project has no production canvas")
    shots = ((row.document or {}).get("production") or {}).get("shots")
    if not isinstance(shots, dict):
        raise OutputLayerError("PRODUCTION_CANVAS_NOT_FOUND", "production canvas has no shots")
    media_paths: list[str] = []
    video_info: dict[str, int] | None = None
    for item in plan_shots:
        shot_id = item.get("shot_id") if isinstance(item, dict) else None
        shot = shots.get(shot_id) if isinstance(shot_id, str) else None
        if not isinstance(shot, dict):
            raise OutputLayerError("SHOT_NOT_IN_PRODUCTION", f"shot {shot_id} is not in the production canvas")
        video = shot.get("video")
        if not isinstance(video, dict) or video.get("stale") or not video.get("media_path"):
            raise OutputLayerError("SHOT_VIDEOS_UNAVAILABLE", f"shot {shot_id} has no usable generated video")
        probe = video.get("probe") if isinstance(video.get("probe"), dict) else {}
        width, height = probe.get("width"), probe.get("height")
        ratio = _frame_ratio(probe.get("frame_rate"))
        if type(width) is not int or type(height) is not int or ratio is None:
            raise OutputLayerError("VIDEO_PARAMS_UNAVAILABLE", f"shot {shot_id} video lacks QC probe parameters")
        if video_info is None:
            video_info = {"width": width, "height": height, "fps_num": ratio[0], "fps_den": ratio[1]}
        elif (width, height, ratio) != (video_info["width"], video_info["height"], (video_info["fps_num"], video_info["fps_den"])):
            raise OutputLayerError("INCONSISTENT_VIDEO_PARAMS", "shot video QC parameters differ across the plan")
        media_paths.append(str(video["media_path"]))
    if video_info is None:
        raise OutputLayerError("SHOT_VIDEOS_UNAVAILABLE", "no usable generated videos")
    return media_paths, video_info


def default_run_job(
    batch_dir: Path,
    plan: dict[str, Any],
    shot_paths: list[str],
    state_file: Path,
    video_info: dict[str, int],
) -> None:
    """預設工作執行器：ffmpeg concat 母帶 → build handoff → 落地；狀態原子寫回（不含路徑）。"""
    try:
        master = batch_dir / MASTER_NAME
        concat_shots_to_master(shot_paths, master)
        doc = build_cutpilot_handoff(
            project_id=plan["project_id"],
            sequence_id=str(plan["batch_job_id"]),
            source_revision=str(plan["payload_sha256"]),
            model_metadata=plan["model_selection"],
            master_path=str(master),
            master_name=MASTER_NAME,
            fps_num=video_info["fps_num"],
            fps_den=video_info["fps_den"],
            width=video_info["width"],
            height=video_info["height"],
            shots=plan["shots"],
        )
        write_cutpilot_handoff(batch_dir, doc)
        _write_state(state_file, {
            "status": "completed",
            "batch_job_id": plan["batch_job_id"],
            "started_at": _started_at(state_file),
            "finished_at": time.time(),
            "shot_count": len(plan["shots"]),
            "master_file": MASTER_NAME,
            "handoff": {"file": HANDOFF_NAME, "shot_count": len(plan["shots"])},
        })
    except (CutpilotHandoffError, OSError) as exc:
        code = exc.code if isinstance(exc, CutpilotHandoffError) else "OUTPUT_JOB_FAILED"
        _write_state(state_file, {
            "status": "failed",
            "batch_job_id": plan["batch_job_id"],
            "started_at": _started_at(state_file),
            "finished_at": time.time(),
            "code": code,
            "message": _SAFE_MESSAGES.get(code, "output job failed"),
        })


def _started_at(state_file: Path) -> float:
    state = _read_state(state_file)
    return float(state.get("started_at") or time.time())


def get_video_file_resolver() -> Callable[[int, str, str], Path]:
    return default_resolve_video_file


def get_job_runner() -> Callable[..., None]:
    return default_run_job


@router.post("/{project_id}/output-layer", summary="觸發無字幕輸出層（concat 母帶＋cutpilot_handoff；僅.owner）")
async def trigger_output_layer(
    body: OutputLayerBody,
    background: BackgroundTasks,
    project_id: int = Depends(get_owned_project_id),
    db: AsyncSession = Depends(get_db),
    resolve_video_file: Callable[[int, str, str], Path] = Depends(get_video_file_resolver),
    run_job: Callable[..., None] = Depends(get_job_runner),
) -> dict[str, Any]:
    root = _root()
    try:
        plan = _load_plan(root, project_id, body.batch_job_id)
    except OutputLayerError as exc:
        raise HTTPException(status_code=404, detail={"code": exc.code, "message": "batch plan not found"}) from None
    if plan.get("burn_subtitles") is not False:
        raise HTTPException(status_code=409, detail={
            "code": "OUTPUT_NOT_APPLICABLE_BURNED",
            "message": "burned-subtitle plans do not use the clean-feed output layer"})
    batch_dir = _batch_dir(root, project_id, body.batch_job_id)
    state_file = batch_dir / JOB_NAME
    state = _read_state(state_file)
    if state["status"] == "running":
        raise HTTPException(status_code=409, detail={"code": "OUTPUT_JOB_ACTIVE", "message": "output job already running"})
    if state["status"] == "completed":
        raise HTTPException(status_code=409, detail={"code": "OUTPUT_JOB_COMPLETED", "message": "output job already completed"})
    try:
        media_paths, video_info = await _collect_shot_videos(db, project_id, plan["shots"])
        shot_paths = [
            str(resolve_video_file(project_id, str(item.get("shot_id")), media_path))
            for item, media_path in zip(plan["shots"], media_paths)
        ]
    except OutputLayerError as exc:
        raise HTTPException(status_code=409, detail={"code": exc.code, "message": str(exc)}) from None
    _write_state(state_file, {
        "status": "running",
        "batch_job_id": body.batch_job_id,
        "started_at": time.time(),
        "shot_count": len(plan["shots"]),
    })
    background.add_task(run_job, batch_dir, plan, shot_paths, state_file, video_info)
    return {
        "batch_job_id": body.batch_job_id,
        "status": "running",
        "shot_count": len(plan["shots"]),
    }


@router.get("/{project_id}/output-layer", summary="查詢輸出層工作狀態（none/running/completed/failed）")
async def output_layer_status(
    project_id: int = Depends(get_owned_project_id),
    batch_job_id: str = Query(pattern=r"^[0-9a-f]{32}$"),
) -> dict[str, Any]:
    root = _root()
    try:
        _load_plan(root, project_id, batch_job_id)
    except OutputLayerError:
        raise HTTPException(status_code=404, detail={"code": "PLAN_NOT_FOUND", "message": "batch plan not found"}) from None
    state = _read_state(_batch_dir(root, project_id, batch_job_id) / JOB_NAME)
    return {"batch_job_id": batch_job_id, **state}