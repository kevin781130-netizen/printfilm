"""本機模型引擎設定：Profile、修訂歷史與各能力的運算來源選擇。

全部是新表（create_all 只新增，不改既有表），升級不會覆蓋既有 API Provider 設定。
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Integer, JSON, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class EngineModelProfileRow(Base):
    """一個本機模型設定檔；data 保存完整 Profile（含未知欄位），revision 每次儲存 +1。"""

    __tablename__ = "engine_model_profiles"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(120), default="")
    manifest_id: Mapped[str] = mapped_column(String(80), default="")
    manifest_version: Mapped[str] = mapped_column(String(40), default="")
    capability: Mapped[str] = mapped_column(String(16), default="video")
    data: Mapped[dict] = mapped_column(JSON, nullable=False)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class EngineModelProfileHistoryRow(Base):
    """Profile 每個修訂版本的快照（只增不改），供追溯與回復。"""

    __tablename__ = "engine_model_profile_history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    profile_id: Mapped[str] = mapped_column(String(64), index=True)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    action: Mapped[str] = mapped_column(String(32), default="update")
    data: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    actor_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class EngineComputeSelectionRow(Base):
    """影片／圖片各自的運算來源：local（本機 Profile）或 cloud（既有雲端邏輯模型）。"""

    __tablename__ = "engine_compute_selection"

    capability: Mapped[str] = mapped_column(String(16), primary_key=True)
    source: Mapped[str] = mapped_column(String(16), default="cloud")
    profile_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    cloud_model_id: Mapped[str] = mapped_column(String(256), default="")
    applied_profile_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
