"""K07-D/FIX 整合測試｜Model Gateway（單一 registry 路徑）×Generation Orchestrator 全鏈。

覆蓋：(a) 全鏈成功＋**B1 output_assets 實際內容断言**＋cost 追蹤；(b) retry＋fallback；
(c) 雲端 ApiLlmAdapter 付費授權統一閘門（registry.authorize）；(d) FeatureFlags；
(e) O1–O4 回归；(f) **B4 timeout／執行中取消**；(g) **B5 fallback 限深＋VRAM  carried**；
(h) **B6 紅脫敏**（transport 例外／EXECUTOR_EXCEPTION 訊息）。**絕不實連外網／真 GPU／
付費 API**（L5 GATED NOT RUN；transport 一律注入 Fake）。
"""
from __future__ import annotations

import pytest

import app.services.model_gateway as mg
from app.services.generation_orchestrator import (
    GenerationJob,
    GenerationOrchestrator,
    JobStatus,
    OrchestratorError,
    build_gateway_executor,
)
from app.services.model_gateway import (
    ApiLlmAdapter,
    ApiProviderAdapter,
    CapabilityType,
    ComfyUIAdapter,
    FeatureFlags,
    LMStudioAdapter,
    LocalTtsAsrAdapter,
    ProviderError,
    ProviderRegistry,
    redact_secrets,
)

FAKE_KEY = "fake-integration-key-9999"  # 測試用假 key（非真實憑證）


class FakeTransport:
    """測試用 transport（callable 契約，同 K07-A）：記錄呼叫、回預設回應。**絕不實連。**"""

    def __init__(self, response=None, raises=None):
        self.calls = []
        self._response = response if response is not None else {"text": "fake-ok"}
        self._raises = raises

    def __call__(self, url, payload):
        self.calls.append((url, payload))
        if self._raises is not None:
            raise self._raises
        return dict(self._response)


class FakePostTransport:
    """測試用 transport（post 契約，雲端 adapter 用）。"""

    def __init__(self, responder=None):
        self.calls = []
        self._responder = responder or (lambda url, headers, body: (200, {"ok": True}))

    def post(self, url, headers, body):
        self.calls.append({"url": url, "headers": headers, "body": body})
        return self._responder(url, headers, body)


def _local_registry():
    reg = ProviderRegistry()
    reg.register(LMStudioAdapter(transport=FakeTransport(
        response={"choices": [{"message": {"content": "llm-ok"}}]})))
    reg.register(ComfyUIAdapter(transport=FakeTransport(
        response={"prompt_id": "p-1", "output_assets": [{"kind": "image", "path": "o.png"}]})))
    reg.register(LocalTtsAsrAdapter(
        tts_handler=lambda p: {"audio": "fake.wav", "items": p},
        asr_handler=lambda p: {"cues": [{"start_ms": 0, "text": "hi"}]}))
    return reg


def _job(job_id, provider, model, **kw):
    kw.setdefault("prompt", "job-prompt")   # K07-FIX B2：LMStudio 需非空 prompt（或 messages）
    return GenerationJob(job_id=job_id, project_id="proj1", shot_id="shot1",
                         provider=provider, model=model, **kw)


def _ok_result(text="t"):
    return {"status": "succeeded", "output_assets": [{"kind": "text", "text": text}]}


# ============================================================ 套件匯出（瘦身後）

def test_gateway_package_exports_slim():
    for name in ("ApiLlmAdapter", "ApiTtsAdapter", "ApiAsrAdapter", "ApiLipSyncAdapter",
                 "ApiProviderAdapter", "redact_secrets"):
        assert hasattr(mg, name) and name in mg.__all__
    # 瘦身：ApiProviderError 已刪；原有 base/local 匯出保持
    assert not hasattr(mg, "ApiProviderError") and "ApiProviderError" not in mg.__all__
    for name in ("BaseProviderAdapter", "CapabilityType", "FeatureFlags", "GatewayRequest",
                 "GatewayResponse", "ModelDescriptor", "ProviderError", "ProviderRegistry",
                 "ComfyUIAdapter", "LMStudioAdapter", "LocalTtsAsrAdapter"):
        assert name in mg.__all__ and hasattr(mg, name)
    assert redact_secrets({"api_key": FAKE_KEY}, (FAKE_KEY,)) == {"api_key": "[REDACTED]"}


# ============================================================ (a) 全鏈＋B1 output_assets

def test_full_chain_local_providers_output_assets_and_cost():
    reg = _local_registry()
    o = GenerationOrchestrator(executor=build_gateway_executor(reg))
    o.enqueue(_job("j-llm", "lmstudio", "local-llm"), priority=3)
    o.enqueue(_job("j-img", "comfyui", "h3-local",
                   parameters={"capability": "t2i"}), priority=2)
    o.enqueue(_job("j-tts", "local_tts_asr", "local-tts-asr",
                   parameters={"capability": "tts"}), priority=1)
    j1 = o.process_next()
    assert j1.status == JobStatus.SUCCEEDED
    # B1：output_assets 實際內容（非空、kind 正確）——不可只斷 status
    assert j1.output_assets == [{"kind": "text", "text": "llm-ok"}]
    j2 = o.process_next()
    assert j2.status == JobStatus.SUCCEEDED
    assert j2.output_assets == [{"kind": "image", "path": "o.png"}]
    j3 = o.process_next()
    assert j3.status == JobStatus.SUCCEEDED
    assert j3.output_assets == [{"kind": "audio", "path": "fake.wav"}]
    assert o.process_next() is None
    # cost 追蹤：回應皆無 cost 欄位→executor 補 None→unknown（不编造）
    stats = o.cost_stats()
    assert stats["known_cost_total"] == 0.0 and stats["unknown_cost_job_count"] == 3
    assert all(j.cost is None for j in (j1, j2, j3))
    assert o.running_count() == 0


def test_executor_capability_inference_and_errors():
    reg = _local_registry()
    executor = build_gateway_executor(reg)
    r = executor(_job("x1", "lmstudio", "local-llm"))
    assert r["status"] == "succeeded" and r["output_assets"]
    with pytest.raises(ProviderError) as exc:      # 多能力未指定 capability
        executor(_job("x2", "comfyui", "h3-local"))
    assert exc.value.code == "CAPABILITY_AMBIGUOUS"
    with pytest.raises(ProviderError) as exc2:     # 未注册 provider
        executor(_job("x3", "no-such", "m"))
    assert exc2.value.code == "MODEL_NOT_FOUND"


# ============================================================ (b) retry＋fallback

def test_retryable_failure_requeues_then_succeeds():
    transport = FakeTransport(raises=RuntimeError("boom-first"))
    reg = ProviderRegistry()
    reg.register(LMStudioAdapter(transport=transport))
    o = GenerationOrchestrator(executor=build_gateway_executor(reg), max_retries=3)
    o.enqueue(_job("r1", "lmstudio", "local-llm"))
    job = o.process_next()          # transport 例外→LMSTUDIO_TRANSPORT_ERROR(retryable)→requeue
    assert job.status == JobStatus.QUEUED and job.retry_count == 1
    transport._raises = None
    transport._response = {"choices": [{"message": {"content": "second-ok"}}]}
    job = o.process_next()
    assert job.status == JobStatus.SUCCEEDED and job.retry_count == 1
    assert job.output_assets == [{"kind": "text", "text": "second-ok"}]
    assert len(transport.calls) == 2


def test_non_retryable_failure_triggers_fallback_clone():
    reg = ProviderRegistry()
    reg.register(LMStudioAdapter(transport=FakeTransport(
        response={"error": "hard-fail", "retryable": False})))
    fb_calls = []

    def fallback(job):
        fb_calls.append(job.job_id)
        return "fb-llm"

    o = GenerationOrchestrator(executor=build_gateway_executor(reg),
                               fallback_provider=fallback)
    o.enqueue(_job("f1", "lmstudio", "local-llm"))
    job = o.process_next()
    assert job.status == JobStatus.FAILED
    assert job.error["code"] == "LMSTUDIO_PROVIDER_ERROR" and job.error["retryable"] is False
    assert fb_calls == ["f1"]
    assert o.pending_count() == 1
    clone = o.begin_next()
    assert clone is not None and clone.provider == "fb-llm" and clone.job_id == "f1-fb"


# ============================================================ (c) 雲端付費授權統一閘門

def test_cloud_api_paid_gate_via_registry():
    ft = FakePostTransport(responder=lambda u, h, b: (200, {"text": "cloud-ok"}))
    reg = _local_registry()
    reg.register(ApiLlmAdapter(api_key=FAKE_KEY, transport=ft))   # 雲端 adapter 直接注册同一 registry
    o = GenerationOrchestrator(executor=build_gateway_executor(reg))
    # 未授權→PAID_API_AUTHORIZATION_REQUIRED（不觸碰 transport、無 key 洩漏）
    o.enqueue(_job("c1", "api-llm", "default", prompt="hello"))
    job = o.process_next()
    assert job.status == JobStatus.FAILED
    assert job.error["code"] == "PAID_API_AUTHORIZATION_REQUIRED"
    assert job.error["retryable"] is False
    assert ft.calls == []
    assert FAKE_KEY not in str(job) and FAKE_KEY not in str(job.error)
    # authorize 後即通（成功映射＋output_assets）
    reg.authorize("api-llm")
    o2 = GenerationOrchestrator(executor=build_gateway_executor(reg))
    o2.enqueue(_job("c2", "api-llm", "default", prompt="hello"))
    job2 = o2.process_next()
    assert job2.status == JobStatus.SUCCEEDED
    assert job2.output_assets == [{"kind": "text", "text": "cloud-ok"}]
    assert len(ft.calls) == 1
    assert ft.calls[0]["headers"]["Authorization"] == "Bearer " + FAKE_KEY
    assert FAKE_KEY not in str(job2)


# ============================================================ (d) FeatureFlags

def test_feature_flag_disabled_reaches_failed_and_releases_slot():
    reg = _local_registry()
    reg.set_feature_flags(FeatureFlags.only(
        CapabilityType.LLM, CapabilityType.TTS, CapabilityType.ASR))  # 排除 T2I
    o = GenerationOrchestrator(executor=build_gateway_executor(reg))
    o.enqueue(_job("d1", "comfyui", "h3-local", parameters={"capability": "t2i"}))
    job = o.process_next()
    assert job.status == JobStatus.FAILED
    assert job.error["code"] == "FEATURE_DISABLED"
    assert job.error["retryable"] is False
    assert o.running_count() == 0
    assert o.pending_count() == 0


# ============================================================ (e) O1–O4 回归

def test_o1_queued_cancel_not_counted_as_unknown_cost():
    o = GenerationOrchestrator()
    o.enqueue(_job("q1", "p", "m"))
    assert o.cancel("q1") is True
    assert o.get_job("q1").status == JobStatus.CANCELLED
    assert o.cost_stats()["unknown_cost_job_count"] == 0


def test_o2_retry_requeue_resets_progress():
    def executor(job):
        job.set_progress(0.5)
        return {"status": "failed",
                "error": {"code": "RETRY_ME", "message": "x", "retryable": True}}

    o = GenerationOrchestrator(executor=executor)
    o.enqueue(_job("p1", "p", "m"))
    job = o.process_next()
    assert job.status == JobStatus.QUEUED and job.retry_count == 1
    assert job.progress == 0.0


def test_o3_executor_exception_converges_not_stuck_running():
    def always_raises(job):
        raise RuntimeError("executor-down")

    o = GenerationOrchestrator(executor=always_raises, max_retries=0)
    o.enqueue(_job("e1", "p", "m"))
    job = o.process_next()
    assert job.status == JobStatus.FAILED
    assert job.error["code"] == "EXECUTOR_EXCEPTION" and job.error["retryable"] is True
    assert o.running_count() == 0


def test_o4_invalid_result_marks_failed_before_raise():
    o = GenerationOrchestrator(executor=lambda j: {"status": "bogus"})
    o.enqueue(_job("b1", "p", "m"))
    with pytest.raises(OrchestratorError) as exc:
        o.process_next()
    assert exc.value.code == "INVALID_RESULT"
    job = o.get_job("b1")
    assert job.status == JobStatus.FAILED
    assert job.error["code"] == "INVALID_RESULT"
    assert o.running_count() == 0


# ============================================================ (f) B4：timeout／執行中取消

def test_b4_post_execution_timeout_not_succeeded():
    clock = [0.0]
    reg = _local_registry()

    def slow_executor(job):
        clock[0] = 1000.0            # 模擬執行耗時 1000s（注入 clock）
        return _ok_result("late")

    o = GenerationOrchestrator(executor=slow_executor, clock=lambda: clock[0])
    o.enqueue(_job("t1", "lmstudio", "local-llm"))
    job = o.process_next(timeout_sec=1)
    assert job.status == JobStatus.TIMED_OUT    # 不可標 succeeded
    assert job.error["code"] == "TIMEOUT"
    assert o.running_count() == 0
    assert job.output_assets == []              # 结果被丢弃


def test_b4_cancel_during_execution_no_exception_and_result_discarded():
    reg = _local_registry()
    holder = {}

    def cancel_mid_executor(job):
        assert holder["o"].cancel(job.job_id) is True   # 執行中取消→不擲例外
        return _ok_result("discarded")

    o = GenerationOrchestrator(executor=cancel_mid_executor)
    holder["o"] = o
    o.enqueue(_job("cx", "lmstudio", "local-llm"))
    job = o.process_next()                        # 不擲 ValueError
    assert job.status == JobStatus.CANCELLED      # 终态不可被 executor 结果覆盖
    assert job.output_assets == []
    assert o.running_count() == 0


# ============================================================ (g) B5：fallback 限深＋VRAM

def test_b5_fallback_depth_limit_and_vram_carried():
    reg = _local_registry()
    always_fail = FakeTransport(response={"error": "hard", "retryable": False})
    reg2 = ProviderRegistry()
    reg2.register(LMStudioAdapter(transport=always_fail))
    fb_seen = []

    def fallback(job):
        fb_seen.append(job.job_id)
        return "fb-llm"

    o = GenerationOrchestrator(executor=build_gateway_executor(reg2),
                               max_retries=0, max_fallback_depth=3,
                               fallback_provider=fallback)
    o.enqueue(_job("j1", "lmstudio", "local-llm"), estimated_vram_mb=100)
    guard = 0
    while (o.pending_count() > 0 or o.running_count() > 0) and guard < 50:
        o.process_next()
        guard += 1
    clone_ids = [jid for jid in o._jobs if jid.endswith("-fb")]
    # 限深 3：j1-fb／j1-fb-fb／j1-fb-fb-fb 共 3 個 clone；不再产生第 4 层
    assert sorted(clone_ids) == ["j1-fb", "j1-fb-fb", "j1-fb-fb-fb"]
    assert "j1-fb-fb-fb-fb" not in o._jobs
    assert guard < 50 and o.pending_count() == 0 and o.running_count() == 0
    # clone 帶原 VRAM 估值（照樣過 Admission Control；白盒断言內部记录）
    assert o._vram_of["j1-fb"] == 100 and o._vram_of["j1-fb-fb-fb"] == 100
    assert o._fallback_depth["j1-fb-fb-fb"] == 3


# ============================================================ (i) K07-FINAL-2FIX：fallback_map 跨 provider 降級

def test_fallback_map_cross_provider_model_downgrade():
    # 付費 api-tts（未授權）→ fallback_map ("api-tts" → ("local_tts_asr", "local-tts-asr"))
    # → clone 帶目標 provider＋model（原 model "default" → 本機 "local-tts-asr"）
    # → 本機成功取得實質音檔 output_assets。
    from app.services.model_gateway import ApiTtsAdapter
    reg = _local_registry()
    reg.register(ApiTtsAdapter(api_key=FAKE_KEY))   # 雲端付費 adapter（未授權即拒）
    o = GenerationOrchestrator(
        executor=build_gateway_executor(reg),
        max_retries=0,
        fallback_map={"api-tts": ("local_tts_asr", "local-tts-asr")})
    # parameters 指定 capability（clone 至多能力 adapter 需明確能力；生产调用端同理）
    o.enqueue(_job("fb1", "api-tts", "default", prompt="read this",
                   parameters={"capability": "tts"}))
    job = o.process_next()
    assert job.status == JobStatus.FAILED
    assert job.error["code"] == "PAID_API_AUTHORIZATION_REQUIRED"
    assert o.pending_count() == 1
    clone = o.begin_next()
    assert clone is not None
    assert clone.provider == "local_tts_asr" and clone.model == "local-tts-asr"  # 跨 provider 目標 model
    # clone 已由 begin_next 派發（running）→ 直接经 executor＋complete 收尾
    job2 = o.complete(clone, build_gateway_executor(reg)(clone))
    assert job2.status == JobStatus.SUCCEEDED
    assert job2.output_assets and job2.output_assets[0]["kind"] == "audio"
    assert job2.output_assets[0]["path"] == "fake.wav"


def test_fallback_map_string_value_keeps_original_model():
    # fallback_map 值為 provider 名（非 tuple）→ 沿用原 model。
    reg = ProviderRegistry()
    reg.register(LMStudioAdapter(transport=FakeTransport(
        response={"error": "hard", "retryable": False})))
    o = GenerationOrchestrator(
        executor=build_gateway_executor(reg), max_retries=0,
        fallback_map={"lmstudio": "fb-llm"})
    o.enqueue(_job("sm1", "lmstudio", "local-llm"))
    job = o.process_next()
    assert job.status == JobStatus.FAILED
    clone = o.begin_next()
    assert clone.provider == "fb-llm" and clone.model == "local-llm"  # 沿用原 model


# ============================================================ (h) B6：紅脫敏

def test_b6_transport_exception_message_redacted_in_job_error():
    # 本機 adapter 無 api_key secrets——紅脱敏契约＝sk- token 模式（key 明文的 adapter 端
    # secrets 脱敏由云端 adapter 测试覆盖：test_transport_exception_redacted）。
    transport = FakeTransport(raises=RuntimeError("auth failed sk-leak12345678 tail"))
    reg = ProviderRegistry()
    reg.register(LMStudioAdapter(transport=transport))
    o = GenerationOrchestrator(executor=build_gateway_executor(reg), max_retries=0)
    o.enqueue(_job("s1", "lmstudio", "local-llm"))
    job = o.process_next()
    assert job.status == JobStatus.FAILED
    assert job.error["code"] == "LMSTUDIO_TRANSPORT_ERROR"
    assert "sk-leak12345678" not in str(job.error)
    assert "[REDACTED]" in job.error["message"]


def test_b6_executor_exception_message_redacted():
    def leaking(job):
        raise RuntimeError("internal leak sk-abcd1234efgh")

    o = GenerationOrchestrator(executor=leaking, max_retries=0)
    o.enqueue(_job("s2", "p", "m"))
    job = o.process_next()
    assert job.status == JobStatus.FAILED
    assert job.error["code"] == "EXECUTOR_EXCEPTION"
    assert "sk-abcd1234efgh" not in str(job.error) and "[REDACTED]" in job.error["message"]