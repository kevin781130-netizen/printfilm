"""FP180-S1 核准往返持久化模型。

核准紀錄以 (project_id, artifact_kind, artifact_id, version) 為唯一鍵：
同版重送只建一次（冪等），版本綁定確保舊版核准不可續跑。
狀態：pending → approved / rejected / withdrawn；withdrawn 可由 pending 或 approved 轉入。
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, UniqueConstraint, func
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
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
