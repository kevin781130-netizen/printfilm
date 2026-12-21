"""K07-B｜雲端 API Provider Adapters（K07-FIX-SLIM 瘦身版）。

直接繼承 ``BaseProviderAdapter``、沿用 ``ModelDescriptor``／``CapabilityType``／
``ProviderError``——與本機 adapter 同一套註冊／dispatch／FeatureFlags／付費授權閘門
（第二套平行架構已刪除：``ApiProviderError``、``descriptor()`` dict 契約、``invoke``
雙軌皆不復存在）。四個雲端 adapter 以 ``registry.register()`` 註冊；能力詞彙統一為
``CapabilityType``（llm／tts／asr／lip_sync）。

硬門禁（fail-closed，如實）：
1. 付費 API 須用戶核准：**統一由 ``ProviderRegistry.dispatch`` 強制**
   （descriptor.requires_paid_authorization=True 且未 ``registry.authorize`` →
   ``PAID_API_AUTHORIZATION_REQUIRED``，retryable=False）。
2. transport 必須注入：未設定 → ``TRANSPORT_NOT_CONFIGURED``；**絕不實連外網**
   （L1–L4 純 CPU＋FakeTransport；L5 付費 API 實連 GATED NOT RUN）。
3. 敏感資訊紅脫敏：``redact_secrets``（key 比對不分大小寫＋sk- token 模式）；
   upstream 錯誤、transport 例外訊息與回應 payload 皆經脫敏；不編造定價（cost 缺→None）。

Transport protocol（注入式）：``transport.post(url, headers, body) -> (status, payload)``。
零新增第三方依賴（純 stdlib）。
"""
from __future__ import annotations

from typing import Any, Mapping, Optional

from app.services.model_gateway.base import (
    REDACTED,
    SENSITIVE_KEYS,
    BaseProviderAdapter,
    CapabilityType,
    GatewayRequest,
    GatewayResponse,
    ModelDescriptor,
    ProviderError,
    redact_secrets,
)


class ApiProviderAdapter(BaseProviderAdapter):
    """雲端 API adapter 基類（硬門禁＋request 映射＋transport protocol＋紅脫敏）。

    子类实作：``name``／``capability``（CapabilityType）／``endpoint``／
    ``request_fields``／``required_fields``／``_extract_assets``。
    ``model`` 为注册模型名（预设 "default"；job.model 须与之相符方可 resolve）。
    """

    kind = ""
    capability: CapabilityType = None  # type: ignore[assignment]
    endpoint = ""
    request_fields: Mapping[str, str] = {}
    required_fields: tuple = ()

    def __init__(self, *, api_key: str, transport: Optional[Any] = None,
                 model: str = "", model_version: str = "") -> None:
        if not isinstance(api_key, str) or not api_key.strip():
            raise ValueError("api_key 必須是非空字串")
        super().__init__(transport=transport)
        self._api_key = api_key
        self._model = model
        self._model_version = model_version

    @property
    def api_key(self) -> str:
        return self._api_key

    def descriptors(self):
        return (ModelDescriptor(
            provider=self.name, model=self._model or "default",
            model_version=self._model_version, capabilities=(self.capability,),
            requires_gpu=False, estimated_vram_mb=0,
            requires_paid_authorization=True, pricing_known=False),)

    def _redact(self, text: Any) -> str:
        return redact_secrets(str(text), (self._api_key,))

    def _extract_assets(self, payload: Mapping[str, Any]):
        """子类钩子：payload → output_assets 清單（空清單＝fail-closed）。"""
        raise NotImplementedError

    def execute(self, request: GatewayRequest) -> GatewayResponse:
        self._require_capability(request)
        transport = self._require_transport()
        missing = [f for f in self.required_fields if f not in request.payload]
        if missing:
            raise ProviderError("MISSING_REQUEST_FIELD",
                                f"{self.name} 缺必填欄位：{', '.join(missing)}",
                                provider=self.name, capability=request.capability.value)
        body = {}
        for req_key, body_key in self.request_fields.items():
            if req_key in request.payload:
                body[body_key] = request.payload[req_key]
        body.setdefault("model", self._model or "default")
        headers = {"Content-Type": "application/json",
                   "Authorization": "Bearer " + self._api_key}
        # K07-FIX B6：transport 例外訊息先紅脫敏再包成 ProviderError（不含 api_key 明文）。
        try:
            status, payload = transport.post(url=self.endpoint, headers=headers, body=body)
        except ProviderError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ProviderError("API_TRANSPORT_ERROR", self._redact(exc), retryable=True,
                                provider=self.name, capability=request.capability.value) from exc
        try:
            ok = 200 <= int(status) < 300
        except (TypeError, ValueError):
            ok = False
        if not ok:
            raise ProviderError("UPSTREAM_ERROR",
                                self._redact(f"upstream status {status}"),
                                provider=self.name, capability=request.capability.value)
        payload = redact_secrets(payload, (self._api_key,))
        if isinstance(payload, dict):
            payload.setdefault("cost", None)  # 不編造定價
        assets = self._extract_assets(payload if isinstance(payload, dict) else {})
        if not assets:
            # K07-FIX B2：成功狀態卻無有效產出 → fail-closed（不得標 succeeded）。
            raise ProviderError("EMPTY_OUTPUT",
                                f"{self.name} 回應無有效產出資產（fail-closed）",
                                retryable=False, provider=self.name,
                                capability=request.capability.value)
        result = dict(payload)
        result["output_assets"] = list(assets)
        return GatewayResponse(
            request_id=request.request_id, provider=self.name, model=request.model,
            capability=request.capability, result=result,
            metadata={"endpoint": self.endpoint, "requires_paid_authorization": True})


class ApiLlmAdapter(ApiProviderAdapter):
    name = "api-llm"
    kind = "llm"
    capability = CapabilityType.LLM
    endpoint = "/v1/llm"
    request_fields = {"prompt": "prompt", "model": "model",
                      "max_tokens": "max_tokens", "temperature": "temperature",
                      "system": "system"}
    required_fields = ("prompt",)

    def _extract_assets(self, payload):
        text = payload.get("text", payload.get("content", ""))
        if not isinstance(text, str) or not text.strip():
            return []
        return [{"kind": "text", "text": text}]


class ApiTtsAdapter(ApiProviderAdapter):
    name = "api-tts"
    kind = "tts"
    capability = CapabilityType.TTS
    endpoint = "/v1/tts"
    request_fields = {"text": "text", "model": "model", "voice": "voice"}
    required_fields = ("text",)

    def _extract_assets(self, payload):
        audio = payload.get("audio", "")
        if not isinstance(audio, str) or not audio.strip():
            return []
        return [{"kind": "audio", "path": audio}]


class ApiAsrAdapter(ApiProviderAdapter):
    name = "api-asr"
    kind = "asr"
    capability = CapabilityType.ASR
    endpoint = "/v1/asr"
    request_fields = {"audio": "audio", "model": "model", "language": "language"}
    required_fields = ("audio",)

    def _extract_assets(self, payload):
        cues = payload.get("cues", payload.get("segments"))
        if not isinstance(cues, list) or not cues:
            return []
        return [{"kind": "cues", "cues": cues}]


class ApiLipSyncAdapter(ApiProviderAdapter):
    name = "api-lip-sync"
    kind = "lip_sync"
    capability = CapabilityType.LIP_SYNC
    endpoint = "/v1/lip-sync"
    request_fields = {"audio": "audio", "text": "text", "model": "model"}
    required_fields = ("audio", "text")

    def _extract_assets(self, payload):
        video = payload.get("video", payload.get("output", ""))
        if not isinstance(video, str) or not video.strip():
            return []
        return [{"kind": "video", "path": video}]


__all__ = [
    "SENSITIVE_KEYS",
    "REDACTED",
    "redact_secrets",
    "ApiProviderAdapter",
    "ApiLlmAdapter",
    "ApiTtsAdapter",
    "ApiAsrAdapter",
    "ApiLipSyncAdapter",
]