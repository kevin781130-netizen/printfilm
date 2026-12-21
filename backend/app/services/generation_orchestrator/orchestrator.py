"""K07-C｜Generation orchestrator（最小設計切片；production wiring 属后续切片）。

Priority Queue（高優先先出、同優先 FIFO）＋GPU 單併發互斥（max_gpu_concurrency=1）
＋VRAM Admission Control（預設 32768 MiB，**estimated / UNVERIFIED**——如實）
＋Retry／Fallback／Timeout／Cancellation＋誠實 Cost Tracking
（``known_cost_total``＋``unknown_cost_job_count``；cost 缺資料→None 不編造）。

L1–L4 純 CPU＋注入 executor／clock（Fake）；**L5 真實 GPU（RTX 5090）GATED NOT RUN**
——本模組絕不啟動真 GPU／絕不實連外部服務。零新增第三方依賴（純 stdlib）。
"""
from __future__ import annotations

import heapq
import itertools
import time
from typing import Any, Callable, Dict, List, Optional

from app.services.generation_orchestrator.job_model import (
    GenerationJob,
    JobStatus,
    TERMINAL_STATUSES,
)


class OrchestratorError(Exception):
    """orchestrator 操作失敗；``code`` 為穩定錯誤碼（VRAM_EXCEEDED／INVALID_STATE／…）。"""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


class GenerationOrchestrator:
    """Generation Job 排程器（設計契約切片）。"""

    DEFAULT_VRAM_LIMIT_MB = 32768   # estimated / UNVERIFIED（RTX 5090 32GB 慣稱值——非實測，如實）
    DEFAULT_MAX_GPU_CONCURRENCY = 1

    def __init__(self, *, executor: Optional[Callable[[GenerationJob], Dict[str, Any]]] = None,
                 vram_limit_mb: int = DEFAULT_VRAM_LIMIT_MB,
                 max_gpu_concurrency: int = DEFAULT_MAX_GPU_CONCURRENCY,
                 max_retries: int = 3,
                 fallback_provider: Optional[Callable[[GenerationJob], Optional[str]]] = None,
                 clock: Optional[Callable[[], float]] = None) -> None:
        self._executor = executor
        self._vram_limit_mb = int(vram_limit_mb)
        self._max_gpu = int(max_gpu_concurrency)
        self._max_retries = int(max_retries)
        self._fallback_provider = fallback_provider
        self._clock = clock if clock is not None else time.monotonic
        self._heap: List[tuple] = []          # (-priority, seq, job_id)
        self._jobs: Dict[str, GenerationJob] = {}
        self._priority_of: Dict[str, int] = {}
        self._running: Dict[str, float] = {}  # job_id → 開始 monotonic 秒
        self._seq = itertools.count()
        self.known_cost_total = 0.0
        self.unknown_cost_job_count = 0

    # ---- 入列（VRAM Admission fail-closed）----
    def enqueue(self, job: GenerationJob, *, priority: int = 0,
                estimated_vram_mb: int = 0) -> None:
        if int(estimated_vram_mb) > self._vram_limit_mb:
            raise OrchestratorError(
                "VRAM_EXCEEDED",
                f"estimated {estimated_vram_mb} MiB > 限額 {self._vram_limit_mb} MiB"
                f"（estimated / UNVERIFIED）")
        if job.job_id in self._jobs:
            raise OrchestratorError("DUPLICATE_JOB", f"job_id {job.job_id!r} 已存在")
        if job.status != JobStatus.QUEUED:
            raise OrchestratorError(
                "INVALID_STATE", f"僅 queued 可入列（現在 {job.status.value}）")
        self._jobs[job.job_id] = job
        self._priority_of[job.job_id] = int(priority)
        heapq.heappush(self._heap, (-int(priority), next(self._seq), job.job_id))

    def pending_count(self) -> int:
        return sum(1 for _, _, jid in self._heap
                   if self._jobs.get(jid) is not None
                   and self._jobs[jid].status == JobStatus.QUEUED)

    def running_count(self) -> int:
        return len(self._running)

    def get_job(self, job_id: str) -> Optional[GenerationJob]:
        return self._jobs.get(job_id)

    # ---- 取消 ----
    def cancel(self, job_id: str) -> bool:
        job = self._jobs.get(job_id)
        if job is None or job.status in TERMINAL_STATUSES:
            return False
        if job.status == JobStatus.QUEUED:
            job.transition(JobStatus.CANCELLED)   # heap 条目 lazy-skip（_pop_queued）
            self._record_terminal_cost(job)
            return True
        # RUNNING
        job.transition(JobStatus.CANCELLED)
        self._running.pop(job_id, None)
        self._record_terminal_cost(job)
        return True

    # ---- 派发（GPU 單併發互斥＋Timeout 掃描）----
    def _sweep_timeouts(self, timeout_sec: Optional[float]) -> None:
        if timeout_sec is None:
            return
        now = self._clock()
        for jid, started in list(self._running.items()):
            if now - started > float(timeout_sec):
                job = self._jobs[jid]
                job.error = {"code": "TIMEOUT",
                             "message": f"執行超過 {timeout_sec}s（estimated / UNVERIFIED clock）",
                             "retryable": False}
                job.transition(JobStatus.TIMED_OUT)
                self._running.pop(jid, None)
                self._record_terminal_cost(job)

    def _pop_queued(self) -> Optional[GenerationJob]:
        while self._heap:
            _negp, _seq, jid = heapq.heappop(self._heap)
            job = self._jobs.get(jid)
            if job is None or job.status != JobStatus.QUEUED:
                continue   # cancelled／已失效条目 lazy-skip
            return job
        return None

    def begin_next(self, *, timeout_sec: Optional[float] = None) -> Optional[GenerationJob]:
        """GPU 單併發互斥：已满→None；否则取最高優先（同優先 FIFO）queued job 標 running。"""
        self._sweep_timeouts(timeout_sec)
        if len(self._running) >= self._max_gpu:
            return None
        job = self._pop_queued()
        if job is None:
            return None
        job.transition(JobStatus.RUNNING)
        self._running[job.job_id] = self._clock()
        return job

    # ---- 結果套用（成功／retry requeue／fallback／cost）----
    def complete(self, job: GenerationJob, result: Dict[str, Any]) -> GenerationJob:
        self._running.pop(job.job_id, None)
        status = result.get("status")
        if status == "succeeded":
            job.transition(JobStatus.SUCCEEDED)
            job.output_assets = list(result.get("output_assets", []))
            job.cost = result.get("cost")   # None＝unknown（不編造）
            self._record_terminal_cost(job)
            return job
        if status == "failed":
            err = dict(result.get("error") or
                       {"code": "UNKNOWN", "message": "failed", "retryable": True})
            retryable = bool(err.get("retryable", True))
            if retryable and job.retry_count < self._max_retries:
                job.retry_count += 1
                job.transition(JobStatus.QUEUED)   # retry requeue（running→queued）
                heapq.heappush(self._heap,
                               (-self._priority_of[job.job_id], next(self._seq), job.job_id))
                return job
            job.error = err
            job.transition(JobStatus.FAILED)       # 终态
            self._record_terminal_cost(job)
            if self._fallback_provider is not None:
                fb = self._fallback_provider(job)
                if fb:
                    clone = GenerationJob(
                        job_id=f"{job.job_id}-fb", project_id=job.project_id,
                        shot_id=job.shot_id, provider=fb, model=job.model,
                        model_version=job.model_version, input_assets=list(job.input_assets),
                        prompt=job.prompt, negative_prompt=job.negative_prompt,
                        seed=job.seed, parameters=dict(job.parameters))
                    self.enqueue(clone, priority=self._priority_of[job.job_id])
            return job
        raise OrchestratorError("INVALID_RESULT", f"executor result.status 非法：{status!r}")

    def _record_terminal_cost(self, job: GenerationJob) -> None:
        if job.cost is not None:
            self.known_cost_total += float(job.cost)
        else:
            self.unknown_cost_job_count += 1

    # ---- 便利路徑（executor 必須注入；絕不實啟 GPU／外部服務）----
    def process_next(self, *, timeout_sec: Optional[float] = None) -> Optional[GenerationJob]:
        if self._executor is None:
            raise OrchestratorError(
                "EXECUTOR_NOT_CONFIGURED",
                "process_next 需要注入 executor（K07 硬边界：绝不实启 GPU／外部服务）")
        job = self.begin_next(timeout_sec=timeout_sec)
        if job is None:
            return None
        result = self._executor(job)
        return self.complete(job, result)

    def cost_stats(self) -> Dict[str, Any]:
        return {"known_cost_total": self.known_cost_total,
                "unknown_cost_job_count": self.unknown_cost_job_count}


__all__ = ["GenerationOrchestrator", "OrchestratorError"]