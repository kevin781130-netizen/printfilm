"""FP180-S1 核准往返持久化模型。

核准紀錄以 (project_id, artifact_kind, artifact_id, version) 為唯一鍵：
同版重送只建一次（冪等），版本綁定確保舊版核准不可續跑。
狀態：pending → approved / rejected / withdrawn；withdrawn 可由 pending 或 approved 轉入。

語意（FIX1 文件化）：
- 同版撤回後重送：唯一鍵命中既有 withdrawn 紀錄並直接回傳，**不會**建立新的
  pending 紀錄；要重新送審必須提高 version（改稿後的新版本）。前端若顯示
  「已送出」須以 status 區分 withdrawn。
- version 由呼叫端自報：本倉庫尚無 artifact 的權威版本來源（DramaProject 等
  模型無 version 欄位），伺服器無法驗證 artifact 是否存在或是否為最新版
  （TODO：待 S3/S5 提供 artifact 登錄表後補伺服器端存在性／最新版驗證）。
  目前伺服器端只做核准歷史守衛：已核准較新版本時，舊版申請與核准一律拒絕。
- is_dispatchable 的 S3/S5 契約：呼叫端必須傳入**真實當前版本**；撤回不會
  取消已派出的工作，S3/S5 須自行處理「已派單後撤回」。
- approval_channel（ui/api）與 actor_source（browser/bearer/none）供審計區分
  瀏覽器 UI 呼叫與 API 呼叫；這是降低誤用的標記，不是身分保證。
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base

STATUS_PENDING = "pending"
STATUS_APPROVED = "approved"
STATUS_REJECTED = "rejected"
STATUS_WITHDRAWN = "withdrawn"


class ApprovalRecord(Base):
    __tablename__ = "fp180_approval_records"
    __table_args__ = (
        UniqueConstraint(
            "project_id", "artifact_kind", "artifact_id", "version",
            name="uq_fp180_approval_version",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    project_id: Mapped[int] = mapped_column(ForeignKey("drama_projects.id", ondelete="CASCADE"), index=True)
    artifact_kind: Mapped[str] = mapped_column(String(32))
    artifact_id: Mapped[str] = mapped_column(String(128))
    version: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16), default=STATUS_PENDING)
    requested_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    decided_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    approval_channel: Mapped[str] = mapped_column(String(16), default="api")
    actor_source: Mapped[str] = mapped_column(String(32), default="none")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class ApprovalAuditEvent(Base):
    """核准閘門審計事件：solo mode 下非瀏覽器來源的寫入嘗試被拒時落一筆。"""

    __tablename__ = "fp180_approval_audit_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    action: Mapped[str] = mapped_column(String(32))
    path: Mapped[str] = mapped_column(String(512))
    origin: Mapped[str | None] = mapped_column(String(512), nullable=True)
    referer: Mapped[str | None] = mapped_column(String(512), nullable=True)
    has_authorization: Mapped[bool] = mapped_column(Boolean, default=False)
    result: Mapped[str] = mapped_column(String(16), default="denied")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
