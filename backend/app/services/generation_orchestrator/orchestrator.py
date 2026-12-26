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
from typing import Any, Callable, Dict, List, Mapping, Optional

from app.services.generation_orchestrator.job_model import (
    GenerationJob,
    JobStatus,
    TERMINAL_STATUSES,
)
from app.services.model_gateway.base import (
    CapabilityType,
    GatewayRequest,
    ProviderError,
    redact_secrets,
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
                 max_fallback_depth: int = 3,
                 fallback_map: Optional[Mapping[str, Any]] = None,
                 fallback_provider: Optional[Callable[[GenerationJob], Optional[Any]]] = None,
                 clock: Optional[Callable[[], float]] = None) -> None:
        self._executor = executor
        self._vram_limit_mb = int(vram_limit_mb)
        self._max_gpu = int(max_gpu_concurrency)
        self._max_retries = int(max_retries)
        # K07-FIX B5：fallback 限深（防環狀 fallback 無限串接）；clone 帶原 VRAM 估值照樣過准入。
        self._max_fallback_depth = int(max_fallback_depth)
        # K07-FINAL-2FIX：fallback_map——provider→provider 名（沿用原 model）或
        # (provider, target_model) tuple（付費→本機降級跨 provider 換 model，如
        # {"api-tts": ("local_tts_asr", "local-tts")}）；優先於 fallback_provider 回呼。
        self._fallback_map: Dict[str, Any] = dict(fallback_map or {})
        self._fallback_provider = fallback_provider
        self._clock = clock if clock is not None else time.monotonic
        self._heap: List[tuple] = []          # (-priority, seq, job_id)
        self._jobs: Dict[str, GenerationJob] = {}
        self._priority_of: Dict[str, int] = {}
        self._running: Dict[str, float] = {}  # job_id → 開始 monotonic 秒
        self._fallback_depth: Dict[str, int] = {}  # job_id → fallback 深度（原 job＝0）
        self._vram_of: Dict[str, int] = {}        # job_id → 入列時 estimated_vram_mb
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
        self._vram_of[job.job_id] = int(estimated_vram_mb)   # B5：fallback clone 沿用此估值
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
        if job.status in TERMINAL_STATUSES:
            # K07-FIX B4：執行中已被取消／逾時（終態）→ executor 結果不可覆蓋，安全返回。
            return job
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
            # K07-FIX B5：限深 fallback（depth < max 才 clone；防環狀無限串接）；
            # clone 帶原 job 的 estimated_vram_mb 照樣過 VRAM Admission Control。
            depth = self._fallback_depth.get(job.job_id, 0)
            if (self._fallback_provider is not None or self._fallback_map) \
                    and depth < self._max_fallback_depth:
                # K07-FINAL-2FIX：fallback_map 優先；target 可為 provider 名（沿用原 model）
                # 或 (provider, target_model) tuple（跨 provider 目標 model——讓付費降級到
                # 本機真正打通，例如 ("api-tts" → ("local_tts_asr", "local-tts"))）。
                target = None
                if job.provider in self._fallback_map:
                    target = self._fallback_map[job.provider]
                elif self._fallback_provider is not None:
                    target = self._fallback_provider(job)
                if target:
                    if isinstance(target, (tuple, list)) and len(target) == 2:
                        fb_provider = str(target[0])
                        fb_model = str(target[1])
                    else:
                        fb_provider = str(target)
                        fb_model = job.model
                    clone = GenerationJob(
                        job_id=f"{job.job_id}-fb", project_id=job.project_id,
                        shot_id=job.shot_id, provider=fb_provider, model=fb_model,
                        model_version=job.model_version, input_assets=list(job.input_assets),
                        prompt=job.prompt, negative_prompt=job.negative_prompt,
                        seed=job.seed, parameters=dict(job.parameters))
                    self._fallback_depth[clone.job_id] = depth + 1
                    self.enqueue(clone, priority=self._priority_of[job.job_id],
                                 estimated_vram_mb=self._vram_of.get(job.job_id, 0))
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
        started = self._running.get(job.job_id)
        try:
            result = self._executor(job)
        except Exception as exc:  # noqa: BLE001
            # O3（K07-C QA §5.3）：executor 例外不收尾会让 job 卡 RUNNING＋占用 slot；
            # 收敛为 retryable failed，交由既有 retry/FAILED/fallback 逻辑（complete 会释放 slot）。
            # K07-FIX B6：訊息先紅脫敏（secrets 由 executor 層源頭脱敏；此為最終防線）。
            err = {"code": "EXECUTOR_EXCEPTION",
                   "message": redact_secrets(str(exc), ()), "retryable": True}
            result = {"status": "failed", "error": err}
        # K07-FIX B4（执行中取消）：终态（CANCELLED 等）→ executor 結果不可覆蓋，安全返回。
        if job.status in TERMINAL_STATUSES:
            self._running.pop(job.job_id, None)
            return job
        # K07-FIX B4（同步逾時）：執行完畢依注入 clock 檢查 elapsed > timeout_sec → TIMED_OUT
        # （不可標 succeeded；逾時只在下一次 begin_next 掃描不到的空窗由此補上）。
        if timeout_sec is not None and started is not None:
            elapsed = self._clock() - started
            if elapsed > float(timeout_sec):
                job.error = {"code": "TIMEOUT",
                             "message": f"執行耗時 {elapsed:.6g}s 超過 timeout {timeout_sec}s（estimated / UNVERIFIED clock）",
                             "retryable": False}
                job.transition(JobStatus.TIMED_OUT)
                self._running.pop(job.job_id, None)
                self._record_terminal_cost(job)
                return job
        return self.complete(job, result)

    def cost_stats(self) -> Dict[str, Any]:
        return {"known_cost_total": self.known_cost_total,
                "unknown_cost_job_count": self.unknown_cost_job_count}


# ============================================================ K07-D 整合接線（K07-FIX-SLIM 瘦身版）

def _collect_provider_secrets(registry) -> tuple:
    """B6：自 registry 内 adapter 收集脱敏 secrets（具 api_key 属性者；本機 adapter 無）。"""
    secrets = []
    try:
        adapters = registry.adapters() if registry is not None else ()
    except Exception:  # noqa: BLE001
        adapters = ()
    for a in adapters:
        key = getattr(a, "api_key", None)
        if isinstance(key, str) and key:
            secrets.append(key)
    return tuple(secrets)


def _gateway_failure(exc: Exception, secrets: tuple = ()) -> Dict[str, Any]:
    """ProviderError → orchestrator result dict（failed）；訊息一律紅脫敏（B6）。"""
    return {"status": "failed",
            "error": {"code": getattr(exc, "code", type(exc).__name__),
                      "message": redact_secrets(str(exc), secrets),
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


def build_gateway_executor(registry):
    """建立经 Model Gateway 执行的 orchestrator executor（K07-D 整合接线；K07-FIX-SLIM 瘦身版）。

    回传 ``executor(job) -> Dict[str, Any]``（``orchestrator.complete`` 的 result dict）。

    设计规则（如實實作）：
    - **单一 registry 路径**（K07-FIX 瘦身：api_adapters 双轨与其专属映射已删除；云端
      adapter 直接继承 BaseProviderAdapter 并注册进同一 registry）：
      ``registry.get_adapter(job.provider)``；没有 → ``ProviderError("MODEL_NOT_FOUND")``。
    - capability 推導：優先用 ``job.parameters["capability"]``（``CapabilityType.coerce``）；
      否则找 ``model == job.model`` 的 descriptor，恰 1 能力取之；0／>1 →
      ProviderError（MODEL_NOT_FOUND／CAPABILITY_AMBIGUOUS）。
    - ``registry.dispatch(GatewayRequest(...))`` 统一强制：FeatureFlags→FEATURE_DISABLED、
      resolve、adapter.supports、**付费授权→PAID_API_AUTHORIZATION_REQUIRED**（B3：
      descriptor.requires_paid_authorization 且未 registry.authorize → fail-closed）。
      request_id=job.job_id；payload=job.parameters 副本＋``prompt`` 缺省回填。
    - **B1 output_assets 强制**：回应 ``dict(GatewayResponse.result)`` 必须含非空
      ``output_assets``（文字内容／音档路径／字幕 cues／ComfyUI 产物），否则 fail-closed
      ``EMPTY_OUTPUT``（retryable=False）——成功状态却无有效产出不得标 succeeded。
      cost 缺省 None（不编造）。
    - catch ``ProviderError`` → failed result dict（``_gateway_failure``，**訊息紅脱敏**）：
      retryable=True 才走 retry/fallback；非 retryable 直接 FAILED。其他例外 →
      ``EXECUTOR_EXCEPTION``（retryable=True，**訊息紅脱敏**——B6）。
    """
    secrets = _collect_provider_secrets(registry)

    def executor(job: GenerationJob) -> Dict[str, Any]:
        base_adapter = registry.get_adapter(job.provider) if registry is not None else None
        if base_adapter is None:
            raise ProviderError(
                "MODEL_NOT_FOUND",
                f"provider {job.provider!r} 未注册（registry）")
        capability = _resolve_gateway_capability(base_adapter, job)
        payload = dict(job.parameters or {})
        payload.setdefault("prompt", job.prompt)
        request = GatewayRequest(request_id=job.job_id, capability=capability,
                                 model=job.model, provider=job.provider,
                                 payload=payload)
        try:
            response = registry.dispatch(request)
        except ProviderError as exc:
            return _gateway_failure(exc, secrets)
        except Exception as exc:  # noqa: BLE001
            # B6：非 ProviderError 例外（如 registry 内部错误）→ 訊息紅脱敏再寫入。
            return {"status": "failed",
                    "error": {"code": "EXECUTOR_EXCEPTION",
                              "message": redact_secrets(str(exc), secrets),
                              "retryable": True}}
        out = dict(response.result)
        out["status"] = "succeeded"
        out.setdefault("cost", None)
        assets = out.get("output_assets")
        if not isinstance(assets, list) or not assets:
            # B1：成功却无有效产出 → fail-closed（不得标 succeeded）。
            return {"status": "failed",
                    "error": {"code": "EMPTY_OUTPUT",
                              "message": "adapter 成功回应但无有效产出（output_assets 空）；fail-closed",
                              "retryable": False}}
        return out

    return executor


__all__ = ["GenerationOrchestrator", "OrchestratorError", "build_gateway_executor"]