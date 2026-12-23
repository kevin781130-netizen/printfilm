"""FP180-S1 核准往返 API。

端點只限專案擁有者本人（get_current_user 登入 session）；沒有任何 Bot 自動核准路徑。
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Path
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.deps import get_current_user
from app.models import User
from app.models_approval import ApprovalRecord
from app.services.drama import approval_service as svc

router = APIRouter()


class ApprovalRequestBody(BaseModel):
    artifact_kind: str = Field(min_length=1, max_length=32)
    artifact_id: str = Field(min_length=1, max_length=128)
    version: int = Field(ge=1)


class ApproveBody(BaseModel):
    current_version: int = Field(ge=1)


def _out(record: ApprovalRecord) -> dict:
    return {
        "id": record.id,
        "project_id": record.project_id,
        "artifact_kind": record.artifact_kind,
        "artifact_id": record.artifact_id,
        "version": record.version,
        "status": record.status,
        "requested_by": record.requested_by,
        "decided_by": record.decided_by,
        "created_at": record.created_at.isoformat() if record.created_at else None,
        "decided_at": record.decided_at.isoformat() if record.decided_at else None,
    }


@router.post("/projects/{project_id}/approvals")
async def request_approval(
    project_id: Annotated[int, Path(gt=0)],
    body: ApprovalRequestBody,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    record = await svc.request_approval(
        db,
        project_id=project_id,
        artifact_kind=body.artifact_kind,
        artifact_id=body.artifact_id,
        version=body.version,
        user=user,
    )
    return _out(record)


@router.get("/projects/{project_id}/approvals")
async def list_approvals(
    project_id: Annotated[int, Path(gt=0)],
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    records = await svc.list_approvals(db, project_id=project_id, user=user)
    return {"items": [_out(r) for r in records]}


@router.get("/projects/{project_id}/approvals/{record_id}")
async def get_approval(
    project_id: Annotated[int, Path(gt=0)],
    record_id: str,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    record = await svc.get_approval(db, project_id=project_id, record_id=record_id, user=user)
    return _out(record)


@router.post("/projects/{project_id}/approvals/{record_id}/approve")
async def approve(
    project_id: Annotated[int, Path(gt=0)],
    record_id: str,
    body: ApproveBody,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    record = await svc.approve(
        db,
        project_id=project_id,
        record_id=record_id,
        current_version=body.current_version,
        user=user,
    )
    return _out(record)


@router.post("/projects/{project_id}/approvals/{record_id}/reject")
async def reject(
    project_id: Annotated[int, Path(gt=0)],
    record_id: str,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    record = await svc.reject(db, project_id=project_id, record_id=record_id, user=user)
    return _out(record)


@router.post("/projects/{project_id}/approvals/{record_id}/withdraw")
async def withdraw(
    project_id: Annotated[int, Path(gt=0)],
    record_id: str,
    db: AsyncSession = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    record = await svc.withdraw(db, project_id=project_id, record_id=record_id, user=user)
    return _out(record)
