"""Canvas persistence and access checks."""

from __future__ import annotations

from copy import deepcopy

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import User
from app.models_drama import DramaAsset, DramaProject
from app.models_printfilm_studio import PrintfilmStudioCanvasDocument
from app.printfilm_studio.sharing import require_canvas_access
from .codec import decode_canvas_document


# G3：首幀欄位只允許經 pipeline 純函式（set/approve/reject/mark_stale）修改，
# 通用整份寫入（PUT /canvas、reset、repair、agent/MCP port）不得刪除、新增或竄改。
_FIRST_FRAME_PROTECTED_KEYS = ("first_frame", "require_first_frame")


def protect_first_frame_fields(stored: object, incoming: dict) -> dict:
    """回傳 incoming 的副本：對「伺服端已存在」的 production.shots.<id>，
    first_frame / require_first_frame 一律以伺服端現存值為準（客戶端送來的值被忽略）。

    - 客戶端刪除欄位 → 還原；改 sha256/approval_state/approved_sha256/generation → 還原；
    - 客戶端為伺服端沒有 first_frame 的鏡頭憑空新增 → 移除（伺服端無則客戶端不得造）；
    - 伺服端無任何受保護欄位的舊文件 → 原樣通過（行為不變）；
    - 客戶端整個移除某鏡頭/production 屬鏡頭刪除，不在此保護範圍（沿用既有行為）。
    """
    stored_shots = ((stored or {}).get("production") or {}).get("shots") if isinstance(stored, dict) else None
    stored_shots = stored_shots if isinstance(stored_shots, dict) else {}
    production = incoming.get("production") if isinstance(incoming, dict) else None
    incoming_shots = production.get("shots") if isinstance(production, dict) else None
    if not isinstance(incoming_shots, dict):
        return incoming
    out = deepcopy(incoming)
    for sid, shot in out["production"]["shots"].items():
        if not isinstance(shot, dict):
            continue
        old = stored_shots.get(sid)
        old = old if isinstance(old, dict) else {}
        for key in _FIRST_FRAME_PROTECTED_KEYS:
            if key in old:
                shot[key] = deepcopy(old[key])
            else:
                shot.pop(key, None)
    return out


# K02：劇本→分鏡來源追蹤欄位同樣只允許經專屬路由／純函式（register/apply/rebind）修改。
_STORY_SHOT_KEYS = ("storyboard_source", "needs_update")
_STORY_FLAG = "story_source_tracking"


def protect_story_source_fields(stored: object, incoming: dict) -> dict:
    """回傳 incoming 的副本：``production.scripts``、各鏡頭 ``storyboard_source``／``needs_update``，
    以及功能開關 ``features.story_source_tracking``（文件頂層與 production 內），一律以伺服端現存值為準。

    - 伺服端有 → 還原（客戶端刪除或改值皆無效）；伺服端沒有 → 客戶端憑空新增者移除；
    - 只處理客戶端仍送來的 ``production``／鏡頭；整個移除 production 或鏡頭屬刪除，沿用既有行為（與 first_frame 保護相同）；
    - 伺服端沒有任何這些欄位的舊文件 → 原樣通過。
    """
    production = incoming.get("production") if isinstance(incoming, dict) else None
    if not isinstance(production, dict):
        return incoming
    stored = stored if isinstance(stored, dict) else {}
    stored_prod = stored.get("production") if isinstance(stored.get("production"), dict) else {}
    out = deepcopy(incoming)
    prod = out["production"]
    if "scripts" in stored_prod:
        prod["scripts"] = deepcopy(stored_prod["scripts"])
    else:
        prod.pop("scripts", None)

    def _flag(container_out: object, container_old: object) -> None:
        if not isinstance(container_out, dict):
            return
        old_features = container_old.get("features") if isinstance(container_old, dict) else None
        old_has = isinstance(old_features, dict) and _STORY_FLAG in old_features
        features = container_out.get("features")
        if old_has:
            if not isinstance(features, dict):
                features = {}
                container_out["features"] = features
            features[_STORY_FLAG] = deepcopy(old_features[_STORY_FLAG])
        elif isinstance(features, dict):
            features.pop(_STORY_FLAG, None)
            if not features:
                container_out.pop("features", None)

    _flag(out, stored)
    _flag(prod, stored_prod)

    stored_shots = stored_prod.get("shots") if isinstance(stored_prod.get("shots"), dict) else {}
    shots = prod.get("shots")
    if isinstance(shots, dict):
        for sid, shot in shots.items():
            if not isinstance(shot, dict):
                continue
            old = stored_shots.get(sid)
            old = old if isinstance(old, dict) else {}
            for key in _STORY_SHOT_KEYS:
                if key in old:
                    shot[key] = deepcopy(old[key])
                else:
                    shot.pop(key, None)
    return out


async def get_project(db: AsyncSession, project_id: int, user: User) -> DramaProject:
    project = await db.get(DramaProject, project_id, populate_existing=True)
    if not project:
        raise HTTPException(status_code=404, detail="漫剧项目不存在")
    await require_canvas_access(db, project, user.id)
    return project


async def get_or_create(db: AsyncSession, project: DramaProject, user: User) -> PrintfilmStudioCanvasDocument:
    row = await db.scalar(select(PrintfilmStudioCanvasDocument).where(PrintfilmStudioCanvasDocument.project_id == project.id))
    if row:
        return row
    row = PrintfilmStudioCanvasDocument(project_id=project.id, team_id=project.team_id, document=decode_canvas_document({}), document_version=1, created_by=user.id, updated_by=user.id)
    try:
        async with db.begin_nested():
            db.add(row)
            await db.flush()
    except IntegrityError:
        # Another reader may initialize the same project's unique document first.
        row = await db.scalar(select(PrintfilmStudioCanvasDocument).where(PrintfilmStudioCanvasDocument.project_id == project.id))
        if row is None:
            raise
    return row


async def save(db: AsyncSession, project: DramaProject, user: User, document: dict, expected_version: int,
               *, trusted_first_frame_write: bool = False) -> PrintfilmStudioCanvasDocument:
    """trusted_first_frame_write 僅供 pipeline 純函式產出的文件使用（預設 False＝首幀與 K02 劇本來源欄位皆受保護）。"""
    from app.printfilm_studio.sharing import project_for
    await project_for(db, project.id, user, lock=True)
    # 项目成员权限与文档版本分别防止越权和并发覆盖。
    try:
        normalized = decode_canvas_document(document)
    except (ValueError, TypeError, OverflowError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    asset_ids = set()
    for node in normalized['nodes']:
        asset_id = node['data'].get('assetId')
        if asset_id is None:
            continue
        if isinstance(asset_id, bool) or not isinstance(asset_id, int) or asset_id <= 0:
            raise HTTPException(status_code=422, detail='节点资产 ID 无效')
        asset_ids.add(asset_id)
    if asset_ids:
        allowed = set((await db.scalars(select(DramaAsset.id).where(DramaAsset.project_id == project.id, DramaAsset.id.in_(asset_ids)))).all())
        if asset_ids != allowed:
            raise HTTPException(status_code=422, detail='节点引用了当前项目以外或不存在的资产')
    row = await get_or_create(db, project, user)
    if not trusted_first_frame_write:
        # 基準取自同一列；下方 CAS 保證 expected_version 仍是該基準版本，否則 409。
        normalized = protect_first_frame_fields(row.document, normalized)
        normalized = protect_story_source_fields(row.document, normalized)
    # Compare and increment inside the same SQL statement; an ORM check followed
    # by a normal UPDATE permits concurrent clients to overwrite each other.
    saved_id = await db.scalar(update(PrintfilmStudioCanvasDocument).where(
        PrintfilmStudioCanvasDocument.id == row.id,
        PrintfilmStudioCanvasDocument.document_version == expected_version,
    ).values(document=normalized, document_version=expected_version + 1, updated_by=user.id).returning(PrintfilmStudioCanvasDocument.id).execution_options(synchronize_session=False))
    if saved_id is None:
        await db.refresh(row)
        raise HTTPException(status_code=409, detail={"message": "画布版本已变化，请刷新后重试", "version": row.document_version})
    await db.commit()
    await db.refresh(row)
    return row


async def list_assets(db: AsyncSession, project: DramaProject) -> list[DramaAsset]:
    return list((await db.scalars(select(DramaAsset).where(DramaAsset.project_id == project.id).order_by(DramaAsset.updated_at.desc(), DramaAsset.id.desc()))).all())
