"""FP3-C1：生成排程持久化模型（DB 持久化，create_all 建表）。

排程只寫 ``pending`` 列：入列不派發、不呼叫 dispatch/ComfyUI，實際生成
仍走既有 GENERATE 閘門。冪等鍵為 (project_id, approval_token 雜湊,
payload_hash)：同鍵重送回原排程，異 payload 由 service 層拒。
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import JSON, Boolean, CheckConstraint, DateTime, Integer, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base

STATUS_PENDING = "pending"


class GenerationSchedule(Base):
    __tablename__ = "generation_schedules"
    __table_args__ = (
        UniqueConstraint(
            "project_id", "approval_token_hash", "payload_hash",
            name="uq_generation_schedule_idempotency",
        ),
        CheckConstraint("status IN ('pending')", name="ck_generation_schedule_status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    project_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    schedule: Mapped[dict] = mapped_column(JSON, nullable=False)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    approval_token_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default=STATUS_PENDING)
    # FP3-E P2-2：一張確認卡最多對應一筆排程（unique=True，card_id 取自
    # consume_approval 回傳的被消費卡 id）。
    card_id: Mapped[str] = mapped_column(String(36), nullable=False, unique=True)
    # FP3 R3 P2-2：入列時 shots 為自報值，未經 DB 核對 shot_ids 歸屬/實長；
    # 一律 False，FP3-E 派發前重驗通過才可視為已驗證。
    budget_verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
