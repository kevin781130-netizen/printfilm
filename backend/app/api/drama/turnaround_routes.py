"""FP-G2：角色三視圖 REST——請求／人類核准鎖定／狀態。

安全語意：
- 請求三視圖：已登入人類 + 專案 owner（``get_owned_drama_project``，跨專案同形 404）
  + FP3-A 確認卡 token consume（payload 雜湊綁定本次請求）；consume 失敗不呼叫
  service、不觸發 ComfyUI。消費後才委 ``CharacterTurnaroundService.request_turnaround``
  （其 ``_comfy_post_prompt`` 為模組層函式，可 mock；真實產圖 GATED NOT RUN）。
- approve-and-lock：僅人類 session（``get_current_user``，agent token 走另一路由
  樹、無法抵達此處）；委 service 寫不可變 sha256 lock。
- status：owner 檢查後才查 task；spec 屬他專案回與未知 task 相同的 pending/空
  列表（FP-2 IDOR 教訓），不洩他專案資訊；image_paths 只回檔名。
錯誤一律不回本機路徑／內部例外訊息。
"""

from __future__ import annotations

import asyncio
from pathlib import PurePosixPath
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.database import get_db
from app.deps import get_current_user
from app.models import User
from app.services import confirmation_card as cc
from app.services.drama.access import get_owned_drama_project
from sqlalchemy.ext.asyncio import AsyncSession

router = APIRouter()

_ALLOWED_VIEWS = frozenset({"front", "side", "back"})


class TurnaroundRequestIn(BaseModel):
    character_id: int = Field(gt=0)
    prompt: str = Field(min_length=1, max_length=4000)
    costume_version: str = Field(min_length=1, max_length=128)
    views: list[str] = Field(default_factory=lambda: ["front", "side", "back"])
    seed: int | None = None
    approval_token: str = Field(min_length=1)


class ApproveLockIn(BaseModel):
    character_id: int = Field(gt=0)
    costume_version: str = Field(min_length=1, max_length=128)
    approved_images: list[dict[str, Any]] = Field(min_length=1)


def _turnaround_payload(body: TurnaroundRequestIn) -> dict[str, Any]:
    # seed 影響生成結果，必須納入 consume 雜湊：核准 A 的 seed 不得執行 B（P2）。
    # service.request_turnaround 全部生成欄位（character_id/prompt/
    # costume_version/seed）皆在此綁定；views 雖傳入但 service 固定三視圖，
    # 仍納入以維持卡與請求一致。
    return {
        "character_id": body.character_id,
        "prompt": body.prompt,
        "costume_version": body.costume_version,
        "views": list(body.views),
        "seed": body.seed,
    }


@router.post("/projects/{project_id}/turnaround/request")
async def request_turnaround(
    project_id: int,
    body: TurnaroundRequestIn,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    await get_owned_drama_project(db, project_id, user)
    if any(view not in _ALLOWED_VIEWS for view in body.views) or not body.views:
        raise HTTPException(status_code=422, detail={"code": "INVALID_VIEWS",
                                                     "message": "views must be a non-empty subset of front/side/back"})
    # consume 先於 service 呼叫：token 失效/竄改/跨專案一律拒，且不燒 GPU。
    try:
        await cc.consume_approval(
            db, project_id=project_id, token=body.approval_token,
            payload=_turnaround_payload(body),
        )
    except cc.ConfirmationCardError as exc:
        raise HTTPException(status_code=422,
                            detail={"code": exc.code, "message": "approval token rejected"}) from None
    from app.services.character_turnaround_service import CharacterTurnaroundService

    try:
        result = await asyncio.to_thread(
            CharacterTurnaroundService().request_turnaround,
            project_id, body.character_id, body.prompt, body.costume_version,
            seed=body.seed,
        )
    except RuntimeError:
        raise HTTPException(status_code=503, detail={"code": "TURNAROUND_SUBMISSION_FAILED",
                                                     "message": "turnaround submission failed"}) from None
    return {"status": result["status"], "task_id": result["task_id"],
            "prompt_ids": result["prompt_ids"], "project_id": project_id,
            "character_id": body.character_id}


@router.post("/projects/{project_id}/turnaround/approve-and-lock")
async def approve_and_lock_turnaround(
    project_id: int,
    body: ApproveLockIn,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    await get_owned_drama_project(db, project_id, user)
    from app.services.character_turnaround_service import CharacterTurnaroundService

    try:
        result = await asyncio.to_thread(
            CharacterTurnaroundService().approve_and_lock_turnaround,
            project_id, body.character_id, body.costume_version, body.approved_images,
        )
    except ValueError:
        raise HTTPException(status_code=422, detail={"code": "INVALID_APPROVED_IMAGES",
                                                     "message": "approved_images is invalid"}) from None
    except RuntimeError:
        raise HTTPException(status_code=409, detail={"code": "TURNAROUND_LOCK_FAILED",
                                                     "message": "turnaround lock failed"}) from None
    return {"status": result["status"], "lock_hash": result["lock_hash"],
            "project_id": project_id, "character_id": body.character_id}


@router.get("/projects/{project_id}/turnaround/status")
async def turnaround_status(
    project_id: int,
    task_id: str = Query(min_length=1),
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
):
    await get_owned_drama_project(db, project_id, user)
    from app.services.character_turnaround_service import (
        CharacterTurnaroundService,
        _find_spec_by_task_id,
    )

    spec = await asyncio.to_thread(_find_spec_by_task_id, task_id)
    if spec is not None and spec.project_id != project_id:
        return {"project_id": project_id, "task_id": task_id,
                "status": "pending", "image_paths": []}
    status = await asyncio.to_thread(
        CharacterTurnaroundService().get_turnaround_status, task_id)
    image_paths: list[str] = []
    for raw in status.get("image_paths") or []:
        name = PurePosixPath(str(raw).replace("\\", "/").rstrip("/")).name
        if name and name not in (".", ".."):
            image_paths.append(name)
    return {"project_id": project_id, "task_id": str(status.get("task_id", task_id)),
            "status": str(status.get("status", "pending")), "image_paths": image_paths}
