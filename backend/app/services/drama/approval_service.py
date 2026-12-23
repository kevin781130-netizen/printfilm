"""FP180-S1 核准往返 service。

規則（不可繞過）：
- 所有操作只限專案擁有者本人（user.id == project.user_id）；無 Bot 自動核准路徑，
  核准／拒絕／撤回一律由擁有者以登入 session 明示呼叫並記錄 decided_by。
- 同版重送只建一次：(project, artifact, version) 唯一鍵，命中既有紀錄直接回傳。
- 僅 pending 可核准／拒絕；已撤回、已拒絕、已核准的紀錄不可再核准。
- 核准時 current_version 必須等於紀錄版本（已改稿即拒），且不得有較新版本的
  已核准紀錄（舊版核准不可續跑）。
- 派單守衛 is_dispatchable：只有該版本紀錄狀態為 approved 才可派單。
"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import User
from app.models_approval import (
    STATUS_APPROVED,
    STATUS_PENDING,
    STATUS_REJECTED,
    STATUS_WITHDRAWN,
    ApprovalRecord,
)
from app.models_drama import DramaProject


async def require_project_owner(db: AsyncSession, project_id: int, user: User) -> DramaProject:
    project = await db.get(DramaProject, project_id)
    if not project:
        raise HTTPException(404, {"code": "PROJECT_NOT_FOUND", "message": "project not found"})
    if project.user_id != user.id:
        raise HTTPException(403, {"code": "NOT_PROJECT_OWNER", "message": "only the project owner may act"})
    return project


def _get_record_or_404(records: list[ApprovalRecord], record_id: str) -> ApprovalRecord:
    for record in records:
        if record.id == record_id:
            return record
    raise HTTPException(404, {"code": "APPROVAL_NOT_FOUND", "message": "approval record not found"})


async def _records_for_project(db: AsyncSession, project_id: int) -> list[ApprovalRecord]:
    return list(
        (await db.scalars(
            select(ApprovalRecord).where(ApprovalRecord.project_id == project_id)
        )).all()
    )


async def _load_scoped_record(db: AsyncSession, project_id: int, record_id: str) -> ApprovalRecord:
    """只在本專案範圍內找紀錄；異專案的紀錄對呼叫者不可見（404）。"""
    records = await _records_for_project(db, project_id)
    return _get_record_or_404(records, record_id)


async def request_approval(
    db: AsyncSession,
    *,
    project_id: int,
    artifact_kind: str,
    artifact_id: str,
    version: int,
    user: User,
) -> ApprovalRecord:
    await require_project_owner(db, project_id, user)
    existing = await db.scalar(
        select(ApprovalRecord).where(
            ApprovalRecord.project_id == project_id,
            ApprovalRecord.artifact_kind == artifact_kind,
            ApprovalRecord.artifact_id == artifact_id,
            ApprovalRecord.version == version,
        )
    )
    if existing is not None:
        return existing
    record = ApprovalRecord(
        project_id=project_id,
        artifact_kind=artifact_kind,
        artifact_id=artifact_id,
        version=version,
        status=STATUS_PENDING,
        requested_by=user.id,
    )
    db.add(record)
    await db.commit()
    await db.refresh(record)
    return record


async def approve(
    db: AsyncSession,
    *,
    project_id: int,
    record_id: str,
    current_version: int,
    user: User,
) -> ApprovalRecord:
    await require_project_owner(db, project_id, user)
    record = await _load_scoped_record(db, project_id, record_id)
    if record.status != STATUS_PENDING:
        raise HTTPException(
            409,
            {"code": "APPROVAL_NOT_PENDING", "message": f"approval is {record.status}, not pending"},
        )
    if current_version != record.version:
        raise HTTPException(
            409,
            {"code": "ARTIFACT_CHANGED", "message": "artifact changed since approval was requested"},
        )
    newer_approved = await db.scalar(
        select(ApprovalRecord).where(
            ApprovalRecord.project_id == project_id,
            ApprovalRecord.artifact_kind == record.artifact_kind,
            ApprovalRecord.artifact_id == record.artifact_id,
            ApprovalRecord.version > record.version,
            ApprovalRecord.status == STATUS_APPROVED,
        ).limit(1)
    )
    if newer_approved is not None:
        raise HTTPException(
            409,
            {"code": "STALE_VERSION", "message": "a newer version is already approved"},
        )
    record.status = STATUS_APPROVED
    record.decided_by = user.id
    record.decided_at = datetime.now(UTC)
    await db.commit()
    await db.refresh(record)
    return record


async def reject(
    db: AsyncSession,
    *,
    project_id: int,
    record_id: str,
    user: User,
) -> ApprovalRecord:
    await require_project_owner(db, project_id, user)
    record = await _load_scoped_record(db, project_id, record_id)
    if record.status != STATUS_PENDING:
        raise HTTPException(
            409,
            {"code": "APPROVAL_NOT_PENDING", "message": f"approval is {record.status}, not pending"},
        )
    record.status = STATUS_REJECTED
    record.decided_by = user.id
    record.decided_at = datetime.now(UTC)
    await db.commit()
    await db.refresh(record)
    return record


async def withdraw(
    db: AsyncSession,
    *,
    project_id: int,
    record_id: str,
    user: User,
) -> ApprovalRecord:
    await require_project_owner(db, project_id, user)
    record = await _load_scoped_record(db, project_id, record_id)
    if record.status not in (STATUS_PENDING, STATUS_APPROVED):
        raise HTTPException(
            409,
            {"code": "APPROVAL_NOT_WITHDRAWABLE", "message": f"approval is {record.status}"},
        )
    record.status = STATUS_WITHDRAWN
    record.decided_by = user.id
    record.decided_at = datetime.now(UTC)
    await db.commit()
    await db.refresh(record)
    return record


async def get_approval(
    db: AsyncSession,
    *,
    project_id: int,
    record_id: str,
    user: User,
) -> ApprovalRecord:
    await require_project_owner(db, project_id, user)
    return await _load_scoped_record(db, project_id, record_id)


async def list_approvals(
    db: AsyncSession,
    *,
    project_id: int,
    user: User,
) -> list[ApprovalRecord]:
    await require_project_owner(db, project_id, user)
    return await _records_for_project(db, project_id)


async def is_dispatchable(
    db: AsyncSession,
    *,
    project_id: int,
    artifact_kind: str,
    artifact_id: str,
    version: int,
) -> bool:
    """派單守衛：只有該版本紀錄狀態為 approved 才可派單（舊版核准不可續跑）。"""
    record = await db.scalar(
        select(ApprovalRecord).where(
            ApprovalRecord.project_id == project_id,
            ApprovalRecord.artifact_kind == artifact_kind,
            ApprovalRecord.artifact_id == artifact_id,
            ApprovalRecord.version == version,
            ApprovalRecord.status == STATUS_APPROVED,
        )
    )
    return record is not None
