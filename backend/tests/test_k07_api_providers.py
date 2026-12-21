"""K07-B 測試｜雲端 API Provider Adapters（純 CPU、FakeTransport、零第三方）。

每個 adapter 覆蓋：descriptor／未授權拒止／transport 未設定拒止／成功映射
（url==endpoint、Authorization Bearer、body 依 request_fields）／敏感紅脫敏／
UPSTREAM_ERROR（訊息不含 key）／MISSING_REQUEST_FIELD／CAPABILITY_NOT_SUPPORTED／
cost=None（不編造定價）。**絕不實連外網／付費 API**（L5 GATED NOT RUN）。
"""
from __future__ import annotations

import pytest

from app.services.model_gateway.api_providers import (
    REDACTED,
    SENSITIVE_KEYS,
    ApiAsrAdapter,
    ApiLipSyncAdapter,
    ApiLlmAdapter,
    ApiProviderError,
    ApiTtsAdapter,
    redact_secrets,
)

KEY = "test-key-12345"  # 測試用假 key（非真實憑證）


class FakeTransport:
    """測試用 transport：post 記錄 call 並回 responder 的 (status, payload)。絕不實連。"""

    def __init__(self, responder=None):
        self.calls = []
        self._responder = responder or (lambda url, headers, body: (200, {"ok": True}))

    def post(self, url, headers, body):
        self.calls.append({"url": url, "headers": headers, "body": body})
        status, payload = self._responder(url, headers, body)
        return status, payload


# (adapter class, id, kind, endpoint, 合法 request, capability)
ADAPTER_CASES = [
    (ApiLlmAdapter, "api-llm", "llm", "/v1/llm", {"prompt": "x"}, "text_generation"),
    (ApiTtsAdapter, "api-tts", "tts", "/v1/tts", {"text": "x"}, "text_to_speech"),
    (ApiAsrAdapter, "api-asr", "asr", "/v1/asr", {"audio": "x"}, "speech_to_text"),
    (ApiLipSyncAdapter, "api-lip-sync", "lip_sync", "/v1/lip-sync",
     {"audio": "x", "text": "y"}, "lip_sync"),
]


def test_descriptor_per_adapter():
    for cls, aid, kind, _endpoint, _req, cap in ADAPTER_CASES:
        d = cls(api_key=KEY).descriptor()
        assert d["id"] == aid and d["kind"] == kind
        assert d["model"] is None
        assert d["requires_paid_authorization"] is True
        assert d["capabilities"] == [cap]


def test_api_key_validation():
    for cls, _a, _k, _e, _r, _c in ADAPTER_CASES:
        with pytest.raises(ValueError):
            cls(api_key="")
        with pytest.raises(ValueError):
            cls(api_key=None)


def test_paid_authorization_gate():
    for cls, _a, _k, _e, req, _c in ADAPTER_CASES:
        adapter = cls(api_key=KEY)
        with pytest.raises(ApiProviderError) as exc:
            adapter.invoke(req)  # 未 authorized
        assert exc.value.code == "PAID_API_AUTHORIZATION_REQUIRED"
        # 即便 transport 已給，未授權仍先拒（判定順序①）
        with pytest.raises(ApiProviderError) as exc2:
            adapter.invoke(req, authorized=False, transport=FakeTransport())
        assert exc2.value.code == "PAID_API_AUTHORIZATION_REQUIRED"


def test_transport_not_configured_gate():
    for cls, _a, _k, _e, req, _c in ADAPTER_CASES:
        adapter = cls(api_key=KEY)
        with pytest.raises(ApiProviderError) as exc:
            adapter.invoke(req, authorized=True, transport=None)
        assert exc.value.code == "TRANSPORT_NOT_CONFIGURED"


def test_success_mapping_per_adapter():
    for cls, _a, _k, endpoint, req, _c in ADAPTER_CASES:
        ft = FakeTransport(responder=lambda u, h, b: (200, {"text": "ok", "audio": "a.wav"}))
        adapter = cls(api_key=KEY)
        result = adapter.invoke(req, authorized=True, transport=ft)
        assert len(ft.calls) == 1
        call = ft.calls[0]
        assert call["url"] == endpoint
        assert call["headers"]["Authorization"] == "Bearer " + KEY
        assert call["headers"]["Content-Type"] == "application/json"
        # body 依 request_fields 映射＋缺 model 補 default
        for req_key, body_key in cls.request_fields.items():
            if req_key in req:
                assert call["body"][body_key] == req[req_key]
        assert call["body"]["model"] == "default"
        # cost 不編造
        assert result["cost"] is None
        assert "test-key-12345" not in str(result)


def test_llm_explicit_request_and_model():
    ft = FakeTransport(responder=lambda u, h, b: (200, {"text": "hi"}))
    adapter = ApiLlmAdapter(api_key=KEY, model="m-explicit")
    result = adapter.invoke({"prompt": "x", "model": "m", "max_tokens": 64,
                             "temperature": 0.7, "system": "s"},
                            authorized=True, transport=ft)
    body = ft.calls[0]["body"]
    assert body == {"prompt": "x", "model": "m", "max_tokens": 64,
                    "temperature": 0.7, "system": "s"}
    assert result["cost"] is None
    # 显式 model 的 adapter：request 無 model → body 補 self.model
    ft2 = FakeTransport(responder=lambda u, h, b: (200, {"ok": 1}))
    adapter.invoke({"prompt": "y"}, authorized=True, transport=ft2)
    assert ft2.calls[0]["body"]["model"] == "m-explicit"


def test_redaction_of_sensitive_keys_and_strings():
    ft = FakeTransport(responder=lambda u, h, b: (200, {
        "api_key": KEY, "authorization": "Bearer " + KEY, "bearer": KEY,
        "note": f"leaked {KEY} here", "text": "clean"}))
    adapter = ApiLlmAdapter(api_key=KEY)
    result = adapter.invoke({"prompt": "x"}, authorized=True, transport=ft)
    assert result["api_key"] == REDACTED
    assert result["authorization"] == REDACTED
    assert result["bearer"] == REDACTED
    assert KEY not in result["note"] and REDACTED in result["note"]
    assert KEY not in str(result)
    assert result["text"] == "clean"


def test_upstream_error_redacted():
    ft = FakeTransport(responder=lambda u, h, b: (500, {"error": f"boom {KEY}"}))
    adapter = ApiTtsAdapter(api_key=KEY)
    with pytest.raises(ApiProviderError) as exc:
        adapter.invoke({"text": "x"}, authorized=True, transport=ft)
    assert exc.value.code == "UPSTREAM_ERROR"
    assert KEY not in str(exc.value)


def test_missing_required_field():
    for cls, _a, _k, _e, _req, _c in ADAPTER_CASES:
        adapter = cls(api_key=KEY)
        with pytest.raises(ApiProviderError) as exc:
            adapter.invoke({}, authorized=True, transport=FakeTransport())
        assert exc.value.code == "MISSING_REQUEST_FIELD"


def test_capability_gate():
    adapter = ApiLlmAdapter(api_key=KEY)
    with pytest.raises(ApiProviderError) as exc:
        adapter.invoke({"prompt": "x", "capability": "text_to_speech"},
                       authorized=True, transport=FakeTransport())
    assert exc.value.code == "CAPABILITY_NOT_SUPPORTED"
    # 合法 capability 通過
    result = adapter.invoke({"prompt": "x", "capability": "text_generation"},
                            authorized=True, transport=FakeTransport())
    assert result is not None


def test_redact_secrets_unit():
    out = redact_secrets({"api_key": "s3cret", "x": ["a s3cret b", "c"], "n": 42}, ("s3cret",))
    assert out["api_key"] == REDACTED
    assert out["x"] == ["a [REDACTED] b", "c"]
    assert out["n"] == 42
    assert redact_secrets(42, ("s3cret",)) == 42
    assert set(SENSITIVE_KEYS) == {"api_key", "authorization", "bearer"}
    # 非 dict 非 str 非 list 原樣；dict 非敏感 key 遞迴
    assert redact_secrets(("a",), ("s3cret",)) == ("a",)
    assert redact_secrets({"inner": {"api_key": "s3cret"}}, ("s3cret",)) == \
        {"inner": {"api_key": REDACTED}}