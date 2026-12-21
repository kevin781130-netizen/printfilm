"""K07-D 整合測試｜Model Gateway（base＋local＋api）×Generation Orchestrator 全鏈。

覆蓋（工單必修 4）：(a) build_gateway_executor＋orchestrator 全鏈（三本機 adapter、
cost 追蹤缺 cost→unknown）；(b) retryable 失敗自動 retry 重入列＋fallback 切換；
(c) 雲端 ApiLlmAdapter 未列入 authorized_providers→FAILED PAID_API_AUTHORIZATION_REQUIRED
且無 api_key 明文洩漏；(d) FeatureFlags 關閉→FEATURE_DISABLED fail-closed＋slot 釋放；
(e) O1–O4 邊界修補回歸斷言。**絕不實連外網／localhost、絕不啟動真 GPU／付費 API**
（L5 GATED NOT RUN；transport 一律注入 Fake）。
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
    ApiAsrAdapter,
    ApiLipSyncAdapter,
    ApiLlmAdapter,
    ApiProviderError,
    ApiTtsAdapter,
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


def _local_registry():
    reg = ProviderRegistry()
    reg.register(LMStudioAdapter(transport=FakeTransport()))
    reg.register(ComfyUIAdapter(transport=FakeTransport()))
    reg.register(LocalTtsAsrAdapter(
        tts_handler=lambda p: {"audio": "fake.wav", "items": p},
        asr_handler=lambda p: {"cues": [{"start_ms": 0, "text": "hi"}]}))
    return reg


def _job(job_id, provider, model, **kw):
    return GenerationJob(job_id=job_id, project_id="proj1", shot_id="shot1",
                         provider=provider, model=model, **kw)


# ============================================================ 必修 1：套件匯出

def test_gateway_package_exports_k07b_names():
    for name in ("ApiLlmAdapter", "ApiTtsAdapter", "ApiAsrAdapter", "ApiLipSyncAdapter",
                 "ApiProviderError", "redact_secrets"):
        assert hasattr(mg, name), f"model_gateway 缺匯出 {name}"
        assert name in mg.__all__, f"__all__ 缺 {name}"
    # 原有匯出保持不變
    for name in ("BaseProviderAdapter", "CapabilityType", "FeatureFlags", "GatewayRequest",
                 "GatewayResponse", "ModelDescriptor", "ProviderError", "ProviderRegistry",
                 "ComfyUIAdapter", "LMStudioAdapter", "LocalTtsAsrAdapter"):
        assert name in mg.__all__ and hasattr(mg, name)
    assert redact_secrets({"api_key": FAKE_KEY}, (FAKE_KEY,)) == {"api_key": "[REDACTED]"}


# ============================================================ (a) 全鏈成功＋cost 追蹤

def test_full_chain_local_providers_succeed_and_cost_unknown():
    reg = _local_registry()
    executor = build_gateway_executor(reg)
    o = GenerationOrchestrator(executor=executor)
    o.enqueue(_job("j-llm", "lmstudio", "local-llm"), priority=3)
    o.enqueue(_job("j-img", "comfyui", "h3-local",
                   parameters={"capability": "t2i"}), priority=2)
    o.enqueue(_job("j-tts", "local_tts_asr", "local-tts-asr",
                   parameters={"capability": "tts"}), priority=1)
    j1 = o.process_next()
    assert j1.status == JobStatus.SUCCEEDED and j1.job_id == "j-llm"
    j2 = o.process_next()
    assert j2.status == JobStatus.SUCCEEDED and j2.job_id == "j-img"
    j3 = o.process_next()
    assert j3.status == JobStatus.SUCCEEDED and j3.job_id == "j-tts"
    assert o.process_next() is None                      # 队列已空
    # cost 追蹤：三 job 回應皆無 cost 欄位→executor 補 None→unknown（不编造）
    stats = o.cost_stats()
    assert stats["known_cost_total"] == 0.0
    assert stats["unknown_cost_job_count"] == 3
    assert all(j.cost is None for j in (j1, j2, j3))
    assert o.running_count() == 0


def test_executor_capability_inference_and_errors():
    reg = _local_registry()
    executor = build_gateway_executor(reg)
    # descriptor 恰 1 能力→自动取（lmstudio/local-llm＝LLM）
    r = executor(_job("x1", "lmstudio", "local-llm"))
    assert r["status"] == "succeeded" and "text" in r
    # 多能力 descriptor 未指定 capability→CAPABILITY_AMBIGUOUS
    with pytest.raises(ProviderError) as exc:
        executor(_job("x2", "comfyui", "h3-local"))
    assert exc.value.code == "CAPABILITY_AMBIGUOUS"
    # 未注册 provider→MODEL_NOT_FOUND（registry 與 api_adapters 皆無）
    with pytest.raises(ProviderError) as exc2:
        executor(_job("x3", "no-such", "m"))
    assert exc2.value.code == "MODEL_NOT_FOUND"
    # api_adapters 解析（未授權→failed dict，非 raise）
    api = {"api-llm": ApiLlmAdapter(api_key=FAKE_KEY)}
    ex2 = build_gateway_executor(None, api_adapters=api)
    r2 = ex2(_job("x4", "api-llm", "gpt-x", prompt="hi"))
    assert r2["status"] == "failed"
    assert r2["error"]["code"] == "PAID_API_AUTHORIZATION_REQUIRED"
    assert r2["error"]["retryable"] is False


# ============================================================ (b) retry＋fallback

def test_retryable_failure_requeues_then_succeeds():
    transport = FakeTransport(raises=RuntimeError("boom-first"))
    reg = ProviderRegistry()
    reg.register(LMStudioAdapter(transport=transport))
    o = GenerationOrchestrator(executor=build_gateway_executor(reg), max_retries=3)
    o.enqueue(_job("r1", "lmstudio", "local-llm"))
    job = o.process_next()          # 第 1 次：transport 例外→LMSTUDIO_TRANSPORT_ERROR(retryable)→requeue
    assert job.status == JobStatus.QUEUED and job.retry_count == 1
    transport._raises = None        # 第 2 次成功
    transport._response = {"text": "second-ok"}
    job = o.process_next()
    assert job.status == JobStatus.SUCCEEDED and job.retry_count == 1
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


# ============================================================ (c) 雲端付費 API 硬門禁

def test_unauthorized_api_provider_fails_closed_without_key_leak():
    api = {"api-llm": ApiLlmAdapter(api_key=FAKE_KEY)}
    o = GenerationOrchestrator(executor=build_gateway_executor(
        None, api_adapters=api, authorized_providers=frozenset()))
    o.enqueue(_job("c1", "api-llm", "gpt-x", prompt="hello",
                   input_assets=[], parameters={}))
    job = o.process_next()
    assert job.status == JobStatus.FAILED
    assert job.error["code"] == "PAID_API_AUTHORIZATION_REQUIRED"
    assert job.error["retryable"] is False
    assert o.running_count() == 0
    # 無 api_key 明文洩漏（job／error／字串化皆不含）
    assert FAKE_KEY not in str(job) and FAKE_KEY not in str(job.error)
    # 已授權但 transport=None→仍 fail-closed TRANSPORT_NOT_CONFIGURED（絕不實連）
    o2 = GenerationOrchestrator(executor=build_gateway_executor(
        None, api_adapters=api, authorized_providers=frozenset({"api-llm"})))
    o2.enqueue(_job("c2", "api-llm", "gpt-x", prompt="hello"))
    job2 = o2.process_next()
    assert job2.status == JobStatus.FAILED
    assert job2.error["code"] == "TRANSPORT_NOT_CONFIGURED"
    assert FAKE_KEY not in str(job2)


def test_authorized_api_success_mapping_via_fake_transport():
    # 直接驗證 invoke 成功路徑（executor 契约 transport=None，故此处直接呼叫 adapter）
    class RecordingTransport:
        def __init__(self):
            self.calls = []

        def post(self, url, headers, body):
            self.calls.append({"url": url, "headers": headers, "body": body})
            return 200, {"text": "cloud-ok", "api_key": FAKE_KEY}

    ft = RecordingTransport()
    adapter = ApiLlmAdapter(api_key=FAKE_KEY)
    result = adapter.invoke({"prompt": "hi"}, authorized=True, transport=ft)
    assert ft.calls[0]["url"] == "/v1/llm"
    assert ft.calls[0]["headers"]["Authorization"] == "Bearer " + FAKE_KEY
    assert result["text"] == "cloud-ok" and result["cost"] is None
    assert result["api_key"] == "[REDACTED]" and FAKE_KEY not in str(result)


# ============================================================ (d) FeatureFlags fail-closed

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
    assert o.running_count() == 0                        # slot 已釋放
    assert o.pending_count() == 0


# ============================================================ (e) O1–O4 回归断言

def test_o1_queued_cancel_not_counted_as_unknown_cost():
    o = GenerationOrchestrator()
    o.enqueue(_job("q1", "p", "m"))
    assert o.cancel("q1") is True
    assert o.get_job("q1").status == JobStatus.CANCELLED
    stats = o.cost_stats()
    assert stats["unknown_cost_job_count"] == 0          # queued 取消不计
    assert stats["known_cost_total"] == 0.0


def test_o2_retry_requeue_resets_progress():
    def executor(job):
        job.set_progress(0.5)                            # 模拟执行中进度
        return {"status": "failed",
                "error": {"code": "RETRY_ME", "message": "x", "retryable": True}}

    o = GenerationOrchestrator(executor=executor)
    o.enqueue(_job("p1", "p", "m"))
    job = o.process_next()
    assert job.status == JobStatus.QUEUED and job.retry_count == 1
    assert job.progress == 0.0                           # retry 重启进度归零


def test_o3_executor_exception_converges_not_stuck_running():
    def always_raises(job):
        raise RuntimeError("executor-down")

    # max_retries=0→例外（retryable）直接 FAILED；running slot 释放
    o = GenerationOrchestrator(executor=always_raises, max_retries=0)
    o.enqueue(_job("e1", "p", "m"))
    job = o.process_next()
    assert job.status == JobStatus.FAILED
    assert job.error["code"] == "EXECUTOR_EXCEPTION" and job.error["retryable"] is True
    assert o.running_count() == 0
    # 預設 max_retries→例外走 requeue（不卡 RUNNING）
    o2 = GenerationOrchestrator(executor=always_raises)
    o2.enqueue(_job("e2", "p", "m"))
    job2 = o2.process_next()
    assert job2.status == JobStatus.QUEUED and job2.retry_count == 1
    assert o2.running_count() == 0


def test_o4_invalid_result_marks_failed_before_raise():
    o = GenerationOrchestrator(executor=lambda j: {"status": "bogus"})
    o.enqueue(_job("b1", "p", "m"))
    with pytest.raises(OrchestratorError) as exc:
        o.process_next()
    assert exc.value.code == "INVALID_RESULT"
    job = o.get_job("b1")
    assert job.status == JobStatus.FAILED                # 不再滞留 RUNNING
    assert job.error["code"] == "INVALID_RESULT" and job.error["retryable"] is False
    assert o.running_count() == 0
    assert o.cost_stats()["unknown_cost_job_count"] == 1  # 已执行且无 cost→诚实计入


# ============================================================ 雜項守衛

def test_api_provider_error_is_exception_type():
    assert issubclass(ApiProviderError, Exception)
    assert ApiLipSyncAdapter(api_key=FAKE_KEY).descriptor()["requires_paid_authorization"] is True
    assert ApiTtsAdapter(api_key=FAKE_KEY).id == "api-tts"
    assert ApiAsrAdapter(api_key=FAKE_KEY).id == "api-asr"