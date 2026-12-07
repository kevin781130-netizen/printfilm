"""S3：Production 影片派發 REST（使用者範圍；與 MCP 共用 production_dispatch 服務）。"""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.deps import get_current_user
from app.models import User
from app.models_printfilm_studio import PrintfilmStudioCanvasDocument
from app.printfilm_studio import ensure_enabled
from app.printfilm_studio.production_dispatch import ProductionDispatchError, dispatch_production_video
from app.printfilm_studio.production_pipeline import resume_production

router = APIRouter(prefix="/printfilm-studio", tags=["printfilm-studio-production"])


class DispatchVideoRequest(BaseModel):
    """派發請求：只帶綁定與生成參數；計費歸屬一律由伺服端從專案所有權推導，不接受前端傳入。"""

    model_config = {"extra": "forbid"}

    model_id: str = Field(min_length=1, max_length=128)
    expected_previs_sha256: str = Field(min_length=64, max_length=64)
    expected_storyboard_revision: int = Field(ge=1)
    resolution: str = Field(default="480p", max_length=16)
    aspect_ratio: str = Field(default="16:9", max_length=16)
    generate_audio: bool = False
    client_request_id: str | None = Field(default=None, max_length=128)


class RetryVideoRequest(DispatchVideoRequest):
    """重試請求：沿用派發綁定；retry_of 省略時重試 Shot 目前的影片任務。"""

    retry_of: str | None = Field(default=None, max_length=128)


class CancelVideoRequest(BaseModel):
    model_config = {"extra": "forbid"}

    task_id: str | None = Field(default=None, max_length=128)


def _http(exc: ProductionDispatchError) -> HTTPException:
    return HTTPException(exc.status, {"code": exc.code, "message": exc.message})


@router.post("/projects/{project_id}/production/shots/{shot_id}/video", status_code=202)
async def dispatch_shot_video(
    project_id: Annotated[int, Path(gt=0)],
    shot_id: str,
    body: DispatchVideoRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    """派發單鏡影片生成；TaskRun 與 Shot Pending 在同一交易提交，失敗整體回滾。"""
    try:
        result = await dispatch_production_video(
            db, operator=user, project_id=project_id, shot_id=shot_id, **body.model_dump()
        )
        await db.commit()
    except ProductionDispatchError as exc:
        await db.rollback()
        raise _http(exc) from None
    except Exception:
        await db.rollback()
        raise
    return result


async def _commit_or_http(db: AsyncSession, call):
    """執行共用服務並提交；業務拒絕轉為 HTTP 錯誤，其他例外回滾後原樣拋出。"""
    try:
        result = await call
        await db.commit()
        return result
    except ProductionDispatchError as exc:
        await db.rollback()
        raise _http(exc) from None
    except Exception:
        await db.rollback()
        raise


async def _read_or_http(db: AsyncSession, call):
    try:
        return await call
    except ProductionDispatchError as exc:
        await db.rollback()
        raise _http(exc) from None


@router.post("/projects/{project_id}/production/shots/{shot_id}/cancel")
async def cancel_shot_video(
    project_id: Annotated[int, Path(gt=0)],
    shot_id: str,
    body: CancelVideoRequest | None = None,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    """請求取消 Shot 的進行中影片任務（冪等）；終止確認與 Shot 狀態寫回由既有 scheduler／S2 完成。"""
    from app.printfilm_studio.production_lifecycle import cancel_production_video

    return await _commit_or_http(db, cancel_production_video(
        db, operator=user, project_id=project_id, shot_id=shot_id, task_id=body.task_id if body else None))


@router.post("/projects/{project_id}/production/shots/{shot_id}/retry", status_code=202)
async def retry_shot_video(
    project_id: Annotated[int, Path(gt=0)],
    shot_id: str,
    body: RetryVideoRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    """正式重試：新 task_id、沿用派發流程與 Project Owner 計費；client_request_id 重送回放不重複計費。"""
    from app.printfilm_studio.production_lifecycle import retry_production_video

    return await _commit_or_http(db, retry_production_video(
        db, operator=user, project_id=project_id, shot_id=shot_id, **body.model_dump()))


@router.get("/projects/{project_id}/production/shots/{shot_id}/task")
async def shot_task_status(
    project_id: Annotated[int, Path(gt=0)],
    shot_id: str,
    task_id: str | None = None,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    """任務狀態 + 失敗原因（含可重試分類）+ 上游終止狀態 + 重試資格。"""
    from app.printfilm_studio.production_lifecycle import get_task_status

    return await _read_or_http(db, get_task_status(db, operator=user, project_id=project_id, shot_id=shot_id, task_id=task_id))


@router.get("/projects/{project_id}/production/shots/{shot_id}/retry-eligibility")
async def shot_retry_eligibility(
    project_id: Annotated[int, Path(gt=0)],
    shot_id: str,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    from app.printfilm_studio.production_lifecycle import get_retry_eligibility

    return await _read_or_http(db, get_retry_eligibility(db, operator=user, project_id=project_id, shot_id=shot_id))


@router.get("/projects/{project_id}/production/status")
async def production_status(
    project_id: Annotated[int, Path(gt=0)],
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    """重開專案後取得產線狀態（含影片完成／QC／進行中任務），需專案存取權。"""
    from app.printfilm_studio.sharing import project_for

    ensure_enabled()
    project = await project_for(db, project_id, user)
    row = await db.scalar(
        select(PrintfilmStudioCanvasDocument).where(PrintfilmStudioCanvasDocument.project_id == project.id)
    )
    if row is None:
        raise HTTPException(404, {"code": "CANVAS_NOT_FOUND", "message": "project has no production canvas"})
    doc = dict(row.document or {})
    return {
        "document_version": int(row.document_version),
        "status": resume_production(doc),
        "shots": {
            sid: {
                "video_task": shot.get("video_task"),
                "video": shot.get("video"),
            }
            for sid, shot in ((doc.get("production") or {}).get("shots") or {}).items()
        },
    }
