"""S3：Production 影片派發 REST（使用者範圍；與 MCP 共用 production_dispatch 服務）。"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Body, Depends, HTTPException, Path
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.deps import get_current_user
from app.models import User
from app.models_printfilm_studio import PrintfilmStudioCanvasDocument
from app.printfilm_studio import ensure_enabled
from app.printfilm_studio.production_dispatch import ProductionDispatchError, _from_pipeline, dispatch_production_video
from app.printfilm_studio.production_pipeline import (
    ProductionPipelineError,
    get_dispatchable_shots,
    resume_production,
    set_beat_table,
    update_shot_director_fields,
)
from app.printfilm_studio.shot_grammar import beat_table_view, shot_traceable
from app.printfilm_studio.six_section import six_section_view
from app.printfilm_studio.dialogue import continuity_view, dialogue_view
from app.printfilm_studio.slot_allocator import slot_view
from app.printfilm_studio.story_source_tracking import (
    apply_script_revision,
    rebind_shot_source,
    register_script_revision,
    tracking_enabled,
)
from app.services import storage
from app.services.preprod_budget import (
    MIN_TOTAL_SHOT_LENGTH_SEC,
    PreprodBudgetError,
    total_shot_length_sec,
)
from app.services import llm_client
from app.services.idea_to_preprod import (
    MAX_TARGET,
    MIN_TOTAL_SEC,
    IdeaToPreprodError,
    plan_from_idea,
    write_plan_to_project_async,
)
from app.services.audio_driven_timeline import (
    AudioDrivenBuildOptions,
    ScriptSceneInput,
    build_audio_driven_timeline,
)
from app.services.studio_assembly import StudioAssemblyService
from app.services.timeline_v3 import get_timeline_pin
from app.services.video_gate import get_video_gate_status

router = APIRouter(prefix="/printfilm-studio", tags=["printfilm-studio-production"])

class DispatchVideoRequest(BaseModel):
    """派發請求：只帶綁定與生成參數；計費歸屬一律由伺服端從專案所有權推導，不接受前端傳入。"""

    model_config = {"extra": "forbid"}

    model_id: str = Field(min_length=1, max_length=128)
    expected_previs_sha256: str = Field(min_length=64, max_length=64)
    expected_storyboard_revision: int = Field(ge=1)
    # G3：條件性綁定——鏡頭有首幀時必填（缺→INCOMPLETE_BINDING 422，fail-closed）；無首幀鏡頭可省略。
    expected_first_frame_sha256: str | None = Field(default=None, min_length=64, max_length=64)
    # K02：條件性綁定——鏡頭已追蹤劇本來源（storyboard_source）時兩者皆必填（缺→INCOMPLETE_BINDING 422）；舊鏡頭可省略。
    expected_script_revision: int | None = Field(default=None, ge=1)
    expected_script_sha256: str | None = Field(default=None, min_length=64, max_length=64)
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


class UpdateShotDirectorFieldsRequest(BaseModel):
    """單鏡導演審批／派發欄位更新（全部可選，未傳入者不動）。"""

    model_config = {"extra": "forbid"}

    execution_mode: str | None = Field(default=None, max_length=16)
    target_duration_sec: float | None = Field(default=None, ge=2.0, le=15.0)
    approval_status: str | None = Field(default=None, max_length=32)
    # H3-1：鏡位三維＋節拍回溯。值域由 shot_grammar 精確比對（非法值 422）。
    shot_size: str | None = Field(default=None, max_length=16)
    camera_angle: str | None = Field(default=None, max_length=16)
    camera_movement: str | None = Field(default=None, max_length=16)
    beat_id: str | None = Field(default=None, max_length=32)
    # H3-2：六段 prompt 整組替換（恰六鍵；內容由 six_section.coerce_six_section 驗證，非法 422）。
    six_section: dict[str, Any] | None = None
    # H3-3：對白列（`[]` 清空）與跨切連戲（`{}` 清空）；內容由 dialogue.py 驗證，非法 422、未綁節拍 409。
    dialogue: list[Any] | None = None
    continuity: dict[str, Any] | None = None


class SetBeatTableRequest(BaseModel):
    """H3-1：整表替換節拍表；每筆須恰為 beat_id/sequence/scene/summary/duration_sec/function/emotion。"""

    model_config = {"extra": "forbid"}

    beats: list[dict] = Field(max_length=200)


class SetReferenceBundleRequest(BaseModel):
    """H3-4：整組替換單鏡參考槽位；items 內容由 slot_allocator 驗證（非法 422）；可選 expected_document_version 做 CAS。"""

    model_config = {"extra": "forbid"}

    items: list[Any] = Field(max_length=200)
    expected_document_version: int | None = Field(default=None, ge=0)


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


@router.patch("/projects/{project_id}/production/shots/{shot_id}/director")
async def update_shot_director_fields_route(
    project_id: Annotated[int, Path(gt=0)],
    shot_id: str,
    body: UpdateShotDirectorFieldsRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    """更新單鏡導演欄位：execution_mode / target_duration_sec / approval_status。

    僅回寫畫布文件，不觸發生成；派發時再以 approval_status 與 execution_mode 作閘門。
    """
    from app.printfilm_studio.sharing import project_for

    ensure_enabled()
    project = await project_for(db, project_id, user)
    row = await db.scalar(
        select(PrintfilmStudioCanvasDocument).where(PrintfilmStudioCanvasDocument.project_id == project.id)
    )
    if row is None:
        raise HTTPException(404, {"code": "CANVAS_NOT_FOUND", "message": "project has no production canvas"})
    document, version = dict(row.document or {}), int(row.document_version)
    try:
        new_doc, shot = update_shot_director_fields(
            document,
            project_id=project.id,
            shot_id=shot_id,
            execution_mode=body.execution_mode,
            target_duration_sec=body.target_duration_sec,
            approval_status=body.approval_status,
            shot_size=body.shot_size,
            camera_angle=body.camera_angle,
            camera_movement=body.camera_movement,
            beat_id=body.beat_id,
            six_section=body.six_section,
            dialogue=body.dialogue,
            continuity=body.continuity,
        )
    except ProductionPipelineError as exc:
        # 既有缺陷修正：ProductionPipelineError 無 .status，舊寫法 _http(exc) 會 AttributeError → 500。
        raise _http(_from_pipeline(exc)) from None
    saved = await db.scalar(
        update(PrintfilmStudioCanvasDocument)
        .where(PrintfilmStudioCanvasDocument.id == row.id)
        .values(document=new_doc, document_version=version + 1, updated_by=user.id)
        .returning(PrintfilmStudioCanvasDocument.id)
        .execution_options(synchronize_session=False)
    )
    if saved is None:
        # P3-1（W2999）：比照 P2-409，包成 HTTP 409；僅此一處。
        raise _http(ProductionDispatchError("CANVAS_VERSION_CONFLICT", "canvas changed concurrently; retry", 409))
    await db.commit()
    return {"shot_id": shot_id, "shot": shot, "document_version": version + 1}


@router.get("/projects/{project_id}/production/beats")
async def get_beats_route(
    project_id: Annotated[int, Path(gt=0)],
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    """H3-1：讀節拍表；未建表誠實回 status=not_built（不假裝空表已完成）。"""
    from app.printfilm_studio.sharing import project_for

    ensure_enabled()
    project = await project_for(db, project_id, user)
    row = await db.scalar(
        select(PrintfilmStudioCanvasDocument).where(PrintfilmStudioCanvasDocument.project_id == project.id)
    )
    if row is None:
        raise HTTPException(404, {"code": "CANVAS_NOT_FOUND", "message": "project has no production canvas"})
    return {**beat_table_view((dict(row.document or {})).get("production") or {}), "document_version": int(row.document_version)}


@router.put("/projects/{project_id}/production/beats")
async def put_beats_route(
    project_id: Annotated[int, Path(gt=0)],
    body: SetBeatTableRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    """H3-1：建立／替換節拍表（CAS；被鏡頭引用的節拍不可被移除 → 409 BEAT_IN_USE）。"""
    from app.printfilm_studio.sharing import project_for

    ensure_enabled()
    project = await project_for(db, project_id, user)
    row = await db.scalar(
        select(PrintfilmStudioCanvasDocument).where(PrintfilmStudioCanvasDocument.project_id == project.id)
    )
    if row is None:
        raise HTTPException(404, {"code": "CANVAS_NOT_FOUND", "message": "project has no production canvas"})
    document, version = dict(row.document or {}), int(row.document_version)
    try:
        new_doc, view = set_beat_table(document, project_id=project.id, beats=body.beats)
    except ProductionPipelineError as exc:
        raise _http(_from_pipeline(exc)) from None
    saved = await db.scalar(
        update(PrintfilmStudioCanvasDocument)
        .where(PrintfilmStudioCanvasDocument.id == row.id, PrintfilmStudioCanvasDocument.document_version == version)
        .values(document=new_doc, document_version=version + 1, updated_by=user.id)
        .returning(PrintfilmStudioCanvasDocument.id)
        .execution_options(synchronize_session=False)
    )
    if saved is None:
        # P2-409（Solar QA W2991）：CAS 0 rows 必須包成 HTTP 409（沿用 _http 慣用法）；
        # 直接丟 ProductionDispatchError 會洩 500（無全域 handler）。僅改本分支，不动其他錯誤路徑。
        raise _http(ProductionDispatchError("CANVAS_VERSION_CONFLICT", "canvas changed concurrently; retry", 409))
    await db.commit()
    return {**view, "document_version": version + 1}


@router.get("/projects/{project_id}/production/shots/{shot_id}/slots")
async def get_shot_slots_route(
    project_id: Annotated[int, Path(gt=0)],
    shot_id: str,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    """H3-4：唯讀輸出單鏡 9/3/3 分配結果（含 decision_log）；已存 bundle 損壞 → 409 SLOT_INVALID_STORED。"""
    from app.printfilm_studio.production_pipeline import build_shot_slot_allocation
    from app.printfilm_studio.sharing import project_for

    ensure_enabled()
    project = await project_for(db, project_id, user)
    row = await db.scalar(
        select(PrintfilmStudioCanvasDocument).where(PrintfilmStudioCanvasDocument.project_id == project.id)
    )
    if row is None:
        raise HTTPException(404, {"code": "CANVAS_NOT_FOUND", "message": "project has no production canvas"})
    try:
        view = build_shot_slot_allocation(dict(row.document or {}), project_id=project.id, shot_id=shot_id)
    except ProductionPipelineError as exc:
        raise _http(_from_pipeline(exc)) from None
    return {**view, "document_version": int(row.document_version)}


@router.put("/projects/{project_id}/production/shots/{shot_id}/reference-bundle")
async def put_shot_reference_bundle_route(
    project_id: Annotated[int, Path(gt=0)],
    shot_id: str,
    body: SetReferenceBundleRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    """H3-4：整組替換單鏡參考槽位（CAS；`[]` 清空；非法／缺必備項／受保護項超槽 422、版本衝突 409）。"""
    from app.printfilm_studio.production_pipeline import set_shot_reference_bundle
    from app.printfilm_studio.sharing import project_for

    ensure_enabled()
    project = await project_for(db, project_id, user)
    row = await db.scalar(
        select(PrintfilmStudioCanvasDocument).where(PrintfilmStudioCanvasDocument.project_id == project.id)
    )
    if row is None:
        raise HTTPException(404, {"code": "CANVAS_NOT_FOUND", "message": "project has no production canvas"})
    document, version = dict(row.document or {}), int(row.document_version)
    if body.expected_document_version is not None and body.expected_document_version != version:
        raise _http(ProductionDispatchError("CANVAS_VERSION_CONFLICT", "canvas changed since you loaded it; reload and retry", 409))
    try:
        new_doc, view = set_shot_reference_bundle(document, project_id=project.id, shot_id=shot_id, items=body.items)
    except ProductionPipelineError as exc:
        raise _http(_from_pipeline(exc)) from None
    saved = await db.scalar(
        update(PrintfilmStudioCanvasDocument)
        .where(PrintfilmStudioCanvasDocument.id == row.id, PrintfilmStudioCanvasDocument.document_version == version)
        .values(document=new_doc, document_version=version + 1, updated_by=user.id)
        .returning(PrintfilmStudioCanvasDocument.id)
        .execution_options(synchronize_session=False)
    )
    if saved is None:
        raise _http(ProductionDispatchError("CANVAS_VERSION_CONFLICT", "canvas changed concurrently; retry", 409))
    await db.commit()
    return {**view, "document_version": version + 1}


@router.get("/projects/{project_id}/production/shots/{shot_id}/h3-prompt")
async def get_h3_prompt_route(
    project_id: Annotated[int, Path(gt=0)],
    shot_id: str,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    """H3-2：唯讀輸出單鏡六段純文字 prompt；六段未齊／鏡頭不可回溯 → 409（不輸出半成品）。"""
    from app.printfilm_studio.production_pipeline import build_shot_h3_prompt
    from app.printfilm_studio.sharing import project_for

    ensure_enabled()
    project = await project_for(db, project_id, user)
    row = await db.scalar(
        select(PrintfilmStudioCanvasDocument).where(PrintfilmStudioCanvasDocument.project_id == project.id)
    )
    if row is None:
        raise HTTPException(404, {"code": "CANVAS_NOT_FOUND", "message": "project has no production canvas"})
    try:
        prompt = build_shot_h3_prompt(dict(row.document or {}), project_id=project.id, shot_id=shot_id)
    except ProductionPipelineError as exc:
        raise _http(_from_pipeline(exc)) from None
    return {"shot_id": shot_id, "prompt": prompt, "document_version": int(row.document_version)}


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
    return production_view(dict(row.document or {}), int(row.document_version))


@router.get("/projects/{project_id}/production/shots/{shot_id}/assets")
async def production_shot_assets(
    project_id: Annotated[int, Path(gt=0)],
    shot_id: Annotated[str, Path(min_length=1, max_length=128)],
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    """單鏡引用的資產（唯讀）：依 shot.asset_ids 順序解析成畫布資產；找不到的 id 以 present=false 列出，
    不被靜默略過（前端據此顯示「缺少」）。需專案存取權；shot 不存在 → 404 SHOT_NOT_FOUND。"""
    from app.printfilm_studio.sharing import project_for

    ensure_enabled()
    project = await project_for(db, project_id, user)
    row = await db.scalar(
        select(PrintfilmStudioCanvasDocument).where(PrintfilmStudioCanvasDocument.project_id == project.id)
    )
    if row is None:
        raise HTTPException(404, {"code": "CANVAS_NOT_FOUND", "message": "project has no production canvas"})
    view = production_view(dict(row.document or {}), int(row.document_version))
    shot = view["shots"].get(shot_id)
    if shot is None:
        raise HTTPException(404, {"code": "SHOT_NOT_FOUND", "message": "shot not found"})
    ids = [i for i in (shot.get("asset_ids") or []) if isinstance(i, str)]
    assets = [
        {**view["assets"][aid], "present": True} if aid in view["assets"] else {"asset_id": aid, "present": False}
        for aid in ids
    ]
    return {
        "project_id": project.id,
        "shot_id": shot_id,
        "document_version": view["document_version"],
        "asset_ids": ids,
        "asset_revisions": shot.get("asset_revisions") or {},
        "assets": assets,
    }


def _gpu_gate_payload() -> dict:
    """統一 GPU gate 狀態 payload。

    - 前端 LongstoryAndGatePanel 需要的 ``state`` / ``queued`` 欄位；
    - 既有診斷欄位 ``name`` / ``max_concurrency`` / ``idle`` / ``active_task`` /
      ``queue_depth`` / ``queued_tasks``（既有測試契約）。
    ``video_gate.py`` 正由他人同步修復，故整段以 try/except 防禦，失敗時回 standby。
    """
    try:
        raw = get_video_gate_status()
        status = dict(raw) if isinstance(raw, dict) else {}
    except Exception:  # pragma: no cover - video_gate 同步修復期間的防禦性降級
        status = {}

    active_task = status.get("active_task")
    try:
        queue_depth = max(0, int(status.get("queue_depth") or 0))
    except (TypeError, ValueError):
        queue_depth = 0
    idle = bool(status.get("idle", active_task is None))
    if active_task is not None:
        state = "running"
    elif queue_depth > 0:
        state = "queued"
    elif idle:
        state = "idle"
    else:
        state = "standby"
    try:
        max_concurrency = int(status.get("max_concurrency") or 1)
    except (TypeError, ValueError):
        max_concurrency = 1
    queued_tasks = status.get("queued_tasks")
    if not isinstance(queued_tasks, list):
        queued_tasks = []
    return {
        "name": str(status.get("name") or "video-gate"),
        "max_concurrency": max_concurrency,
        "idle": idle,
        "active_task": active_task,
        "queue_depth": queue_depth,
        "queued_tasks": queued_tasks,
        # 前端契約欄位
        "state": state,
        "queued": queue_depth,
    }


@router.get("/gpu-gate/status")
async def gpu_gate_status_global(user: User = Depends(get_current_user)) -> dict:
    """全域 GPU gate 狀態（前端 LongstoryAndGatePanel 輪詢；單卡 max_concurrency=1）。

    不依賴 project_id：前端面板在專案尚未開啟時也要能顯示排隊／空閒狀態。
    """
    return _gpu_gate_payload()


@router.get("/projects/{project_id}/production/shots/{shot_id}/gpu-gate/status")
async def gpu_gate_status(
    project_id: Annotated[int, Path(gt=0)],
    shot_id: str,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    """Get video gate status for GPU-heavy task coordination.
    
    Returns structured JSON with gate state: active_task, queue_depth, idle status,
    and max_concurrency=1 (single RTX 5090 strict mutex).
    """
    from app.printfilm_studio.sharing import project_for

    ensure_enabled()
    project = await project_for(db, project_id, user)
    
    # Verify project access
    row = await db.scalar(
        select(PrintfilmStudioCanvasDocument).where(PrintfilmStudioCanvasDocument.project_id == project.id)
    )
    if row is None:
        raise HTTPException(404, {"code": "CANVAS_NOT_FOUND", "message": "project has no production canvas"})
    
    return _gpu_gate_payload()


class AssembleEpisodeRequest(BaseModel):
    """一鍵合成成片請求：僅收集可派發鏡頭，建立時間軸並組裝；可選真實 FFmpeg 渲染。"""

    model_config = {"extra": "forbid"}

    render_mp4: bool = Field(default=False, description="是否呼叫 FFmpeg 產出真實 MP4；false 僅產出 plan 與 pin")
    media_path_map: dict[str, str] | None = Field(
        default=None, description="media_ref -> 本機檔案路徑對應表；未提供時嘗試從專案媒體目錄解析"
    )
    cut_name: str = Field(default="assemble_cut", max_length=64, description="時間軸切名（slug）")
    domain: str = Field(default="studio", max_length=16, description="assembly domain: studio / drama / project")


class AssembleEpisodeResult(BaseModel):
    pin_id: int
    plan_digest: str
    rendered: bool
    output_mp4: str | None = None
    size_bytes: int | None = None
    duration_sec: float | None = None
    missing_assets: list[str] = Field(default_factory=list)


@router.post(
    "/projects/{project_id}/production/assemble-episode",
    response_model=AssembleEpisodeResult,
    summary="一鍵合成成片 MP4（W296 缺口 3）",
    description=(
        "僅收集 approval_status='approved' 且 execution_mode!='skip' 的鏡頭，"
        "呼叫 audio_driven_timeline 寫入 KNIFE-12 時間軸並產出 TimelinePin，"
        "再呼叫 StudioAssemblyService 產出確定性 AssemblyPlan＋SHA256。"
        "若 render_mp4=True 且全部素材可讀，直接呼叫 FFmpeg 產出真實 MP4；"
        "若素材缺失，誠實回傳 rendered=false 與 missing_assets，絕不偽造渲染成功。"
    ),
)
async def assemble_episode(
    project_id: Annotated[int, Path(gt=0)],
    body: AssembleEpisodeRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> AssembleEpisodeResult:
    from app.printfilm_studio.sharing import project_for

    ensure_enabled()
    project = await project_for(db, project_id, user)
    row = await db.scalar(
        select(PrintfilmStudioCanvasDocument).where(PrintfilmStudioCanvasDocument.project_id == project.id)
    )
    if row is None:
        raise HTTPException(404, {"code": "CANVAS_NOT_FOUND", "message": "project has no production canvas"})
    document = dict(row.document or {})

    dispatchable = get_dispatchable_shots(document, project_id)
    if not dispatchable:
        raise HTTPException(
            400,
            {"code": "NO_DISPATCHABLE_SHOTS", "message": "沒有可派發的鏡頭（需 approval_status=approved 且 execution_mode!=skip）"},
        )

    # FP180-A4 前製預算閘門（審核包送審＝真實成片渲染前）：成片總鏡長 >= 181 秒才可送審。
    # render_mp4=False 僅產出時間軸 pin/plan（內部準備，非送審），不觸發本閘門。
    if body.render_mp4:
        try:
            preprod_total = total_shot_length_sec(dispatchable)
        except PreprodBudgetError as exc:
            raise HTTPException(
                422,
                {"code": "PREPROD_TOTAL_LENGTH_INVALID", "message": f"成片總鏡長無法計算（缺 duration/非法值）：{exc}"},
            ) from None
        if preprod_total < MIN_TOTAL_SHOT_LENGTH_SEC:
            gap = MIN_TOTAL_SHOT_LENGTH_SEC - preprod_total
            # 顯示用四捨五入到 2 位（避免浮點累加雜訊：180.00000000000003 只顯示 180.0）；
            # 判斷仍使用精確值 preprod_total（不得因顯示四捨五入而放寬門檻）。
            raise HTTPException(
                422,
                {
                    "code": "PREPROD_TOTAL_LENGTH_INSUFFICIENT",
                    "message": (
                        f"成片總鏡長 {round(preprod_total, 2)} 秒 < 前製預算門檻 "
                        f"{MIN_TOTAL_SHOT_LENGTH_SEC} 秒，尚缺 {round(gap, 2)} 秒；"
                        f"送審前請補足鏡長（fail-closed）"
                    ),
                },
            )

    # 將可派發鏡頭轉為音驅時間軸場景
    scenes = []
    for idx, shot in enumerate(dispatchable, start=1):
        asset_ids = shot.get("asset_ids") or []
        video_asset_ref = str(asset_ids[0]) if asset_ids else ""
        scenes.append(
            ScriptSceneInput(
                scene_index=idx,
                narration_text=str(shot.get("prompt") or ""),
                visual_prompt=str(shot.get("prompt") or ""),
                video_asset_ref=video_asset_ref,
                min_duration_ms=int(float(shot.get("target_duration_sec") or 5.0) * 1000),
            )
        )

    # 建立時間軸切並自動 pin
    result = await build_audio_driven_timeline(
        db,
        project_id,
        scenes,
        options=AudioDrivenBuildOptions(
            cut_name=body.cut_name,
            auto_pin=True,
            title=f"Episode assemble {project_id}",
            description="W296 一鍵合成成片",
            actor_id=user.id,
        ),
    )
    pin = result.pin
    if pin is None:
        raise HTTPException(500, {"code": "PIN_NOT_CREATED", "message": "時間軸 pin 未成功建立"})
    await db.commit()
    await db.refresh(pin)

    # 建立確定性 AssemblyPlan
    plan = await StudioAssemblyService().plan_for_pin(
        db, project_id, int(pin.id), domain=body.domain
    )
    plan_digest = plan.digest

    if not body.render_mp4:
        return AssembleEpisodeResult(
            pin_id=int(pin.id),
            plan_digest=plan_digest,
            rendered=False,
        )

    # 檢查素材可讀性並決定是否可渲染
    # 既有潛藏 bug（FP180-A4-WIRE 修復）：模組頂層 fastapi Path 遮蔽 pathlib.Path，
    # L475 原 `Path(storage.project_dir(...))` 實際呼叫 fastapi.params.Path 必 AssertionError；
    # 改用檔內既有慣例 FsPath（同 L588/L628）。
    from pathlib import Path as FsPath

    media_refs = list(plan.media_refs)
    project_media_dir = FsPath(storage.project_dir(project_id))
    resolved_map: dict[str, str] = dict(body.media_path_map or {})
    missing: list[str] = []

    for ref in media_refs:
        if ref in resolved_map:
            continue
        candidate = project_media_dir / ref
        if candidate.is_file():
            resolved_map[ref] = str(candidate)
        else:
            missing.append(ref)

    if missing:
        return AssembleEpisodeResult(
            pin_id=int(pin.id),
            plan_digest=plan_digest,
            rendered=False,
            missing_assets=missing,
        )

    # 真實 FFmpeg 渲染（在執行緒池中跑，避免阻塞事件迴圈）
    output_dir = project_media_dir
    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / f"episode_{project_id}_{pin.id}.mp4"
    if output_path.exists():
        output_path.unlink()

    from fastapi.concurrency import run_in_threadpool
    from app.services.ffmpeg_plan_compiler import render_assembly_plan_with_ffmpeg

    evidence = await run_in_threadpool(
        render_assembly_plan_with_ffmpeg,
        plan,
        resolved_map,
        str(output_path),
    )

    return AssembleEpisodeResult(
        pin_id=int(pin.id),
        plan_digest=plan_digest,
        rendered=True,
        output_mp4=str(output_path),
        size_bytes=evidence.size_bytes,
        duration_sec=evidence.elapsed_sec,
    )


# ---------------------------------------------------------------------------
# G3-S4：首幀生成與核准路由（#W884；設計 G3_DESIGN_V1_1 §3/§5/§7）
#
#   POST /projects/{project_id}/production/shots/{shot_id}/first-frame
#       S1 FirstFrameAdapter.generate（gate/executor/gpu_lock 可注入；測試以
#       monkeypatch 替換 _new_first_frame_adapter，不碰 GPU/ComfyUI）。
#       成功後以 S2 set_first_frame 落庫；寫入一律走 S4a
#       canvas save(trusted_first_frame_write=True)，且只在此路由傳 True。
#   POST /projects/{project_id}/production/first-frame/approve
#       S2 approve_first_frame（decision approve/reject 正規化、必帶
#       expected_first_frame_sha256 防竄改、同決策冪等回放）。
#   記錄 artifact_path 存 S1 原生絕對 png_path（＝previs 慣例 str(dest)，
#   production_pipeline.py:681；S3 _verified_first_frame_file 以
#   resolve_project_file(is_url=False) 解析同一慣例，絕對路徑放行專案內）。
#   ProductionPipelineError 無 .status：本段自建 code→HTTP 映射（對齊 S3 語彙）。
# ---------------------------------------------------------------------------


class FirstFrameGenerateRequest(BaseModel):
    model_config = {"extra": "forbid"}

    prompt: str = Field(min_length=1, max_length=4000)
    aspect_ratio: str = Field(default="16:9", min_length=1, max_length=16)
    seed: int | None = Field(default=None, ge=0)
    reference_media_urls: list[str] = Field(default_factory=list, max_length=16)
    client_request_id: str | None = Field(default=None, min_length=1, max_length=64)


class FirstFrameApproveRequest(BaseModel):
    model_config = {"extra": "forbid"}

    shot_id: str = Field(min_length=1, max_length=64)
    decision: str = Field(min_length=4, max_length=8)  # approve/reject，正規化為 approved/rejected
    expected_first_frame_sha256: str = Field(min_length=64, max_length=64)


_FIRST_FRAME_DECISIONS = {
    "approve": "approved",
    "approved": "approved",
    "reject": "rejected",
    "rejected": "rejected",
}

# ProductionPipelineError 無 .status：404 找不到、409 衝突/過期、422 形狀錯（對齊 S3 dispatch）。
_FIRST_FRAME_PIPELINE_STATUS = {
    "SHOT_NOT_FOUND": 404,
    "FIRST_FRAME_NOT_FOUND": 404,
    "STALE_FIRST_FRAME": 409,
    "FIRST_FRAME_REQUIRED": 409,
    "STALE_UPSTREAM_ASSET": 409,
    "INVALID_SHOT_ID": 422,
    "INVALID_FIRST_FRAME": 422,
    "INVALID_FIRST_FRAME_SHA": 422,
    "INVALID_FIRST_FRAME_DECISION": 422,
}


def _first_frame_http(exc: ProductionPipelineError) -> HTTPException:
    return HTTPException(
        _FIRST_FRAME_PIPELINE_STATUS.get(exc.code, 500), {"code": exc.code, "message": str(exc)}
    )


def _new_first_frame_adapter():
    """生產預設 adapter：video_gate 單例＋本機 Comfy executor＋gpu_mutex；模型三件套未配置即 503 fail-closed。"""
    from pathlib import Path as FsPath

    from app.services.first_frame_generator import ComfyHttpExecutor, FirstFrameAdapter, GpuMutexLock
    from app.services.video_gate import video_gate

    return FirstFrameAdapter(
        gate=video_gate,
        executor=ComfyHttpExecutor(),
        gpu_lock=GpuMutexLock(),
        settings={},
        static_root=FsPath(storage.STATIC_ROOT),
    )


def _public_first_frame(first_frame: object) -> dict | None:
    """首幀對外視圖（§7）：不含伺服端 artifact_path／client_request_id 詳情。"""
    if not isinstance(first_frame, dict):
        return None
    generation = first_frame.get("generation") if isinstance(first_frame.get("generation"), dict) else {}
    return {
        "sha256": first_frame.get("sha256"),
        "media_url": first_frame.get("media_url"),
        "width": first_frame.get("width"),
        "height": first_frame.get("height"),
        "approval_state": first_frame.get("approval_state"),
        "stale": first_frame.get("stale"),
        "stale_reason": first_frame.get("stale_reason"),
        "generation": {"status": generation.get("status")},
    }


@router.post("/projects/{project_id}/production/shots/{shot_id}/first-frame")
async def generate_first_frame(
    project_id: Annotated[int, Path(gt=0)],
    shot_id: str,
    body: FirstFrameGenerateRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    """生成鏡頭首幀：S1 generate → S2 set_first_frame 落庫（sha 變更重置核准並使影片任務過期）。"""
    from pathlib import Path as FsPath

    from app.printfilm_studio.canvas.service import save as save_canvas
    from app.printfilm_studio.production_pipeline import set_first_frame
    from app.printfilm_studio.project_paths import PROJECT_FILE_REQUIRED_MESSAGE, ProjectPathError, resolve_project_file
    from app.printfilm_studio.sharing import project_for
    from app.services.first_frame_generator import FirstFrameError

    ensure_enabled()
    project = await project_for(db, project_id, user)
    row = await db.scalar(
        select(PrintfilmStudioCanvasDocument).where(PrintfilmStudioCanvasDocument.project_id == project.id)
    )
    if row is None:
        raise HTTPException(404, {"code": "CANVAS_NOT_FOUND", "message": "project has no production canvas"})
    document, version = dict(row.document or {}), int(row.document_version)

    reference_paths: list[str] = []
    for url in body.reference_media_urls:
        try:
            reference_paths.append(str(resolve_project_file(project.id, url, is_url=True)))
        except ProjectPathError:
            raise HTTPException(
                422, {"code": "PATH_OUTSIDE_PROJECT", "message": PROJECT_FILE_REQUIRED_MESSAGE}
            ) from None

    from fastapi.concurrency import run_in_threadpool

    adapter = _new_first_frame_adapter()
    try:
        result = await run_in_threadpool(
            adapter.generate,
            project_id=project.id,
            shot_id=shot_id,
            prompt=body.prompt,
            reference_paths=reference_paths,
            aspect_ratio=body.aspect_ratio,
            seed=body.seed,
            client_request_id=body.client_request_id,
        )
    except FirstFrameError as exc:
        await db.rollback()
        raise HTTPException(exc.status, {"code": exc.code, "message": str(exc)}) from None

    png_path = FsPath(str(result["png_path"]))
    record = {
        "sha256": str(result["sha256"]),
        "media_url": "/static/" + png_path.resolve().relative_to(FsPath(storage.STATIC_ROOT).resolve()).as_posix(),
        "artifact_path": str(png_path),
        "width": int(result["width"]),
        "height": int(result["height"]),
        "generated_at": float(result["generated_at"]),
        "client_request_id": str(result["client_request_id"]),
        "generation": {"client_request_id": str(result["client_request_id"]), "status": "succeeded"},
        "stale": False,
        "stale_reason": "",
    }
    try:
        new_doc, ff = set_first_frame(document, project_id=project.id, shot_id=shot_id, first_frame=record)
    except ProductionPipelineError as exc:
        raise _first_frame_http(exc) from None
    await save_canvas(db, project, user, new_doc, version, trusted_first_frame_write=True)  # CAS 409/422 由 service 直出
    return {"shot_id": shot_id, "document_version": version + 1, "first_frame": _public_first_frame(ff)}


@router.post("/projects/{project_id}/production/first-frame/approve")
async def approve_first_frame_route(
    project_id: Annotated[int, Path(gt=0)],
    body: FirstFrameApproveRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    """核准／否決鏡頭首幀（冪等）：S2 approve_first_frame；expected sha 與現值不符→409。"""
    from app.printfilm_studio.canvas.service import save as save_canvas
    from app.printfilm_studio.production_pipeline import approve_first_frame
    from app.printfilm_studio.sharing import project_for

    decision = _FIRST_FRAME_DECISIONS.get(body.decision.strip().lower())
    if decision is None:
        raise HTTPException(
            422, {"code": "INVALID_FIRST_FRAME_DECISION", "message": "decision must be 'approve' or 'reject'"}
        )
    ensure_enabled()
    project = await project_for(db, project_id, user)
    row = await db.scalar(
        select(PrintfilmStudioCanvasDocument).where(PrintfilmStudioCanvasDocument.project_id == project.id)
    )
    if row is None:
        raise HTTPException(404, {"code": "CANVAS_NOT_FOUND", "message": "project has no production canvas"})
    document, version = dict(row.document or {}), int(row.document_version)
    try:
        new_doc, ff = approve_first_frame(
            document,
            project_id=project.id,
            shot_id=body.shot_id,
            decision=decision,
            expected_first_frame_sha256=body.expected_first_frame_sha256,
            approver=(user.email if getattr(user, "email", None) else f"user:{user.id}"),
        )
    except ProductionPipelineError as exc:
        raise _first_frame_http(exc) from None
    await save_canvas(db, project, user, new_doc, version, trusted_first_frame_write=True)
    return {
        "shot_id": body.shot_id,
        "decision": decision,
        "document_version": version + 1,
        "first_frame": _public_first_frame(ff),
    }


def _public_previs(previs: object) -> dict | None:
    """Previs 對外視圖：只含展示與派發綁定所需欄位（不含伺服器檔案路徑）。"""
    if not isinstance(previs, dict):
        return None
    keys = ("sha256", "artifact_url", "storyboard_revision", "asset_revisions", "stale", "stale_reason", "rendered_at", "size_bytes")
    return {k: previs.get(k) for k in keys}


def _public_video(video: object) -> dict | None:
    """成片對外視圖：去除伺服器本機路徑，保留播放網址、QC 與綁定資訊。"""
    if not isinstance(video, dict):
        return None
    return {k: v for k, v in video.items() if k != "media_path"}


def production_view(doc: dict, document_version: int) -> dict:
    """前端產線視圖（唯讀）：階段 1–3 的資產／分鏡／Previs 與階段 4 的影片任務，皆為後端持久化結果。"""
    prod = doc.get("production") or {}
    assets = {
        aid: {k: a.get(k) for k in ("asset_id", "kind", "name", "media_url", "revision", "status", "updated_at")}
        for aid, a in (prod.get("assets") or {}).items() if isinstance(a, dict)
    }
    beats = beat_table_view(prod)
    beat_ids = {b["beat_id"] for b in beats["beats"]} if beats["status"] == "ready" else set()
    shots = {}
    for sid, shot in (prod.get("shots") or {}).items():
        if not isinstance(shot, dict):
            continue
        shots[sid] = {
            **{k: shot.get(k) for k in ("shot_id", "order", "title", "prompt", "duration", "camera",
                                         "execution_mode", "target_duration_sec", "approval_status",
                                         "revision", "stale", "stale_reason", "asset_ids", "asset_revisions",
                                         "shot_size", "camera_angle", "camera_movement", "beat_id")},
            "six_section": six_section_view(shot),
            "dialogue": dialogue_view(shot),
            "reference_slots": slot_view(shot),
            "continuity": continuity_view(shot, prod.get("shots") or {}, sid),
            "traceable": shot_traceable(shot, beat_ids),
            "previs": _public_previs(shot.get("previs")),
            "first_frame": _public_first_frame(shot.get("first_frame")),
            "video_task": shot.get("video_task"),
            "video": _public_video(shot.get("video")),
        }
    return {
        "document_version": document_version,
        "status": resume_production(doc),
        "assets": assets,
        "shots": shots,
        "beats": beats,
    }


# ---------------------------------------------------------------------------
# K02-S3：劇本版本登錄／受影響標記／人工重綁（使用者範圍；沿用專案權限檢查與 document_version CAS）。
# 寫入走本檔直接 UPDATE（不經 PUT /canvas），因此不受 canvas.save() 的來源欄位保護影響——
# 這些路由是 scripts／storyboard_source／needs_update 唯一的合法寫入者（連同純函式）。
# ---------------------------------------------------------------------------
class RegisterScriptRequest(BaseModel):
    """登錄劇本版本；文件只存正規化 sha256（不存全文）。affected_shot_ids 由呼叫端指定（伺服端不自動比對劇本內容）。"""

    model_config = {"extra": "forbid"}

    script_id: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=200)
    text: str = Field(max_length=2_000_000)
    affected_shot_ids: list[str] = Field(default_factory=list, max_length=500)
    expected_document_version: int | None = Field(default=None, ge=1)


class RebindSourceRequest(BaseModel):
    """人工重綁分鏡來源：必須帶劇本現行 revision 與 sha（過期→409 STALE_STORYBOARD）。reapprove=True 才會把鏡頭設為 approved。"""

    model_config = {"extra": "forbid"}

    script_id: str = Field(min_length=1, max_length=64)
    expected_script_revision: int = Field(ge=1)
    expected_script_sha256: str = Field(min_length=64, max_length=64)
    reapprove: bool = False
    expected_document_version: int | None = Field(default=None, ge=1)


def _pipeline_http(exc: ProductionPipelineError) -> HTTPException:
    status = int((exc.details or {}).get("http_status", 422))
    return HTTPException(status, {"code": exc.code, "message": str(exc).split(": ", 1)[-1]})


def _version_conflict(version: int) -> HTTPException:
    return HTTPException(409, {"code": "CANVAS_VERSION_CONFLICT", "message": "canvas changed concurrently; retry",
                               "version": version})


async def _locked_canvas(db: AsyncSession, project_id: int, user: User, expected_version: int | None):
    from app.printfilm_studio.sharing import project_for

    ensure_enabled()
    project = await project_for(db, project_id, user)
    row = await db.scalar(
        select(PrintfilmStudioCanvasDocument)
        .where(PrintfilmStudioCanvasDocument.project_id == project.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise HTTPException(404, {"code": "CANVAS_NOT_FOUND", "message": "project has no production canvas"})
    version = int(row.document_version)
    if expected_version is not None and int(expected_version) != version:
        raise _version_conflict(version)
    return project, row, dict(row.document or {}), version


async def _cas_write(db: AsyncSession, row, user: User, new_doc: dict, version: int) -> int:
    saved = await db.scalar(
        update(PrintfilmStudioCanvasDocument)
        .where(PrintfilmStudioCanvasDocument.id == row.id, PrintfilmStudioCanvasDocument.document_version == version)
        .values(document=new_doc, document_version=version + 1, updated_by=user.id)
        .returning(PrintfilmStudioCanvasDocument.id)
        .execution_options(synchronize_session=False)
    )
    if saved is None:
        await db.rollback()
        raise _version_conflict(version)
    await db.commit()
    return version + 1


@router.post("/projects/{project_id}/production/scripts")
async def register_script_route(
    project_id: Annotated[int, Path(gt=0)],
    body: RegisterScriptRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    """登錄劇本修訂；若內容（正規化後）有變且指定了 affected_shot_ids，同一次寫入批次標記受影響鏡頭。

    - 文字不變（含僅換行差異）→ revision 不遞增、不標記（changed=false，不寫庫）。
    - 未核准受影響鏡頭 → stale＋needs_update；已核准 → 只標 needs_update，approval_status／previs／video／first_frame 不動。
    - features.story_source_tracking=false → 不寫入（enabled=false）。
    """
    try:
        body.text.encode("utf-8")
    except UnicodeEncodeError:
        raise HTTPException(422, {"code": "INVALID_SCRIPT_ENCODING", "message": "script text is not valid UTF-8"}) from None
    project, row, document, version = await _locked_canvas(db, project_id, user, body.expected_document_version)
    try:
        new_doc, info = register_script_revision(document, body.script_id, body.title, body.text, f"user:{user.id}")
        summary = None
        if info["enabled"] and info["changed"] and body.affected_shot_ids:
            new_doc, summary = apply_script_revision(new_doc, body.script_id, body.affected_shot_ids)
    except ProductionPipelineError as exc:
        await db.rollback()
        raise _pipeline_http(exc) from None
    new_version = version
    if info["enabled"] and info["changed"]:
        new_version = await _cas_write(db, row, user, new_doc, version)
    else:
        await db.rollback()  # 沒有寫入：釋放列鎖
    return {"script": info["script"], "enabled": info["enabled"], "changed": info["changed"],
            "previous_revision": info.get("previous_revision"), "summary": summary, "document_version": new_version}


@router.post("/projects/{project_id}/production/shots/{shot_id}/rebind-source")
async def rebind_shot_source_route(
    project_id: Annotated[int, Path(gt=0)],
    shot_id: str,
    body: RebindSourceRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    """人工重綁分鏡來源到劇本現行版本；成功清除 needs_update。reapprove=True 才改為 approved（與導演欄位 PATCH 同權限層級）。"""
    project, row, document, version = await _locked_canvas(db, project_id, user, body.expected_document_version)
    try:
        new_doc = rebind_shot_source(
            document, shot_id, body.script_id, body.expected_script_revision, body.expected_script_sha256,
            reapprove=body.reapprove,
        )
    except ProductionPipelineError as exc:
        await db.rollback()
        raise _pipeline_http(exc) from None
    if not tracking_enabled(document):  # 功能開關關閉：no-op，不寫庫
        await db.rollback()
        return {"shot_id": shot_id, "enabled": False, "storyboard_source": None, "document_version": version}
    new_version = await _cas_write(db, row, user, new_doc, version)
    shot = new_doc["production"]["shots"][shot_id]
    return {"shot_id": shot_id, "enabled": True, "storyboard_source": shot["storyboard_source"],
            "needs_update": shot["needs_update"], "approval_status": shot.get("approval_status"),
            "document_version": new_version}


# ── FP180-A7：一句構想 → 前製規劃（REST 兩階段：plan 預覽 / commit 寫入）─────────
class PreprodPlanRequest(BaseModel):
    model_config = {"extra": "forbid"}

    idea: str = Field(min_length=1, max_length=4000)
    format: str
    target_total_sec: int = Field(default=MIN_TOTAL_SEC, ge=MIN_TOTAL_SEC, le=MAX_TARGET)


class PreprodCommitRequest(BaseModel):
    model_config = {"extra": "forbid"}

    plan: dict
    episode_name: str = Field(default="第 1 集", max_length=128)


async def _load_owned_project(db: AsyncSession, project_id: int, user: User) -> DramaProject:
    """專案存在＋權限（owner 或有效 team member）；未經授權一律 403，不繞過既有授權檢查。"""
    from app.models_drama import DramaProject
    from app.models_teams import TeamMember

    project = await db.get(DramaProject, project_id)
    if project is None:
        raise HTTPException(404, {"code": "PROJECT_NOT_FOUND", "message": "專案不存在"})
    if project.user_id == user.id:
        return project
    if project.team_id is not None:
        member = await db.scalar(
            select(TeamMember).where(
                TeamMember.team_id == project.team_id,
                TeamMember.user_id == user.id,
                TeamMember.active.is_(True),
            )
        )
        if member is not None:
            return project
    raise HTTPException(403, {"code": "FORBIDDEN", "message": "無權存取此專案"})


async def _plan_with_default_llm(idea: str, fmt: str, target: int) -> dict:
    """預設走專案既有 LLM 設定（llm_client 依設定解析路由）；LLM 例外包成穩定碼且不洩漏內部。"""

    def _llm(payload: dict) -> dict:
        text = asyncio.run(
            llm_client.chat_completions(
                system="You are a film preproduction planner. Return ONLY the JSON plan object.",
                user=json.dumps(payload, ensure_ascii=False),
                response_format={"type": "json_object"},
                timeout=120.0,
            )
        )
        try:
            return json.loads(text)
        except Exception:
            raise IdeaToPreprodError("LLM_CALL_FAILED", "文字模型回傳非 JSON") from None

    try:
        return await asyncio.to_thread(
            plan_from_idea, idea=idea, format=fmt, target_total_sec=target, llm=_llm
        )
    except IdeaToPreprodError:
        raise
    except Exception:
        raise IdeaToPreprodError("LLM_CALL_FAILED", "文字模型呼叫或解析失敗") from None


@router.post("/projects/{project_id}/preprod/plan")
async def preprod_plan_preview_route(
    project_id: Annotated[int, Path(gt=0)],
    body: PreprodPlanRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    """階段一：只生成計畫（不寫庫）；ok/gap 由 plan_from_idea 決定，gap 含 gap_sec。"""
    await _load_owned_project(db, project_id, user)
    try:
        return await _plan_with_default_llm(body.idea, body.format, body.target_total_sec)
    except IdeaToPreprodError as exc:
        raise HTTPException(422, {"code": exc.code, "message": str(exc)}) from None


@router.post("/projects/{project_id}/preprod/plan/commit")
async def preprod_plan_commit_route(
    project_id: Annotated[int, Path(gt=0)],
    body: PreprodCommitRequest,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    """階段二：以 plan 寫入（前製規劃＋分鏡＋角色），冪等；IntegrityError 並發衝突→409＋rollback。"""
    project = await _load_owned_project(db, project_id, user)
    try:
        result = await write_plan_to_project_async(
            project, body.plan, session=db, episode_name=body.episode_name,
            source="rest:preprod_plan",
        )
    except IdeaToPreprodError as exc:
        await db.rollback()
        code = 409 if exc.code == "PREPROD_PLAN_ALREADY_EXISTS" else 422
        raise HTTPException(code, {"code": exc.code, "message": str(exc)}) from None
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            409, {"code": "PREPROD_CONFLICT", "message": "並發寫入衝突；請重新取得計畫後重試"}
        ) from None
    except Exception:
        await db.rollback()
        raise
    return {
        "status": "committed",
        "script_id": result["script"].id,
        "total_sec": result["total_sec"],
        "fragment_count": len(result["fragments"]),
        "asset_count": len(result["assets"]),
    }
