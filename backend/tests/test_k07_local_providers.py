"""K07-A 測試｜Model Gateway 契約＋本機 Provider Adapters（純 CPU、FakeTransport、零第三方）。

覆蓋（工單需求 3）：Registry 註冊與能力查詢／Feature Flag 關閉拒止／
LMStudio／ComfyUI／LocalTtsAsr 以 FakeTransport 成功呼叫與標準回應映射／
未設定 transport fail-closed／不支援 capability 拒止／retryable 錯誤透傳。
**絕不實連外網／localhost、絕不啟動真 GPU／LM Studio／ComfyUI**（L5 GATED NOT RUN）。
"""
from __future__ import annotations

import pytest

from app.services.model_gateway import (
    BaseProviderAdapter,
    CapabilityType,
    ComfyUIAdapter,
    FeatureFlags,
    GatewayRequest,
    GatewayResponse,
    LMStudioAdapter,
    LocalTtsAsrAdapter,
    ModelDescriptor,
    ProviderError,
    ProviderRegistry,
)


class FakeTransport:
    """測試用 transport：記錄呼叫、回預設回應或抛指定例外。**絕不實連。**"""

    def __init__(self, response=None, raises=None):
        self.calls = []
        # K07-FIX B2：ComfyUI 預設回應含最終產出資產（只回 prompt_id 會被 INCOMPLETE_OUTPUT 拒）。
        self._response = response if response is not None else {
            "text": "fake-ok", "prompt_id": "p-fake-1",
            "output_assets": [{"kind": "image", "path": "out-fake.png"}]}
        self._raises = raises

    def __call__(self, url, payload):
        self.calls.append((url, payload))
        if self._raises is not None:
            raise self._raises
        return dict(self._response)


def _registry(**overrides):
    reg = ProviderRegistry()
    lm = LMStudioAdapter(transport=overrides.get("lm_transport", FakeTransport()), **{k: v for k, v in overrides.items() if k == "lm_model"})
    comfy = ComfyUIAdapter(transport=overrides.get("comfy_transport", FakeTransport()))
    tts = LocalTtsAsrAdapter(
        tts_handler=overrides.get("tts_handler", lambda p: {"audio": "fake.wav", "items": p}),
        asr_handler=overrides.get("asr_handler", lambda p: {"cues": [{"start_ms": 0, "end_ms": 100, "text": "hi"}]}))
    for a in (lm, comfy, tts):
        reg.register(a)
    return reg, lm, comfy, tts


# ============================================================ 契約面

def test_capability_enum_exact_members():
    assert {c.value for c in CapabilityType} == {"t2i", "i2i", "t2v", "i2v", "llm", "tts", "asr", "lip_sync"}
    assert CapabilityType.coerce("T2V") == CapabilityType.T2V
    with pytest.raises(ValueError):
        CapabilityType.coerce("nope")


def test_model_descriptor_validation():
    with pytest.raises(ValueError):
        ModelDescriptor(provider="", model="m")
    with pytest.raises(ValueError):
        ModelDescriptor(provider="p", model="m", capabilities=())
    with pytest.raises(ValueError):
        ModelDescriptor(provider="p", model="m", capabilities=("llm",), estimated_vram_mb=-1)
    d = ModelDescriptor(provider="p", model="m", capabilities=("llm", "tts"))
    assert d.capabilities == (CapabilityType.LLM, CapabilityType.TTS)  # 去重＋標準順序


def test_gateway_request_validation_and_coercion():
    r = GatewayRequest(request_id="r1", capability="t2i", model="m")
    assert r.capability == CapabilityType.T2I
    with pytest.raises(ValueError):
        GatewayRequest(request_id="", capability="llm", model="m")
    with pytest.raises(ValueError):
        GatewayRequest(request_id="r1", capability="bogus", model="m")


# ============================================================ Registry

def test_registry_register_query_and_capability_filter():
    reg, lm, comfy, tts = _registry()
    assert reg.get_adapter("lmstudio") is lm
    assert reg.get_adapter("comfyui") is comfy
    assert reg.get_adapter("local_tts_asr") is tts
    assert reg.resolve("local-llm") is lm
    assert reg.resolve("h3-local", provider="comfyui") is comfy
    assert reg.providers_for_capability("t2v") == ("comfyui",)
    assert reg.providers_for_capability("llm") == ("lmstudio",)
    assert reg.providers_for_capability("tts") == ("local_tts_asr",)
    assert reg.providers_for_capability("lip_sync") == ()
    with pytest.raises(ProviderError) as exc:
        reg.resolve("no-such-model")
    assert exc.value.code == "MODEL_NOT_FOUND"


def test_registry_conflict_guards():
    reg, _, _, _ = _registry()
    with pytest.raises(ProviderError) as exc:
        reg.register(LMStudioAdapter(transport=FakeTransport()))
    assert exc.value.code == "PROVIDER_CONFLICT"
    with pytest.raises(TypeError):
        reg.register(object())


def test_feature_flag_disabled_fail_closed():
    reg, _, _, _ = _registry()
    reg.set_feature_flags(FeatureFlags.only(CapabilityType.LLM, CapabilityType.TTS, CapabilityType.ASR))
    with pytest.raises(ProviderError) as exc:
        reg.dispatch(GatewayRequest(request_id="r-t2v", capability="t2v", model="h3-local"))
    assert exc.value.code == "FEATURE_DISABLED"
    assert exc.value.retryable is False
    # 重新開啟後即通
    reg.set_feature_flags(FeatureFlags())
    resp = reg.dispatch(GatewayRequest(request_id="r-t2v2", capability="t2v", model="h3-local",
                                       payload={"workflow": {"1": {}}}))
    assert isinstance(resp, GatewayResponse) and resp.request_id == "r-t2v2"


# ============================================================ LMStudio

def test_lmstudio_fake_transport_success_mapping():
    # K07-FIX B2：OpenAI chat 格式——解析 choices[0].message.content。
    ft = FakeTransport(response={"choices": [{"message": {"role": "assistant", "content": "你好"}}]})
    reg, lm, _, _ = _registry(lm_transport=ft)
    resp = reg.dispatch(GatewayRequest(request_id="lm-1", capability="llm", model="local-llm",
                                       payload={"messages": [{"role": "user", "content": "hi"}]}))
    assert resp.request_id == "lm-1" and resp.provider == "lmstudio"
    assert resp.result["text"] == "你好"
    assert resp.result["output_assets"] == [{"kind": "text", "text": "你好"}]  # B1
    assert len(ft.calls) == 1
    url, payload = ft.calls[0]
    assert url == "http://127.0.0.1:1234/v1/chat/completions"  # 互通欄位記錄（未實連）
    assert payload["model"] == "local-llm" and payload["messages"][0]["content"] == "hi"


def test_lmstudio_prompt_converted_to_messages_and_empty_fail_closed():
    # B2：未帶 messages 時由 prompt 構成 [{"role":"user","content":prompt}]。
    ft = FakeTransport(response={"choices": [{"message": {"content": "ok"}}]})
    reg, _, _, _ = _registry(lm_transport=ft)
    reg.dispatch(GatewayRequest(request_id="lm-p", capability="llm", model="local-llm",
                                payload={"prompt": "hi"}))
    url, payload = ft.calls[0]
    assert payload["messages"] == [{"role": "user", "content": "hi"}]
    # 空 prompt 且無 messages → EMPTY_PROMPT（fail-closed）
    with pytest.raises(ProviderError) as exc:
        reg.dispatch(GatewayRequest(request_id="lm-e", capability="llm", model="local-llm",
                                    payload={}))
    assert exc.value.code == "EMPTY_PROMPT"
    # 回應 choices 空字串／缺少 → EMPTY_RESPONSE（不得標成功）
    ft2 = FakeTransport(response={"choices": [{"message": {"content": ""}}]})
    reg2, _, _, _ = _registry(lm_transport=ft2)
    with pytest.raises(ProviderError) as exc2:
        reg2.dispatch(GatewayRequest(request_id="lm-e2", capability="llm", model="local-llm",
                                     payload={"prompt": "hi"}))
    assert exc2.value.code == "EMPTY_RESPONSE"
    ft3 = FakeTransport(response={"text": "legacy-no-choices"})
    reg3, _, _, _ = _registry(lm_transport=ft3)
    with pytest.raises(ProviderError) as exc3:
        reg3.dispatch(GatewayRequest(request_id="lm-e3", capability="llm", model="local-llm",
                                     payload={"prompt": "hi"}))
    assert exc3.value.code == "EMPTY_RESPONSE"


def test_lmstudio_transport_not_configured_fail_closed():
    adapter = LMStudioAdapter()  # 無 transport
    reg = ProviderRegistry()
    reg.register(adapter)
    with pytest.raises(ProviderError) as exc:
        reg.dispatch(GatewayRequest(request_id="lm-x", capability="llm", model="local-llm"))
    assert exc.value.code == "TRANSPORT_NOT_CONFIGURED"
    assert exc.value.retryable is False


def test_lmstudio_unsupported_capability_rejected():
    reg, _, _, _ = _registry()
    with pytest.raises(ProviderError) as exc:
        reg.dispatch(GatewayRequest(request_id="lm-tts", capability="tts", model="local-llm"))
    assert exc.value.code == "CAPABILITY_UNSUPPORTED"


# ============================================================ ComfyUI

def test_comfyui_fake_transport_success_and_interop_fields():
    ft = FakeTransport(response={"prompt_id": "abc-123",
                                 "output_assets": [{"kind": "image", "path": "out-1.png"}]})
    reg, _, comfy, _ = _registry(comfy_transport=ft)
    d = comfy.descriptors()[0]
    assert d.requires_gpu is True and d.pricing_known is True  # 本機＝無計價（如實）
    resp = reg.dispatch(GatewayRequest(request_id="cf-1", capability="t2i", model="h3-local",
                                       payload={"workflow": {"1": {"class_type": "LoadImage"}}}))
    assert resp.result["prompt_id"] == "abc-123"
    assert resp.result["output_assets"] == [{"kind": "image", "path": "out-1.png"}]  # B1
    assert resp.metadata["gate"] == "video_gate" and resp.metadata["requires_gpu"] is True
    url, payload = ft.calls[0]
    assert url == "http://127.0.0.1:8188/prompt"  # 與 h3_comfy_executor 同源（未實連）
    assert payload["client_id"] == "k07-comfy-cf-1"
    assert payload["prompt"] == {"1": {"class_type": "LoadImage"}}


def test_comfyui_prompt_id_only_and_empty_fail_closed():
    # B2：只回 prompt_id（已送出）→ INCOMPLETE_OUTPUT（不得標 succeeded）。
    ft = FakeTransport(response={"prompt_id": "only-id"})
    reg, _, _, _ = _registry(comfy_transport=ft)
    with pytest.raises(ProviderError) as exc:
        reg.dispatch(GatewayRequest(request_id="cf-i", capability="t2i", model="h3-local",
                                    payload={"workflow": {"1": {}}}))
    assert exc.value.code == "INCOMPLETE_OUTPUT" and exc.value.retryable is False
    # B2：{} 或空回應 → EMPTY_RESPONSE。
    ft2 = FakeTransport(response={})
    reg2, _, _, _ = _registry(comfy_transport=ft2)
    with pytest.raises(ProviderError) as exc2:
        reg2.dispatch(GatewayRequest(request_id="cf-e", capability="t2i", model="h3-local",
                                     payload={"workflow": {"1": {}}}))
    assert exc2.value.code == "EMPTY_RESPONSE" and exc2.value.retryable is False


def test_comfyui_all_four_visual_capabilities():
    reg, _, _, _ = _registry()
    for cap in ("t2i", "i2i", "t2v", "i2v"):
        resp = reg.dispatch(GatewayRequest(request_id=f"cf-{cap}", capability=cap, model="h3-local",
                                           payload={"prompt": "x"}))
        assert resp.capability == CapabilityType(cap)
    with pytest.raises(ProviderError) as exc:
        reg.dispatch(GatewayRequest(request_id="cf-llm", capability="llm", model="h3-local"))
    assert exc.value.code == "CAPABILITY_UNSUPPORTED"


def test_comfyui_transport_not_configured():
    reg = ProviderRegistry()
    reg.register(ComfyUIAdapter())
    with pytest.raises(ProviderError) as exc:
        reg.dispatch(GatewayRequest(request_id="cf-x", capability="t2i", model="h3-local"))
    assert exc.value.code == "TRANSPORT_NOT_CONFIGURED"


# ============================================================ LocalTtsAsr

def test_local_tts_asr_handlers_and_contract_shape():
    reg, _, _, tts = _registry()
    d = tts.descriptors()[0]
    assert d.requires_gpu is True
    resp_tts = reg.dispatch(GatewayRequest(request_id="tts-1", capability="tts", model="local-tts-asr",
                                           payload={"text": "台詞", "voice_id": "v1", "lang": "zh", "speed": 1.0}))
    assert resp_tts.result["audio"] == "fake.wav"
    assert resp_tts.metadata["gate"] == "video_gate"
    resp_asr = reg.dispatch(GatewayRequest(request_id="asr-1", capability="asr", model="local-tts-asr",
                                           payload={"src": "a.wav", "out": "b.srt", "lang": "zh"}))
    assert resp_asr.result["cues"][0]["text"] == "hi"


def test_local_tts_asr_handlers_not_configured_fail_closed():
    reg = ProviderRegistry()
    reg.register(LocalTtsAsrAdapter())  # 無 handler
    for cap in ("tts", "asr"):
        with pytest.raises(ProviderError) as exc:
            reg.dispatch(GatewayRequest(request_id=f"t-{cap}", capability=cap, model="local-tts-asr"))
        assert exc.value.code == "TRANSPORT_NOT_CONFIGURED"
    with pytest.raises(ProviderError) as exc:
        reg.dispatch(GatewayRequest(request_id="t-llm", capability="llm", model="local-tts-asr"))
    assert exc.value.code == "CAPABILITY_UNSUPPORTED"


# ============================================================ K07-FINAL-2FIX：產出實質非空

def _tts_registry(tts_handler, asr_handler=None):
    reg = ProviderRegistry()
    reg.register(LocalTtsAsrAdapter(
        tts_handler=tts_handler,
        asr_handler=asr_handler or (lambda p: {"cues": [{"start_ms": 0, "text": "hi"}]})))
    return reg


def test_local_tts_empty_output_fail_closed():
    # {}／{"status":"queued"}／空字串／空 audio 路徑→EMPTY_OUTPUT（不得標成功）。
    for bad in ({}, {"status": "queued"}, "", {"audio": ""}, {"out": "  "}):
        reg = _tts_registry(lambda p, b=bad: b)
        with pytest.raises(ProviderError) as exc:
            reg.dispatch(GatewayRequest(request_id="tts-bad", capability="tts",
                                        model="local-tts-asr", payload={"text": "x"}))
        assert exc.value.code == "EMPTY_OUTPUT", f"bad={bad!r} 應 EMPTY_OUTPUT"
        assert exc.value.retryable is False


def test_local_tts_out_key_success():
    # {"out": "a.wav"} 正常成功（對齊真實 local_tts_asr 慣例：audio 與 out 鍵皆可）。
    reg = _tts_registry(lambda p: {"out": "a.wav"})
    resp = reg.dispatch(GatewayRequest(request_id="tts-out", capability="tts",
                                       model="local-tts-asr", payload={"text": "x"}))
    assert resp.result["audio"] == "a.wav"
    assert resp.result["output_assets"] == [{"kind": "audio", "path": "a.wav"}]


def test_local_asr_empty_cues_fail_closed():
    # 空 cues []／缺 cues／含空項目→EMPTY_OUTPUT。
    for bad in ({"cues": []}, {"segments": []}, {"status": "ok"}, {}):
        reg = _tts_registry(lambda p: {"audio": "a.wav"}, asr_handler=lambda p, b=bad: b)
        with pytest.raises(ProviderError) as exc:
            reg.dispatch(GatewayRequest(request_id="asr-empty", capability="asr",
                                        model="local-tts-asr", payload={"src": "a.wav"}))
        assert exc.value.code == "EMPTY_OUTPUT", f"bad={bad!r} 應 EMPTY_OUTPUT"


def test_comfyui_empty_assets_fail_closed():
    # [""]／[None]／空物件→EMPTY_OUTPUT（有資產清單但全空＝無實質產出）。
    for bad in ([""], [None], [{}]):
        ft = FakeTransport(response={"prompt_id": "p1", "output_assets": bad})
        reg, _, _, _ = _registry(comfy_transport=ft)
        with pytest.raises(ProviderError) as exc:
            reg.dispatch(GatewayRequest(request_id="cf-bad", capability="t2i", model="h3-local",
                                        payload={"workflow": {"1": {}}}))
        assert exc.value.code == "EMPTY_OUTPUT", f"bad={bad!r} 應 EMPTY_OUTPUT"


# ============================================================ retryable 透傳

def test_retryable_transport_error_passthrough():
    boom = RuntimeError("connection reset（Fake，未實連）")
    ft = FakeTransport(raises=boom)
    reg, _, _, _ = _registry(lm_transport=ft)
    with pytest.raises(ProviderError) as exc:
        reg.dispatch(GatewayRequest(request_id="lm-err", capability="llm", model="local-llm",
                                    payload={"prompt": "hi"}))
    err = exc.value
    assert err.code == "LMSTUDIO_TRANSPORT_ERROR"
    assert err.retryable is True, "transport 例外→retryable=True 透傳"
    assert isinstance(err.__cause__, RuntimeError)
    # error 欄位（provider 回錯誤）→ retryable 依 payload
    ft2 = FakeTransport(response={"error": "busy", "retryable": True})
    reg2, _, _, _ = _registry(lm_transport=ft2)
    with pytest.raises(ProviderError) as exc2:
        reg2.dispatch(GatewayRequest(request_id="lm-err2", capability="llm", model="local-llm",
                                     payload={"prompt": "hi"}))
    assert exc2.value.code == "LMSTUDIO_PROVIDER_ERROR" and exc2.value.retryable is True


def test_provider_error_fields():
    e = ProviderError("X_CODE", "msg", retryable=True, provider="p", capability="llm")
    assert e.code == "X_CODE" and e.retryable is True and e.provider == "p" and e.capability == "llm"
    assert "X_CODE" in str(e)