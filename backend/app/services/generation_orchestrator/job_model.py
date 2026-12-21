"""K07-C｜Generation Job 資料契約與嚴格狀態機（純 stdlib 薄 dataclass）。

base 重錨 f348d78e913ad95e9a4c1956d6fb28ce50d4559e（branch k07/c-orchestrator）。
严格状态机：
- queued → running（派发）｜queued → cancelled（排队中取消）
- running → succeeded｜failed｜cancelled｜timed_out（终态）
- running → queued（retry requeue；retry_count 由 orchestrator 递增）
- 终态（succeeded/failed/cancelled/timed_out）**不可逆**。
progress ∈ [0,1]（set_progress 严格验证）；cost 缺资料预设 None（不编造）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional


class JobStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"


TERMINAL_STATUSES = frozenset({JobStatus.SUCCEEDED, JobStatus.FAILED,
                               JobStatus.CANCELLED, JobStatus.TIMED_OUT})

_ALLOWED_TRANSITIONS: Dict[JobStatus, frozenset] = {
    JobStatus.QUEUED: frozenset({JobStatus.RUNNING, JobStatus.CANCELLED}),
    JobStatus.RUNNING: frozenset({JobStatus.SUCCEEDED, JobStatus.FAILED,
                                  JobStatus.CANCELLED, JobStatus.TIMED_OUT,
                                  JobStatus.QUEUED}),  # 末项＝retry requeue
}


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class GenerationJob:
    """完整 18 欄位（工單清單、順序一致）。"""

    job_id: str
    project_id: str
    shot_id: str
    provider: str
    model: str
    model_version: str = ""
    input_assets: List[Any] = field(default_factory=list)
    prompt: str = ""
    negative_prompt: str = ""
    seed: Optional[int] = None
    parameters: Dict[str, Any] = field(default_factory=dict)
    status: JobStatus = JobStatus.QUEUED
    progress: float = 0.0
    retry_count: int = 0
    cost: Optional[float] = None          # 缺資料預設 None（不編造）
    output_assets: List[Any] = field(default_factory=list)
    error: Optional[Dict[str, Any]] = None
    timestamps: Dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not (0.0 <= self.progress <= 1.0):
            raise ValueError(f"progress 必須在 [0,1]（得到 {self.progress}）")
        if self.retry_count < 0:
            raise ValueError(f"retry_count 不可為負（得到 {self.retry_count}）")
        if not isinstance(self.job_id, str) or not self.job_id.strip():
            raise ValueError("job_id 必須是非空字串")

    def transition(self, to: JobStatus) -> None:
        """严格状态转移；非法→ValueError（INVALID_TRANSITION）。终态不可逆。"""
        to = JobStatus(to)
        if self.status in TERMINAL_STATUSES:
            raise ValueError(f"INVALID_TRANSITION: 終態 {self.status.value} 不可逆")
        if to not in _ALLOWED_TRANSITIONS.get(self.status, frozenset()):
            raise ValueError(f"INVALID_TRANSITION: {self.status.value} → {to.value}")
        self.status = to
        now = _utcnow_iso()
        self.timestamps["updated_at"] = now
        if to == JobStatus.RUNNING:
            self.timestamps.setdefault("started_at", now)
        if to in TERMINAL_STATUSES:
            self.timestamps["finished_at"] = now

    def set_progress(self, value: float) -> None:
        value = float(value)
        if not (0.0 <= value <= 1.0):
            raise ValueError(f"PROGRESS_OUT_OF_RANGE: {value} 不在 [0,1]")
        self.progress = value


__all__ = ["JobStatus", "TERMINAL_STATUSES", "GenerationJob"]