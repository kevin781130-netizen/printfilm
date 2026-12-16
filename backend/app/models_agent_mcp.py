"""Agent service credentials and append-only MCP audit records."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, CheckConstraint, DateTime, ForeignKey, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class AgentServiceToken(Base):
    """A revocable service identity; only the SHA-256 digest is persisted."""

    __tablename__ = "agent_service_tokens"
    __table_args__ = (
        CheckConstraint("daily_budget_fen >= 0", name="ck_agent_service_token_budget_nonnegative"),
        CheckConstraint("max_parallel_generations >= 1", name="ck_agent_service_token_parallel_positive"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    allowed_project_ids: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    scopes: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    daily_budget_fen: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_parallel_generations: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AgentAuditLog(Base):
    """Security and billing audit event; request content is sanitized before insertion."""

    __tablename__ = "agent_audit_logs"
    __table_args__ = (
        CheckConstraint("decision IN ('allow', 'deny')", name="ck_agent_audit_log_decision"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    agent_token_id: Mapped[int | None] = mapped_column(
        ForeignKey("agent_service_tokens.id", ondelete="SET NULL"), nullable=True, index=True
    )
    agent_name: Mapped[str] = mapped_column(String(128), nullable=False)
    method: Mapped[str] = mapped_column(String(128), nullable=False)
    tool_or_resource: Mapped[str | None] = mapped_column(String(256), nullable=True)
    project_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    decision: Mapped[str] = mapped_column(String(8), nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    estimated_cost_fen: Mapped[int | None] = mapped_column(Integer, nullable=True)
    billing_owner_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    request_summary: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
