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
from app.services.model_gateway.api_providers import ApiProviderError
from app.services.model_gateway.base import (
    CapabilityType,
    GatewayRequest,
    ProviderError,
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
            # O1（K07-C QA §5.1）：queued 取消＝从未执行，不计入 unknown_cost_job_count
            # （「unknown」只计已执行且 cost 缺失；RUNNING 取消分支仍计）。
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
                job.set_progress(0.0)              # O2（K07-C QA §5.2）：retry 重启诚实进度归零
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
        # O4（K07-C QA §5.4）：invalid result 前先收敛为终态（此前已 pop running slot），
        # 避免 job 滞留 RUNNING 而 slot 已释放的状态不一致。
        job.transition(JobStatus.FAILED)
        job.error = {"code": "INVALID_RESULT",
                     "message": f"executor result.status 非法：{status!r}",
                     "retryable": False}
        self._record_terminal_cost(job)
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
        try:
            result = self._executor(job)
        except Exception as exc:  # noqa: BLE001
            # O3（K07-C QA §5.3）：executor 例外不收尾会让 job 卡 RUNNING＋占用 slot；
            # 收敛为 retryable failed，交由既有 retry/FAILED/fallback 逻辑（complete 会释放 slot）。
            err = {"code": "EXECUTOR_EXCEPTION", "message": str(exc), "retryable": True}
            result = {"status": "failed", "error": err}
        return self.complete(job, result)

    def cost_stats(self) -> Dict[str, Any]:
        return {"known_cost_total": self.known_cost_total,
                "unknown_cost_job_count": self.unknown_cost_job_count}


# ============================================================ K07-D 整合接線

def _gateway_failure(exc: Exception) -> Dict[str, Any]:
    """ProviderError／ApiProviderError → orchestrator result dict（failed）。

    ``retryable``：ProviderError 自带；ApiProviderError 无该属性→视为 False
    （PAID_API_AUTHORIZATION_REQUIRED／TRANSPORT_NOT_CONFIGURED 等非 retryable→直接 FAILED）。
    """
    return {"status": "failed",
            "error": {"code": getattr(exc, "code", type(exc).__name__),
                      "message": str(exc),
                      "retryable": bool(getattr(exc, "retryable", False))}}


def _resolve_gateway_capability(adapter: Any, job: GenerationJob):
    """capability 推導：優先用 ``job.parameters["capability"]``（coerce）；否则在 adapter
    descriptors 中找 ``model == job.model`` 的 descriptor：恰 1 个能力则取之；0／>1 → ProviderError。"""
    params = job.parameters or {}
    if "capability" in params:
        try:
            return CapabilityType.coerce(params["capability"])
        except ValueError:
            raise ProviderError(
                "CAPABILITY_AMBIGUOUS",
                f"job.parameters['capability'] 非法：{params['capability']!r}") from None
    matched = [d for d in adapter.descriptors() if d.model == job.model]
    if not matched:
        raise ProviderError(
            "MODEL_NOT_FOUND",
            f"adapter {adapter.name!r} 无 model {job.model!r} 的 descriptor")
    if len(matched) > 1:
        raise ProviderError("CAPABILITY_AMBIGUOUS",
                            f"model {job.model!r} 匹配多个 descriptor")
    caps = matched[0].capabilities
    if len(caps) != 1:
        raise ProviderError(
            "CAPABILITY_AMBIGUOUS",
            f"model {job.model!r} 有 {len(caps)} 个能力；请以 job.parameters['capability'] 指定")
    return caps[0]


def _job_to_api_request(adapter: Any, job: GenerationJob) -> Dict[str, Any]:
    """K07-B ``ApiProvider`` request dict 映射（语义简单定义，如實記錄）：
    ``prompt``/``text`` ← ``job.prompt``；``audio`` ← ``job.input_assets[0]``（无则缺省→
    invoke 的 MISSING_REQUEST_FIELD fail-closed）；``model`` ← ``job.model``（invoke 缺省补
    adapter.model）；其余 request_fields 键（max_tokens/temperature/system/voice/language…）
    ← ``job.parameters[key]``（有才带）。``parameters["capability"]``（如有）透传给 invoke
    的 capability 检查（api adapter 能力词表为其自有，如 text_generation）。"""
    request: Dict[str, Any] = {}
    params = job.parameters or {}
    for key in adapter.request_fields:
        if key == "prompt":
            request["prompt"] = job.prompt
        elif key == "text":
            request["text"] = job.prompt
        elif key == "audio":
            assets = job.input_assets or []
            if assets:
                request["audio"] = assets[0]
        elif key == "model":
            if job.model:
                request["model"] = job.model
        elif key in params:
            request[key] = params[key]
    if "capability" in params:
        request["capability"] = params["capability"]
    return request


def build_gateway_executor(registry, *, api_adapters=None,
                           authorized_providers=frozenset()):
    """建立经 Model Gateway 执行的 orchestrator executor（K07-D 整合接线）。

    回传 ``executor(job) -> Dict[str, Any]``（``orchestrator.complete`` 的 result dict）。

    设计规则（如實實作）：
    - adapter 解析：先 ``registry.get_adapter(job.provider)``；没有则
      ``api_adapters.get(job.provider)``（K07-B ``ApiProvider`` 物件）；两者皆没有 →
      ``raise ProviderError("MODEL_NOT_FOUND")``。
    - capability 推導（僅 registry/base adapter 路徑）：優先用 ``job.parameters["capability"]``
      （``CapabilityType.coerce``）；否则找 ``model == job.model`` 的 descriptor，恰 1 能力取之；
      0／>1 → ProviderError（MODEL_NOT_FOUND／CAPABILITY_AMBIGUOUS）。
    - registry 路徑：``registry.dispatch(GatewayRequest(...))``（enforces FeatureFlags→
      FEATURE_DISABLED fail-closed、resolve、adapter.supports）；request_id=job.job_id；
      payload=job.parameters 副本＋``prompt`` 缺省回填（parameters 优先）。回应转
      ``{"status": "succeeded", **dict(GatewayResponse.result)}``，cost 缺省 None（不编造）。
    - api_adapters 路徑（K07-B）：request dict 由 ``_job_to_api_request`` 映射；
      ``authorized = job.provider in authorized_providers``；呼叫
      ``adapter.invoke(request, authorized=authorized, transport=None)``——**transport 恒 None**：
      未授权→PAID_API_AUTHORIZATION_REQUIRED；即使授权→TRANSPORT_NOT_CONFIGURED
      （**绝不实连外网／付费 API**；L5 GATED NOT RUN）。回应（已红脱敏、cost=None）转
      ``{"status": "succeeded", ...}``。
    - executor 内 catch ``ProviderError``／``ApiProviderError`` → failed result dict
      （``_gateway_failure``）：ProviderError(retryable=True) 才会走 orchestrator 的
      retry/fallback；非 retryable 直接 FAILED。
    """
    authorized = frozenset(authorized_providers)
    api_map = dict(api_adapters or {})

    def executor(job: GenerationJob) -> Dict[str, Any]:
        base_adapter = registry.get_adapter(job.provider) if registry is not None else None
        if base_adapter is not None:
            capability = _resolve_gateway_capability(base_adapter, job)
            payload = dict(job.parameters or {})
            payload.setdefault("prompt", job.prompt)
            request = GatewayRequest(request_id=job.job_id, capability=capability,
                                     model=job.model, provider=job.provider,
                                     payload=payload)
            try:
                response = registry.dispatch(request)
            except ProviderError as exc:
                return _gateway_failure(exc)
            out = dict(response.result)
            out["status"] = "succeeded"
            out.setdefault("cost", None)
            return out
        api_adapter = api_map.get(job.provider)
        if api_adapter is None:
            raise ProviderError(
                "MODEL_NOT_FOUND",
                f"provider {job.provider!r} 未注册（registry 或 api_adapters 皆无）")
        request = _job_to_api_request(api_adapter, job)
        try:
            payload = api_adapter.invoke(request,
                                         authorized=job.provider in authorized,
                                         transport=None)
        except ApiProviderError as exc:
            return _gateway_failure(exc)
        out = dict(payload) if isinstance(payload, dict) else {"result": payload}
        out["status"] = "succeeded"
        out.setdefault("cost", None)
        return out

    return executor


__all__ = ["GenerationOrchestrator", "OrchestratorError", "build_gateway_executor"]