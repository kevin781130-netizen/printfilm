"""管理端：ComfyUI Workflow 匯入、審核、版本與啟用（沿用 Workflow Registry）。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.deps import get_current_admin
from app.models import User
from app.models_engines import ComfyWorkflowTemplateRow
from app.services.comfyui import workflow_store as store
from app.services.comfyui.trust import trusted_custom_nodes
from app.services.comfyui.workflow_registry import get_workflow_registry

router = APIRouter(prefix="/workflows", tags=["admin-workflows"])


class ImportBody(BaseModel):
    """匯入 Workflow：prompt 是 ComfyUI API Prompt（UI JSON 由管理端以 Neko 編譯後送來）；mapping 是管理員確認的錨點對應。"""

    model_config = ConfigDict(extra="forbid")
    workflow_id: str = Field(max_length=64, description="小寫英數與 . _ -")
    name: str = Field(default="", max_length=120)
    version: str | None = Field(default=None, max_length=16, description="省略時自動遞增；不可覆寫既有版本")
    import_format: str = Field(default="api", pattern="^(api|litegraph)$")
    prompt: dict[str, Any]
    mapping: dict[str, Any]


class ReviewBody(BaseModel):
    note: str = Field(default="", max_length=500)
    enable: bool = True


def _raise(exc: store.WorkflowStoreError) -> None:
    raise HTTPException(status_code=exc.status_code, detail={"code": exc.code, "message": str(exc), "problems": exc.detail}) from exc


async def _live_object_info() -> tuple[dict[str, Any] | None, str | None]:
    """目前 comfyui 渠道（localai-image 優先）的 /object_info 與 Runtime 版本；離線回傳 (None, None)。"""
    from app.services.comfyui.client import ComfyUIClient
    from app.services.comfyui.model_evidence import runtime_identity
    from app.services.comfyui.provider import cached_object_info
    from app.services.model_settings import get_routing_snapshot

    try:
        channels = [c for c in get_routing_snapshot().channels if c.protocol == "comfyui" and c.enabled]
    except Exception:  # noqa: BLE001
        return None, None
    for channel in sorted(channels, key=lambda c: c.id != "localai-image"):
        client = ComfyUIClient(channel.base_url)
        try:
            return await cached_object_info(client, refresh=True), await runtime_identity(client)
        except Exception:  # noqa: BLE001
            continue
    return None, None


@router.get("", summary="Workflow 清單", description="管理員匯入的版本（伺服器端分頁，含停用與待審核，不含 API Prompt）；內建 Template 另列於 builtin。")
async def list_workflows(page: int = Query(1, ge=1), page_size: int = Query(10, ge=1, le=100), status: str | None = Query(None, pattern="^(PENDING_REVIEW|APPROVED|REJECTED)$"),
                         _admin: User = Depends(get_current_admin), db: AsyncSession = Depends(get_db)) -> dict:
    query = select(ComfyWorkflowTemplateRow)
    count = select(func.count()).select_from(ComfyWorkflowTemplateRow)
    if status:
        query, count = query.where(ComfyWorkflowTemplateRow.status == status), count.where(ComfyWorkflowTemplateRow.status == status)
    total = (await db.execute(count)).scalar_one()
    rows = (await db.execute(query.order_by(ComfyWorkflowTemplateRow.workflow_id, ComfyWorkflowTemplateRow.id.desc())
                             .offset((page - 1) * page_size).limit(page_size))).scalars().all()
    builtin = [{**t.public(), "status": "BUILTIN", "enabled": True, "import_format": "api"} for t in get_workflow_registry().templates()
               if t.status == "BUILTIN"]
    return {"builtin": builtin, "imported": [store.row_summary(r) for r in rows], "meta": {"page": page, "page_size": page_size, "total": total},
            "trusted_custom_nodes": sorted(trusted_custom_nodes())}


@router.get("/object-info", summary="目前 ComfyUI 的節點清單", description="供管理端在瀏覽器內編譯與驗證 UI Workflow；Runtime 離線時 online=false。")
async def object_info(_admin: User = Depends(get_current_admin)) -> dict:
    info, runtime = await _live_object_info()
    return {"online": info is not None, "runtime": runtime, "node_count": len(info or {}), "object_info": info or {},
            "trusted_custom_nodes": sorted(trusted_custom_nodes())}


@router.get("/{workflow_id}/{version}", summary="Workflow 版本詳情（含 API Prompt，供審核）")
async def workflow_detail(workflow_id: str, version: str, _admin: User = Depends(get_current_admin), db: AsyncSession = Depends(get_db)) -> dict:
    row = (await db.execute(select(ComfyWorkflowTemplateRow).where(ComfyWorkflowTemplateRow.workflow_id == workflow_id,
                                                                    ComfyWorkflowTemplateRow.version == version))).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail={"code": "WORKFLOW_NOT_FOUND", "message": "找不到此 Workflow 版本"})
    return store.row_summary(row, with_prompt=True)


@router.post("/import", summary="匯入 Workflow（待審核）", description="驗證結構、錨點、依賴與節點信任後保存為待審核版本；不會自動啟用。")
async def import_workflow(body: ImportBody, admin: User = Depends(get_current_admin), db: AsyncSession = Depends(get_db)) -> dict:
    info, _runtime = await _live_object_info()
    try:
        row = await store.import_template(db, body.model_dump(), info, actor_id=admin.id)
    except store.WorkflowStoreError as exc:
        _raise(exc)
    await db.commit()
    return store.row_summary(row)


@router.post("/{workflow_id}/{version}/approve", summary="核准 Workflow（需 Runtime 在線的即時檢查）")
async def approve_workflow(workflow_id: str, version: str, body: ReviewBody, admin: User = Depends(get_current_admin),
                           db: AsyncSession = Depends(get_db)) -> dict:
    info, _runtime = await _live_object_info()
    try:
        row = await store.approve(db, workflow_id, version, info, actor_id=admin.id, note=body.note, enable=body.enable)
    except store.WorkflowStoreError as exc:
        _raise(exc)
    await db.commit()
    return store.row_summary(row)


@router.post("/{workflow_id}/{version}/reject", summary="拒絕 Workflow")
async def reject_workflow(workflow_id: str, version: str, body: ReviewBody, admin: User = Depends(get_current_admin),
                          db: AsyncSession = Depends(get_db)) -> dict:
    try:
        row = await store.reject(db, workflow_id, version, actor_id=admin.id, note=body.note)
    except store.WorkflowStoreError as exc:
        _raise(exc)
    await db.commit()
    return store.row_summary(row)


@router.post("/{workflow_id}/{version}/enable", summary="啟用已核准的版本")
async def enable_workflow(workflow_id: str, version: str, _admin: User = Depends(get_current_admin), db: AsyncSession = Depends(get_db)) -> dict:
    try:
        row = await store.set_enabled(db, workflow_id, version, True)
    except store.WorkflowStoreError as exc:
        _raise(exc)
    await db.commit()
    return store.row_summary(row)


@router.post("/{workflow_id}/{version}/disable", summary="停用版本（已鎖定此版本的任務仍可重試）")
async def disable_workflow(workflow_id: str, version: str, _admin: User = Depends(get_current_admin), db: AsyncSession = Depends(get_db)) -> dict:
    try:
        row = await store.set_enabled(db, workflow_id, version, False)
    except store.WorkflowStoreError as exc:
        _raise(exc)
    await db.commit()
    return store.row_summary(row)
