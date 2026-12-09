"""本機模型引擎設定：Profile、修訂歷史與各能力的運算來源選擇。

全部是新表（create_all 只新增，不改既有表），升級不會覆蓋既有 API Provider 設定。
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Index, Integer, JSON, String, UniqueConstraint, func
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


class ModelStateEvidenceRow(Base):
    """模型庫狀態的證據帳本：每一列是「在某個模型檔案版本 × Runtime 身分 × Workflow 版本下，達到某個狀態」的一次觀察。

    不直接保存「目前狀態」：狀態由 `services/model_state.evaluate()` 以目前的環境脈絡對照證據推導，
    因此模型檔案、Runtime 或 Workflow 一旦改變，舊證據自動變成 STALE，不會被誤認為仍然有效。
    欄位只存雜湊與穩定識別碼，不含任何本機路徑。
    """

    __tablename__ = "model_state_evidence"
    __table_args__ = (
        UniqueConstraint("subject_kind", "subject_id", "level", "artifact_fp", "runtime_identity", "workflow_key", "workflow_sha",
                         name="uq_model_state_evidence_context"),
        Index("ix_model_state_evidence_subject", "subject_kind", "subject_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    subject_kind: Mapped[str] = mapped_column(String(16))
    subject_id: Mapped[str] = mapped_column(String(200))
    level: Mapped[str] = mapped_column(String(24))
    artifact_fp: Mapped[str] = mapped_column(String(64), default="")
    runtime_identity: Mapped[str] = mapped_column(String(120), default="")
    workflow_key: Mapped[str] = mapped_column(String(120), default="")
    workflow_sha: Mapped[str] = mapped_column(String(64), default="")
    source: Mapped[str] = mapped_column(String(24), default="")
    detail: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    actor_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    count: Mapped[int] = mapped_column(Integer, default=1)
    first_observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ComfyWorkflowTemplateRow(Base):
    """管理員匯入的 ComfyUI Workflow Template（只增不改）。

    每個 workflow_id@version 是一份不可變的快照：內容（含 API Prompt 與錨點映射）寫入後不再修改，
    變更一律產生新版本；舊版本永遠保留，已鎖定該版本的任務仍可重試。
    只有 status=APPROVED 且 enabled=True 的版本會被 Workflow Registry 用於新任務的自動選擇。
    """

    __tablename__ = "comfy_workflow_templates"
    __table_args__ = (UniqueConstraint("workflow_id", "version", name="uq_comfy_workflow_version"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    workflow_id: Mapped[str] = mapped_column(String(80), index=True)
    version: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(20), default="PENDING_REVIEW")  # PENDING_REVIEW／APPROVED／REJECTED
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    data: Mapped[dict] = mapped_column(JSON, nullable=False)
    template_sha256: Mapped[str] = mapped_column(String(64), default="")
    import_format: Mapped[str] = mapped_column(String(16), default="api")  # api／litegraph
    import_report: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    review_note: Mapped[str] = mapped_column(String(500), default="")
    imported_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reviewed_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
