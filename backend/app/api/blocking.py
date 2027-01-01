"""白模走位預演 API（Step 2）：僅專案擁有者；輸出隔離在 ``<root>/<project_id>/``；純 CPU（Workbench），不動 GPU。

* ``POST /projects/{id}/blocking/preview``：驗證契約 → Blender headless 渲染 → 回傳任務資訊（同時間只允許 1 個任務）。
* ``GET  /projects/{id}/blocking/latest``：最新成功任務（含當時使用的契約）；沒有則 404。
* ``GET  /projects/{id}/blocking/latest/video``：最新預演 MP4。
* ``POST /projects/{id}/blocking/from-shots``（W4566）：把導演台已存的分鏡（workspace）轉成上述契約；
  ``preview=true``（預設）再走同一個預演服務與同一把鎖。
不回傳任何本機路徑。
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict

from app.api.model_options import get_owned_project_id
from app.services import director_state
from app.services.blocking.director_planning import (
    DirectorPlanError, draft_director_plan, plan_confirmation_digest, validate_director_plan,
)
from app.services.blocking.from_shots import ShotsConversionError, shots_to_blocking_spec
from app.services.storage import STATIC_ROOT
from app.services.blocking.runner import BlockingRenderError
from app.services.blocking.schema import BlockingSpecError
from app.services.blocking.service import BlockingJobService, BlockingServiceError

router = APIRouter(prefix="/projects", tags=["blocking"])

_LOCK = asyncio.Lock()
_UNAVAILABLE = {"BLENDER_BIN_MISSING", "BLENDER_BIN_NOT_FOUND", "FFMPEG_NOT_FOUND"}


def _root() -> Path:
    env = os.environ.get("FILMPRINT_BLOCKING_ROOT", "").strip()
    return Path(env) if env else Path(os.environ.get("FILMPRINT_DATA_DIR", "data")) / "blocking"


def get_service() -> BlockingJobService:
    return BlockingJobService(_root())


class PreviewBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    spec: dict[str, Any]


def _render_http(exc: BlockingRenderError) -> HTTPException:
    status = 503 if exc.code in _UNAVAILABLE else 504 if exc.code == "BLENDER_TIMEOUT" else 500
    return HTTPException(status_code=status, detail={"code": exc.code, "message": "blocking preview failed" if status == 500 else str(exc)})


@router.post("/{project_id}/blocking/preview", summary="產生白模走位預演（CPU／Workbench）")
async def create_blocking_preview(
    body: PreviewBody,
    project_id: int = Depends(get_owned_project_id),
    service: BlockingJobService = Depends(get_service),
) -> dict[str, Any]:
    if "direction" in body.spec or "spec_version" in body.spec:
        raise HTTPException(status_code=422, detail={"code": "DIRECTOR_USE_FROM_SHOTS"})
    if _LOCK.locked():
        raise HTTPException(status_code=429, detail={"code": "BLOCKING_BUSY", "message": "another preview is running"})
    async with _LOCK:
        try:
            meta = await run_in_threadpool(service.create_preview, project_id, body.spec)
        except BlockingSpecError as exc:
            raise HTTPException(status_code=422, detail={"code": exc.code, "message": str(exc)}) from exc
        except BlockingRenderError as exc:
            raise _render_http(exc) from exc
        except BlockingServiceError as exc:
            raise HTTPException(status_code=500, detail={"code": exc.code, "message": str(exc)}) from exc
    return meta


@router.get("/{project_id}/blocking/latest", summary="最新白模預演任務")
async def latest_blocking_preview(
    project_id: int = Depends(get_owned_project_id), service: BlockingJobService = Depends(get_service)
) -> dict[str, Any]:
    try:
        meta = service.latest(project_id)
    except BlockingServiceError as exc:
        raise HTTPException(status_code=500, detail={"code": exc.code, "message": str(exc)}) from exc
    if meta is None:
        raise HTTPException(status_code=404, detail={"code": "BLOCKING_NOT_FOUND"})
    return meta


@router.get("/{project_id}/blocking/latest/video", summary="最新白模預演 MP4")
async def latest_blocking_video(
    project_id: int = Depends(get_owned_project_id), service: BlockingJobService = Depends(get_service)
) -> FileResponse:
    try:
        path = service.video_path(project_id)
    except BlockingServiceError as exc:
        raise HTTPException(status_code=500, detail={"code": exc.code, "message": str(exc)}) from exc
    if path is None or not path.is_file():
        raise HTTPException(status_code=404, detail={"code": "BLOCKING_NOT_FOUND"})
    return FileResponse(path, media_type="video/mp4", headers={"Cache-Control": "no-store"})


async def _saved_workspace(project_id: int) -> dict:
    try:
        workspace = await run_in_threadpool(director_state.load_workspace, STATIC_ROOT.resolve(), project_id)
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=500, detail={"code": "WORKSPACE_UNREADABLE", "message": "unable to read workspace"}) from exc
    if not workspace:
        raise HTTPException(status_code=404, detail={"code": "WORKSPACE_NOT_FOUND"})
    return workspace


class DirectorDraftBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    shots: list[dict[str, Any]] | None = None


def _director_http(exc: DirectorPlanError) -> HTTPException:
    status = 409 if exc.detail["code"] in {"DIRECTOR_PLAN_STALE", "DIRECTOR_PLAN_UNCONFIRMED"} else 422
    return HTTPException(status_code=status, detail=exc.detail)


@router.post("/{project_id}/blocking/director-plan")
async def create_director_draft(body: DirectorDraftBody, project_id: int = Depends(get_owned_project_id)):
    workspace = await _saved_workspace(project_id)
    try:
        draft = draft_director_plan(workspace, body.shots)
        spec, stages = shots_to_blocking_spec(workspace, director_plan=draft)
    except DirectorPlanError as exc:
        raise _director_http(exc) from exc
    except BlockingSpecError as exc:
        raise HTTPException(status_code=422, detail={"code": exc.code, "message": str(exc)}) from exc
    return {"plan": draft.plan.model_dump(), "review_digest": plan_confirmation_digest(draft.plan),
            "spec": spec, "stages": stages, "status": "pending_review"}


class FromShotsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    shot_ids: list[str] | None = None   # 省略＝workspace 內全部分鏡（總長需 ≤ 60 秒）；給了就照給的順序
    preview: bool = True                # False＝只回轉換後契約與每鏡影格範圍，不渲染


@router.post("/{project_id}/blocking/from-shots", summary="導演台分鏡 → 白模預演契約（可直接預演）")
async def blocking_from_shots(
    body: FromShotsBody,
    project_id: int = Depends(get_owned_project_id),
    service: BlockingJobService = Depends(get_service),
) -> dict[str, Any]:
    workspace = await _saved_workspace(project_id)
    try:
        if any(key in workspace for key in ("director_source", "director_plan", "director_review_digest")):
            plan = validate_director_plan(workspace)
            if workspace.get("director_review_digest") != plan_confirmation_digest(plan.plan):
                raise DirectorPlanError("DIRECTOR_PLAN_UNCONFIRMED")
            spec, stages = shots_to_blocking_spec(workspace, body.shot_ids, director_plan=plan)
        else:
            spec, stages = shots_to_blocking_spec(workspace, body.shot_ids)
    except DirectorPlanError as exc:
        raise _director_http(exc) from exc
    except BlockingSpecError as exc:
        raise HTTPException(status_code=422, detail={"code": exc.code, "message": str(exc)}) from exc
    except ShotsConversionError as exc:
        raise HTTPException(status_code=422, detail={"code": exc.code, "message": str(exc)}) from exc
    if not body.preview:
        return {"spec": spec, "stages": stages}
    if _LOCK.locked():
        raise HTTPException(status_code=429, detail={"code": "BLOCKING_BUSY", "message": "another preview is running"})
    async with _LOCK:
        try:
            meta = await run_in_threadpool(service.create_preview, project_id, spec)
        except BlockingSpecError as exc:
            raise HTTPException(status_code=422, detail={"code": exc.code, "message": str(exc)}) from exc
        except BlockingRenderError as exc:
            raise _render_http(exc) from exc
        except BlockingServiceError as exc:
            raise HTTPException(status_code=500, detail={"code": exc.code, "message": str(exc)}) from exc
    return {"spec": spec, "stages": stages, "preview": meta}
