"""FP180-S1 核准往返 service。

規則：
- 所有操作只限專案擁有者本人（user.id == project.user_id）。
- 同版重送只建一次：(project, artifact, version) 唯一鍵，命中既有紀錄直接回傳
  （含 withdrawn：同版撤回後重送回傳原 withdrawn 紀錄，不建立新 pending，
  須提高 version 重新送審）。
- 僅 pending 可核准／拒絕；pending 或 approved 可撤回；已撤回、已拒絕、已核准
  的紀錄不可再核准。狀態轉移一律以條件式 UPDATE 執行，並發時輸家得 409。
- 核准時 current_version 必須等於紀錄版本（已改稿即拒），且不得有較新版本的
  已核准紀錄（舊版核准不可續跑）；申請舊版時若已有較新版本核准亦直接拒絕。
  此守衛只保證「舊版不得晚於新版核准」，不保證「同一 artifact 至多一個
  approved」：先核准舊版再核准新版時兩者仍可同時 approved（is_dispatchable
  須由呼叫端傳真實當前版本）。PostgreSQL 並發下的跨列原子性未驗證
  （PG NOT VERIFIED），本守衛僅以 SQLite 驗證。
- 派單守衛 is_dispatchable：只有該版本紀錄狀態為 approved 才可派單。

人類來源閘門（FIX1，對應 REQA-B B1）：
- approve 要求呼叫端明確傳 human_origin=True，預設 False 時拒絕，進程內
  其他程式碼無法無意間核准。路由層以「請求帶瀏覽器 Origin/Referer」判定
  human_origin；solo mode（FILMPRINT_LOCAL_SOLO_MODE=1）下，核准類寫入
  端點另有瀏覽器來源閘門（見 approval_routes），非瀏覽器來源一律 403。
- 誠實聲明：這不是密碼學保證——同機同帳號的程式仍可偽造 Origin 標頭，
  這些閘門只是降低誤用的防線；真正保險是團隊規則「Bot 不得呼叫核准端點」。
  因此不宣稱「無 Bot 自動核准路徑」：solo mode 下任何本機程式都可能繞過
  標頭檢查，權限邊界取決於團隊紀律與端點部署。

版本來源限制（FIX1）：
- version 由呼叫端自報，本倉庫尚無 artifact 權威版本登錄表（TODO：待
  S3/S5 提供後補伺服器端存在性／最新版驗證）。伺服器端目前只用核准歷史
  做 stale 守衛（見上），不能證明 artifact 真實存在或版本最新。
"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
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


def _no_newer_version_approved(record: ApprovalRecord):
    """條件式：同一 project/artifact 下不存在版本 > record.version 且已核准的紀錄。

    只套用於進入 approved 的轉移（approve）：舊版不得晚於新版核准。
    不擋「先核准舊版、後核准新版」——故不宣稱同一 artifact 至多一個 approved；
    PostgreSQL 並發原子性未驗證（PG NOT VERIFIED）。
    """
    return (
        select(1)
        .where(
            ApprovalRecord.project_id == record.project_id,
            ApprovalRecord.artifact_kind == record.artifact_kind,
            ApprovalRecord.artifact_id == record.artifact_id,
            ApprovalRecord.version > record.version,
            ApprovalRecord.status == STATUS_APPROVED,
        )
        .exists()
    )


async def _transition(
    db: AsyncSession,
    *,
    record: ApprovalRecord,
    allowed_statuses: tuple[str, ...],
    new_status: str,
    user: User,
    approval_channel: str,
    actor_source: str,
) -> ApprovalRecord:
    """條件式 UPDATE：僅當紀錄仍處於 allowed_statuses 才轉移。

    並發時若狀態已被他人改走，rowcount 為 0 → rollback 並回 409，
    不以讀後寫的舊值覆蓋。較新版本已核准的條件（stale 守衛）只套用於
    進入 approved 的轉移；reject／withdraw 不受新版核准影響。
    """
    conditions = [
        ApprovalRecord.id == record.id,
        ApprovalRecord.status.in_(allowed_statuses),
    ]
    if new_status == STATUS_APPROVED:
        conditions.append(~_no_newer_version_approved(record))
    result = await db.execute(
        update(ApprovalRecord)
        .where(*conditions)
        .values(
            status=new_status,
            decided_by=user.id,
            decided_at=datetime.now(UTC),
            approval_channel=approval_channel,
            actor_source=actor_source,
        )
    )
    if result.rowcount != 1:
        # rollback 前先保存 record.id：rollback 會 expire 原物件，
        # 之後取 record.id 會因 MissingGreenlet 而 500。
        rid = record.id
        await db.rollback()
        fresh = await db.get(ApprovalRecord, rid)
        current = "missing"
        if fresh is not None:
            # rollback 可能把已載入物件 expire，重新載入當前狀態。
            await db.refresh(fresh)
            current = fresh.status
        # 狀態仍在允許集合內而 rowcount 為 0：只能是進入 approved 時被
        # 較新版本已核准的 stale 守衛擋下，與狀態不符分開報。
        if current in allowed_statuses and new_status == STATUS_APPROVED:
            raise HTTPException(
                409,
                {"code": "STALE_VERSION", "message": "a newer version is already approved"},
            )
        code = "APPROVAL_NOT_PENDING" if allowed_statuses == (STATUS_PENDING,) else "APPROVAL_NOT_WITHDRAWABLE"
        raise HTTPException(
            409,
            {"code": code, "message": f"approval is {current}, transition rejected"},
        )
    await db.commit()
    return await db.get(ApprovalRecord, record.id)


async def request_approval(
    db: AsyncSession,
    *,
    project_id: int,
    artifact_kind: str,
    artifact_id: str,
    version: int,
    user: User,
    approval_channel: str = "api",
    actor_source: str = "none",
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
    # 伺服器端 stale 守衛：已有較新版本核准時，舊版申請直接拒絕（不建立紀錄）。
    newer_approved = await db.scalar(
        select(ApprovalRecord).where(
            ApprovalRecord.project_id == project_id,
            ApprovalRecord.artifact_kind == artifact_kind,
            ApprovalRecord.artifact_id == artifact_id,
            ApprovalRecord.version > version,
            ApprovalRecord.status == STATUS_APPROVED,
        ).limit(1)
    )
    if newer_approved is not None:
        raise HTTPException(
            409,
            {"code": "STALE_VERSION", "message": "a newer version is already approved"},
        )
    record = ApprovalRecord(
        project_id=project_id,
        artifact_kind=artifact_kind,
        artifact_id=artifact_id,
        version=version,
        status=STATUS_PENDING,
        requested_by=user.id,
        approval_channel=approval_channel,
        actor_source=actor_source,
    )
    db.add(record)
    try:
        await db.commit()
    except IntegrityError:
        # 並發搶先：檢查後、插入前已有他人建立同一唯一鍵 → rollback 後回既有紀錄。
        await db.rollback()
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
        raise
    await db.refresh(record)
    return record


async def approve(
    db: AsyncSession,
    *,
    project_id: int,
    record_id: str,
    current_version: int,
    user: User,
    human_origin: bool = False,
    approval_channel: str = "api",
    actor_source: str = "none",
) -> ApprovalRecord:
    if not human_origin:
        raise HTTPException(
            403,
            {
                "code": "HUMAN_ORIGIN_REQUIRED",
                "message": "approval requires a declared human origin; "
                "in-process callers must not approve on the user's behalf",
            },
        )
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
    return await _transition(
        db,
        record=record,
        allowed_statuses=(STATUS_PENDING,),
        new_status=STATUS_APPROVED,
        user=user,
        approval_channel=approval_channel,
        actor_source=actor_source,
    )


async def reject(
    db: AsyncSession,
    *,
    project_id: int,
    record_id: str,
    user: User,
    approval_channel: str = "api",
    actor_source: str = "none",
) -> ApprovalRecord:
    await require_project_owner(db, project_id, user)
    record = await _load_scoped_record(db, project_id, record_id)
    if record.status != STATUS_PENDING:
        raise HTTPException(
            409,
            {"code": "APPROVAL_NOT_PENDING", "message": f"approval is {record.status}, not pending"},
        )
    return await _transition(
        db,
        record=record,
        allowed_statuses=(STATUS_PENDING,),
        new_status=STATUS_REJECTED,
        user=user,
        approval_channel=approval_channel,
        actor_source=actor_source,
    )


async def withdraw(
    db: AsyncSession,
    *,
    project_id: int,
    record_id: str,
    user: User,
    approval_channel: str = "api",
    actor_source: str = "none",
) -> ApprovalRecord:
    await require_project_owner(db, project_id, user)
    record = await _load_scoped_record(db, project_id, record_id)
    if record.status not in (STATUS_PENDING, STATUS_APPROVED):
        raise HTTPException(
            409,
            {"code": "APPROVAL_NOT_WITHDRAWABLE", "message": f"approval is {record.status}"},
        )
    return await _transition(
        db,
        record=record,
        allowed_statuses=(STATUS_PENDING, STATUS_APPROVED),
        new_status=STATUS_WITHDRAWN,
        user=user,
        approval_channel=approval_channel,
        actor_source=actor_source,
    )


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
    """派單守衛：只有該版本紀錄狀態為 approved 才可派單（舊版核准不可續跑）。

    S3/S5 契約：呼叫端必須傳入真實當前版本；撤回不會取消已派出的工作，
    派單後若被撤回，呼叫端須自行處理。
    """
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
