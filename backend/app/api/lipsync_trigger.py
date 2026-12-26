"""S-x3 Lipsync 觸發面：``POST /api/projects/{id}/shots/{sid}/lipsync``（僅專案擁有者；CPU 契約面；絕不啟動 GPU）。

W4（弱點審）：``lipsync_stage``／``lipsync_schedule`` 在庫但導演台無觸發面。本模組把既有
服務入口接出來（不另實作推論）：

- owner gate（``get_owned_project_id``）→ 讀製作畫布文件 → shot 必須有**成片**
  （video 存在、非 stale、media_path 可解析——缺者 409 ``LIPSYNC_VIDEO_REQUIRED``）
  → 請求對白／音軌建 ``ScenePlan`` → ``lipsync_schedule.build_schedule`` fail-closed
  契約驗證（缺口 422 透傳穩定碼）→ 轉 ``lipsync_stage`` 的 intervals 形狀
  → ``LipsyncStage.run_schedule``（既有服務入口；production 預設 runner=None）。

誠實降級（不假成功）：models_index 缺／lip 模型缺／runner 未配置 → 503
``LIPSYNC_NOT_AVAILABLE``（``reason``＝穩定碼；runner 接線前 production 恆為 NOT AVAILABLE）。
回應與錯誤**不含任何本機路徑**（執行失敗只回穩定碼＋通用訊息，原始例外訊息可能含路徑，
一律不轉出）。可注入依賴（檔案解析器／stage 工廠）供測試；GPU 推論不在本觸發面範圍。
"""
from __future__ import annotations

import math
import os
from pathlib import Path
from typing import Any, Callable

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.model_options import get_owned_project_id
from app.database import get_db
from app.services.lipsync_schedule import DialogueLine, LipsyncError, ScenePlan, build_schedule
from app.services.lipsync_stage import LipsyncStage, LipsyncStageError

router = APIRouter(prefix="/projects", tags=["lipsync-trigger"])


class LipsyncTriggerError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


class DialogueLineBody(BaseModel):
    """單句對白（時間相對 shot，毫秒）。長度／字元契約由 schedule 端 fail-closed 驗證（稳定碼）。"""

    model_config = ConfigDict(extra="forbid")

    speaker_id: str
    text: str
    start_ms: float
    end_ms: float
    subtitle_text: str | None = None
    subtitle_start_ms: float | None = None
    subtitle_end_ms: float | None = None


class LipsyncTriggerBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dialogues: list[DialogueLineBody]
    audio_track_id: str | None = Field(default=None, max_length=255)
    audio_start_ms: float | None = None
    audio_end_ms: float | None = None
    offset_ms: float = 0.0


def default_resolve_video_file(project_id: int, shot_id: str, media_path: str) -> Path:
    """Production 預設解析器：resolve_project_file 安全解析＋存在檢查（失敗統一碼，不洩路徑）。"""
    from app.printfilm_studio.project_paths import ProjectPathError, resolve_project_file

    try:
        resolved = resolve_project_file(project_id, media_path)
    except (ProjectPathError, OSError, ValueError):
        raise LipsyncTriggerError("LIPSYNC_VIDEO_FILE_MISSING", f"shot {shot_id} video file is missing") from None
    if not resolved.is_file():
        raise LipsyncTriggerError("LIPSYNC_VIDEO_FILE_MISSING", f"shot {shot_id} video file is missing")
    return resolved


def default_stage_factory(models_index_path: str) -> Any:
    """Production 預設 stage 工廠：既有 LipsyncStage 入口；runner 未配置（None）。

    runner 接線前 run_schedule 必拋 LIPSYNC_RUNNER_UNCONFIGURED → 觸發面誠實降級
    LIPSYNC_NOT_AVAILABLE，绝不假裝處理成功。
    """
    return LipsyncStage(models_index_path)


def get_video_file_resolver() -> Callable[[int, str, str], Path]:
    return default_resolve_video_file


def get_lipsync_stage_factory() -> Callable[[str], Any]:
    return default_stage_factory


def _lipsync_output_dir(project_id: int) -> Path:
    return Path(os.environ.get("FILMPRINT_DATA_DIR", "data")) / "lipsync" / str(project_id)


def _models_index_path() -> str:
    return os.environ.get("FILMPRINT_MODELS_INDEX", "models_index.json").strip() or "models_index.json"


@router.post("/{project_id}/shots/{shot_id}/lipsync", summary="觸發局部對嘴（契約面；僅.owner；不啟動 GPU）")
async def trigger_lipsync(
    shot_id: str,
    body: LipsyncTriggerBody,
    project_id: int = Depends(get_owned_project_id),
    db: AsyncSession = Depends(get_db),
    resolve_video_file: Callable[[int, str, str], Path] = Depends(get_video_file_resolver),
    stage_factory: Callable[[str], Any] = Depends(get_lipsync_stage_factory),
) -> dict[str, Any]:
    # 1) 製作畫布文件 → shot（不捏造：一切取自後端文件）。
    from app.models_printfilm_studio import PrintfilmStudioCanvasDocument

    row = await db.scalar(
        select(PrintfilmStudioCanvasDocument).where(
            PrintfilmStudioCanvasDocument.project_id == project_id)
    )
    if row is None:
        raise HTTPException(status_code=409, detail={
            "code": "PRODUCTION_CANVAS_NOT_FOUND", "message": "project has no production canvas"})
    shots = ((row.document or {}).get("production") or {}).get("shots")
    if not isinstance(shots, dict):
        raise HTTPException(status_code=409, detail={
            "code": "PRODUCTION_CANVAS_NOT_FOUND", "message": "production canvas has no shots"})
    shot = shots.get(shot_id)
    if not isinstance(shot, dict):
        raise HTTPException(status_code=404, detail={
            "code": "LIPSYNC_SHOT_NOT_FOUND", "message": f"shot {shot_id} is not in the production canvas"})

    # 2) 成片必須存在（W4/sx2 契約）：video 記錄、非 stale、media_path 可用、duration 有效。
    video = shot.get("video")
    media_path = video.get("media_path") if isinstance(video, dict) else None
    if not isinstance(video, dict) or video.get("stale") or not isinstance(media_path, str) or not media_path:
        raise HTTPException(status_code=409, detail={
            "code": "LIPSYNC_VIDEO_REQUIRED", "message": f"shot {shot_id} has no usable generated video"})
    duration = shot.get("duration")
    try:
        duration_f = float("nan") if isinstance(duration, bool) else float(duration)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        duration_f = float("nan")
    if not math.isfinite(duration_f) or duration_f <= 0:
        raise HTTPException(status_code=409, detail={
            "code": "LIPSYNC_INVALID_SHOT_DURATION", "message": f"shot {shot_id} has no usable duration"})

    # 3) 產物檔解析（注入解析器；缺檔統一碼，不洩路徑）。
    try:
        video_file = resolve_video_file(project_id, shot_id, media_path)
    except LipsyncTriggerError as exc:
        raise HTTPException(status_code=409, detail={
            "code": exc.code, "message": f"shot {shot_id} video file is missing"}) from None

    # 4) schedule 契約（既有服務入口；fail-closed；缺口透傳穩定碼）。
    lines = tuple(
        DialogueLine(
            shot_id=shot_id, speaker_id=line.speaker_id, text=line.text,
            start_ms=line.start_ms, end_ms=line.end_ms,
            subtitle_text=line.subtitle_text,
            subtitle_start_ms=line.subtitle_start_ms, subtitle_end_ms=line.subtitle_end_ms,
        )
        for line in body.dialogues
    )
    duration_ms = duration_f * 1000.0
    try:
        schedule = build_schedule(ScenePlan(
            shot_id=shot_id,
            duration_ms=duration_ms,
            audio_start_ms=0.0 if body.audio_start_ms is None else float(body.audio_start_ms),
            audio_end_ms=duration_ms if body.audio_end_ms is None else float(body.audio_end_ms),
            audio_track_id=body.audio_track_id,
            dialogues=lines,
            offset_ms=float(body.offset_ms),
        ))
    except LipsyncError as exc:
        raise HTTPException(status_code=422, detail={"code": exc.code, "message": str(exc)}) from None

    # 5) 轉 lipsync_stage 的 intervals 形狀（build_lipsync_jobs_from_schedule 契約）。
    stage_schedule = {
        "intervals": [
            {
                "shot_id": str(entry.shot_id),
                "speaker_id": entry.speaker_id,
                "start_ms": entry.line_start_ms,
                "end_ms": entry.line_end_ms,
                "audio_track_id": body.audio_track_id,
            }
            for entry in schedule.entries
        ],
    }

    # 6) stage 執行（既有服務入口）；不可用一律誠實 503 NOT AVAILABLE（不假成功）。
    try:
        stage = stage_factory(_models_index_path())
    except LipsyncStageError as exc:
        raise HTTPException(status_code=503, detail={
            "code": "LIPSYNC_NOT_AVAILABLE", "message": "lipsync service is not available",
            "reason": exc.code}) from None
    except Exception:  # noqa: BLE001 - 工廠例外一律誠實降級，原始訊息可能含路徑，绝不轉出
        raise HTTPException(status_code=503, detail={
            "code": "LIPSYNC_NOT_AVAILABLE", "message": "lipsync service is not available",
            "reason": "LIPSYNC_STAGE_UNAVAILABLE"}) from None
    try:
        outputs = stage.run_schedule(
            stage_schedule,
            video_path_map={shot_id: video_file},
            output_dir=_lipsync_output_dir(project_id),
        )
    except LipsyncStageError as exc:
        if exc.code == "LIPSYNC_RUNNER_UNCONFIGURED":
            raise HTTPException(status_code=503, detail={
                "code": "LIPSYNC_NOT_AVAILABLE", "message": "lipsync service is not available",
                "reason": exc.code}) from None
        if exc.code in ("EMPTY_SCHEDULE", "INVALID_SCHEDULE"):
            raise HTTPException(status_code=422, detail={"code": exc.code, "message": str(exc)}) from None
        if exc.code == "SHOT_VIDEO_MISSING":
            raise HTTPException(status_code=409, detail={
                "code": exc.code, "message": f"shot {shot_id} video file is missing"}) from None
        raise HTTPException(status_code=500, detail={
            "code": "LIPSYNC_PROCESSING_FAILED", "message": "lipsync processing failed"}) from None
    return {
        "status": "processed",
        "shot_id": shot_id,
        "output_count": len(outputs),
        "outputs": [Path(path).name for path in outputs],  # 只回 basename，不含本機路徑
    }