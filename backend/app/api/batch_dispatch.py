"""S-x4 批量韌性：批量派發聚合——``POST /api/projects/{project_id}/batch-dispatch``（僅專案擁有者）。

W5（弱點審）：批量部分失敗無聚合回報（前端首敗即停、無逐鏡清單）。本模組提供帶聚合
回報的批量派發觸發面（CPU 契約面；实际 GPU 推論仍走既有單鏡派發服务）：

- fail-closed 請求驗證：空清單 → 422 ``BATCH_EMPTY``；重複 shot → 422
  ``BATCH_DUPLICATE_SHOTS``；空／過長 id → 422 ``BATCH_SHOT_ID_INVALID``。
- 逐鏡派發：綁定（previs sha/revision、首幀 sha）一律由服务端從製作畫布文件推導
  （S-x2 纪律，不收前端自報）；單鏡失敗不拖垮整批（逐鏡 catch 並續跑），錯誤不静默吞。
- 聚合回報：逐鏡 ``{shot_id, ok, code, message}``＋counts＋overall
  （``all_succeeded``／``partial``／``all_failed``）。
- 可注入依賴（單鏡派發器）供測試；Production 預設走真實 ``dispatch_production_video``。
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.model_options import get_owned_project_id
from app.database import get_db
from app.deps import get_current_user
from app.models import User
from app.printfilm_studio.production_dispatch import (
    ProductionDispatchError,
    dispatch_production_video,
)

router = APIRouter(prefix="/projects", tags=["batch-dispatch"])

MAX_BATCH_SHOTS = 200
MAX_SHOT_ID_CHARS = 128

# 單鏡派發器契约：async (db, operator, project_id, shot_id, model_id, bindings) -> dict
BatchDispatcher = Callable[[AsyncSession, User, int, str, str, dict[str, Any]], Awaitable[dict[str, Any]]]


class BatchDispatchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model_id: str = Field(min_length=1, max_length=128)
    shot_ids: list[str] = Field(max_length=MAX_BATCH_SHOTS)  # 空清單由 handler 拒（稳定碼 BATCH_EMPTY）


async def default_dispatch_shot(
    db: AsyncSession,
    operator: User,
    project_id: int,
    shot_id: str,
    model_id: str,
    bindings: dict[str, Any],
) -> dict[str, Any]:
    """Production 預設派發器：走既有單鏡派發服务（绑定為服务端推導）。"""
    return await dispatch_production_video(
        db, operator=operator, project_id=project_id, shot_id=shot_id, model_id=model_id, **bindings
    )


def get_batch_dispatcher() -> BatchDispatcher:
    return default_dispatch_shot


class BatchDispatchError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def _bindings_for_shot(shot: dict[str, Any]) -> dict[str, Any]:
    """服务端推導派發綁定（S-x2 纪律）：previs 與首幀必須可用；缺者 fail-closed 明确碼。"""
    previs = shot.get("previs")
    if not isinstance(previs, dict) or not previs.get("sha256") or previs.get("stale"):
        raise BatchDispatchError("BATCH_PREVIS_REQUIRED", "shot has no usable previs binding")
    revision = shot.get("revision")
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
        raise BatchDispatchError("BATCH_PREVIS_REQUIRED", "shot has no usable storyboard revision")
    first_frame = shot.get("first_frame")
    ff_sha = first_frame.get("sha256") if isinstance(first_frame, dict) and not first_frame.get("stale") else None
    if not isinstance(ff_sha, str) or not ff_sha:
        # S-x2 W3：首幀必填——無首幀鏡頭不得批量派發（单鏡闸的批量面同语义）。
        raise BatchDispatchError("BATCH_FIRST_FRAME_REQUIRED", "shot has no usable first frame binding")
    return {
        "expected_previs_sha256": str(previs["sha256"]),
        "expected_storyboard_revision": int(revision),
        "expected_first_frame_sha256": str(ff_sha),
    }


@router.post("/{project_id}/batch-dispatch", summary="批量派發（聚合回報；僅.owner；單鏡失敗不拖垮整批）")
async def batch_dispatch(
    body: BatchDispatchBody,
    project_id: int = Depends(get_owned_project_id),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
    dispatcher: BatchDispatcher = Depends(get_batch_dispatcher),
) -> dict[str, Any]:
    # 1) 請求级 fail-closed 驗證（先於任何畫布／派发动作）。
    if not body.shot_ids:
        raise HTTPException(status_code=422, detail={
            "code": "BATCH_EMPTY", "message": "batch dispatch requires at least one shot"})
    seen: set[str] = set()
    for shot_id in body.shot_ids:
        if not isinstance(shot_id, str) or not shot_id.strip() or len(shot_id) > MAX_SHOT_ID_CHARS:
            raise HTTPException(status_code=422, detail={
                "code": "BATCH_SHOT_ID_INVALID", "message": "batch shot ids must be non-empty short strings"})
        if shot_id in seen:
            raise HTTPException(status_code=422, detail={
                "code": "BATCH_DUPLICATE_SHOTS", "message": "batch shot ids must be unique"})
        seen.add(shot_id)

    # 2) 製作畫布文件 → shots（不捏造：一切取自後端文件）。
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

    # 3) 逐鏡派發：綁定服务端推導；單鏡失敗不拖垮整批（逐鏡交易：成功即 commit、失敗 rollback）。
    results: list[dict[str, Any]] = []
    for shot_id in body.shot_ids:
        shot = shots.get(shot_id)
        if not isinstance(shot, dict):
            results.append({"shot_id": shot_id, "ok": False, "code": "BATCH_SHOT_NOT_FOUND",
                            "message": "shot is not in the production canvas"})
            continue
        try:
            bindings = _bindings_for_shot(shot)
        except BatchDispatchError as exc:
            results.append({"shot_id": shot_id, "ok": False, "code": exc.code, "message": exc.message})
            continue
        try:
            await dispatcher(db, user, project_id, shot_id, body.model_id, bindings)
            await db.commit()
            results.append({"shot_id": shot_id, "ok": True})
        except ProductionDispatchError as exc:
            await db.rollback()
            results.append({"shot_id": shot_id, "ok": False, "code": exc.code, "message": exc.message})
        except Exception:  # noqa: BLE001 - 例外安全訊息：原始例外可能含本機路徑，绝不轉出
            await db.rollback()
            results.append({"shot_id": shot_id, "ok": False, "code": "BATCH_DISPATCH_ERROR",
                            "message": "dispatch failed"})

    # 4) 聚合：overall ＋ counts（部分失敗绝不吞成全成功）。
    succeeded = sum(1 for entry in results if entry["ok"])
    total = len(results)
    overall = "all_succeeded" if succeeded == total else ("partial" if succeeded > 0 else "all_failed")
    return {
        "overall": overall,
        "counts": {"total": total, "succeeded": succeeded, "failed": total - succeeded},
        "results": results,
    }