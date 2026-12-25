"""FP3-A：MCP 生成排程確認卡持久化模型（DB 持久化，create_all 建表）。

卡片生命週期：pending → approved（人類簽發 approval_token）→ consumed（一次性
consume 後銷毀）。token 明文不存庫，只存 SHA-256 雜湊。未核准卡不得入列生成。
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import JSON, CheckConstraint, DateTime, Integer, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base

STATUS_PENDING = "pending"
STATUS_APPROVED = "approved"
STATUS_CONSUMED = "consumed"

OPERATION_GENERATION_SCHEDULE = "generation_schedule"


class ConfirmationCard(Base):
    __tablename__ = "confirmation_cards"
    __table_args__ = (
        UniqueConstraint("project_id", "idempotency_key", name="uq_confirmation_card_idempotency"),
        CheckConstraint(
            "status IN ('pending', 'approved', 'consumed')",
            name="ck_confirmation_card_status",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    project_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    operation: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict] = mapped_column(JSON, nullable=False)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default=STATUS_PENDING)
    idempotency_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    approver_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    approver_role: Mapped[str | None] = mapped_column(String(16), nullable=True)
    approval_token_hash: Mapped[str | None] = mapped_column(String(64), unique=True, nullable=True, index=True)
    card_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    token_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
