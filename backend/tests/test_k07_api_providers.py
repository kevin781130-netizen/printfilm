"""K07-B/FIX 測試｜雲端 API Provider Adapters（瘦身版：直接繼承 BaseProviderAdapter）。

覆蓋：註冊進 ProviderRegistry（與本機 adapter 同一套）、付费授权統一閘門
（registry.authorize／PAID_API_AUTHORIZATION_REQUIRED）、transport 注入闸、成功映射
（url/Bearer/body）、紅脫敏（key 不分大小寫＋sk- token）、transport 例外脱敏、
UPSTREAM_ERROR、MISSING_REQUEST_FIELD、EMPTY_OUTPUT fail-closed、能力詞彙統一
（CapabilityType）。**絕不實連外網／付費 API**（L5 GATED NOT RUN）。
"""
from __future__ import annotations

import pytest

import app.services.model_gateway as mg
from app.services.model_gateway import (
    ApiAsrAdapter,
    ApiLipSyncAdapter,
    ApiLlmAdapter,
    ApiProviderAdapter,
    ApiTtsAdapter,
    BaseProviderAdapter,
    CapabilityType,
    ProviderError,
    ProviderRegistry,
    redact_secrets,
)
from app.services.model_gateway import api_providers as ap

KEY = "test-key-12345"  # 測試用假 key（非真實憑證）

ADAPTER_CASES = [
    (ApiLlmAdapter, "api-llm", "llm", "/v1/llm", {"prompt": "x"}, CapabilityType.LLM),
    (ApiTtsAdapter, "api-tts", "tts", "/v1/tts", {"text": "x"}, CapabilityType.TTS),
    (ApiAsrAdapter, "api-asr", "asr", "/v1/asr", {"audio": "x"}, CapabilityType.ASR),
    (ApiLipSyncAdapter, "api-lip-sync", "lip_sync", "/v1/lip-sync",
     {"audio": "x", "text": "y"}, CapabilityType.LIP_SYNC),
]


class FakePostTransport:
    """測試用 transport（post 契約）：記錄 call 並回 responder 的 (status, payload)。絕不實連。"""

    def __init__(self, responder=None):
        self.calls = []
        self._responder = responder or (lambda url, headers, body: (200, {"ok": True}))

    def post(self, url, headers, body):
        self.calls.append({"url": url, "headers": headers, "body": body})
        return self._responder(url, headers, body)


# ============================================================ 瘦身：單一架構

def test_adapters_inherit_base_and_register_in_registry():
    for cls, aid, _k, _e, _req, cap in ADAPTER_CASES:
        a = cls(api_key=KEY)
        assert isinstance(a, BaseProviderAdapter)          # 直接繼承（第二套平行架構已刪）
        assert a.name == aid and a.kind == _k
        d = a.descriptors()[0]
        assert d.provider == aid and d.model == "default"
        assert d.requires_paid_authorization is True       # ModelDescriptor 支援付費中繼
        assert d.capabilities == (cap,)                    # 能力詞彙統一為 CapabilityType
        reg = ProviderRegistry()
        reg.register(a)                                    # 同一 registry 註冊（不再 TypeError）
        assert reg.get_adapter(aid) is a


def test_api_provider_error_removed():
    assert not hasattr(ap, "ApiProviderError")             # 類別已刪（非向下相容保留）
    assert not hasattr(mg, "ApiProviderError")
    assert "ApiProviderError" not in mg.__all__


def test_api_key_validation():
    for cls, _a, _k, _e, _r, _c in ADAPTER_CASES:
        with pytest.raises(ValueError):
            cls(api_key="")
        with pytest.raises(ValueError):
            cls(api_key=None)


# ============================================================ B3：付費授權統一閘門

def test_paid_gate_enforced_by_dispatch():
    valid = {"api-llm": {"text": "t"}, "api-tts": {"audio": "a.wav"},
             "api-asr": {"cues": [{"x": 1}]}, "api-lip-sync": {"video": "v.mp4"}}
    for cls, aid, _k, _e, req, _c in ADAPTER_CASES:
        ft = FakePostTransport(responder=lambda u, h, b: (200, dict(valid[aid])))
        reg = ProviderRegistry()
        reg.register(cls(api_key=KEY, transport=ft))
        # 未授權→PAID_API_AUTHORIZATION_REQUIRED（即便 transport 已給；fail-closed、不實連）
        from app.services.model_gateway import GatewayRequest
        with pytest.raises(ProviderError) as exc:
            reg.dispatch(GatewayRequest(request_id="r1", capability=cls(api_key=KEY).capability,
                                        model="default", provider=aid, payload=req))
        assert exc.value.code == "PAID_API_AUTHORIZATION_REQUIRED"
        assert exc.value.retryable is False
        assert ft.calls == []                               # 未觸碰 transport
        # authorize 後即通（送到 transport 闸）
        reg.authorize(aid)
        assert aid in reg.authorized
        reg.dispatch(GatewayRequest(request_id="r2", capability=cls(api_key=KEY).capability,
                                    model="default", provider=aid, payload=req))
        assert len(ft.calls) == 1


def test_transport_not_configured_gate():
    from app.services.model_gateway import GatewayRequest
    reg = ProviderRegistry()
    a = ApiLlmAdapter(api_key=KEY)                          # 無 transport
    reg.register(a)
    reg.authorize("api-llm")
    with pytest.raises(ProviderError) as exc:
        reg.dispatch(GatewayRequest(request_id="r-x", capability="llm", model="default",
                                    provider="api-llm", payload={"prompt": "x"}))
    assert exc.value.code == "TRANSPORT_NOT_CONFIGURED"


# ============================================================ 成功映射＋脫敏

def test_success_mapping_per_adapter():
    from app.services.model_gateway import GatewayRequest
    payloads = {
        "api-llm": {"text": "ok"},
        "api-tts": {"audio": "a.wav"},
        "api-asr": {"cues": [{"start_ms": 0, "text": "hi"}]},
        "api-lip-sync": {"video": "v.mp4"},
    }
    for cls, aid, _k, endpoint, req, _c in ADAPTER_CASES:
        ft = FakePostTransport(responder=lambda u, h, b: (200, dict(payloads[aid])))
        reg = ProviderRegistry()
        reg.register(cls(api_key=KEY, transport=ft))
        reg.authorize(aid)
        resp = reg.dispatch(GatewayRequest(request_id="s-1", capability=cls(api_key=KEY).capability,
                                           model="default", provider=aid, payload=req))
        call = ft.calls[0]
        assert call["url"] == endpoint
        assert call["headers"]["Authorization"] == "Bearer " + KEY
        assert call["headers"]["Content-Type"] == "application/json"
        assert call["body"]["model"] == "default"
        assert resp.result["cost"] is None                  # 不編造定價
        assert resp.result["output_assets"]                 # B1：非空產出
        assert KEY not in str(resp.result)


def test_redaction_case_insensitive_and_sk_pattern():
    assert redact_secrets({"Authorization": "Bearer t"}, ("t",)) == {"Authorization": "[REDACTED]"}
    assert redact_secrets({"API_KEY": "s"}, ("s",)) == {"API_KEY": "[REDACTED]"}
    assert redact_secrets({"bearer": "b"}, ("b",)) == {"bearer": "[REDACTED]"}
    assert redact_secrets("token sk-abcd1234efgh tail", ()) == "token [REDACTED] tail"
    assert redact_secrets(("a",), ("s",)) == ("a",)         # tuple 保留
    assert redact_secrets({"inner": {"api_key": "s"}}, ("s",)) == {"inner": {"api_key": "[REDACTED]"}}
    assert redact_secrets(42, ("s",)) == 42


def test_transport_exception_redacted():
    from app.services.model_gateway import GatewayRequest
    boom = RuntimeError(f"auth failed with {KEY} sk-leak12345678")
    ft = FakePostTransport(responder=lambda u, h, b: (_ for _ in ()).throw(boom))
    reg = ProviderRegistry()
    reg.register(ApiLlmAdapter(api_key=KEY, transport=ft))
    reg.authorize("api-llm")
    with pytest.raises(ProviderError) as exc:
        reg.dispatch(GatewayRequest(request_id="e1", capability="llm", model="default",
                                    provider="api-llm", payload={"prompt": "x"}))
    assert exc.value.code == "API_TRANSPORT_ERROR"
    assert exc.value.retryable is True
    assert KEY not in str(exc.value) and "sk-leak12345678" not in str(exc.value)
    assert "[REDACTED]" in str(exc.value)


def test_upstream_error_redacted():
    from app.services.model_gateway import GatewayRequest
    ft = FakePostTransport(responder=lambda u, h, b: (500, {"error": f"boom {KEY}"}))
    reg = ProviderRegistry()
    reg.register(ApiTtsAdapter(api_key=KEY, transport=ft))
    reg.authorize("api-tts")
    with pytest.raises(ProviderError) as exc:
        reg.dispatch(GatewayRequest(request_id="e2", capability="tts", model="default",
                                    provider="api-tts", payload={"text": "x"}))
    assert exc.value.code == "UPSTREAM_ERROR"
    assert KEY not in str(exc.value)


def test_missing_required_field():
    from app.services.model_gateway import GatewayRequest
    for cls, aid, _k, _e, _req, _c in ADAPTER_CASES:
        reg = ProviderRegistry()
        reg.register(cls(api_key=KEY, transport=FakePostTransport()))
        reg.authorize(aid)
        with pytest.raises(ProviderError) as exc:
            reg.dispatch(GatewayRequest(request_id="m-1", capability=cls(api_key=KEY).capability,
                                        model="default", provider=aid, payload={}))
        assert exc.value.code == "MISSING_REQUEST_FIELD"


def test_empty_output_fail_closed():
    from app.services.model_gateway import GatewayRequest
    ft = FakePostTransport(responder=lambda u, h, b: (200, {"ok": True}))  # 無 text/audio/cues
    reg = ProviderRegistry()
    reg.register(ApiLlmAdapter(api_key=KEY, transport=ft))
    reg.authorize("api-llm")
    with pytest.raises(ProviderError) as exc:
        reg.dispatch(GatewayRequest(request_id="eo-1", capability="llm", model="default",
                                    provider="api-llm", payload={"prompt": "x"}))
    assert exc.value.code == "EMPTY_OUTPUT"
    assert exc.value.retryable is False