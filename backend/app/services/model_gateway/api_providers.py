"""K07-B｜雲端 API Provider Adapters（api_providers）與 gateway 硬門禁。

Scope（工單 FILMPRINT-K07-B-API-PROVIDERS-AND-SPECS-R3）：本檔只做雲端 API provider
adapters（LLM／TTS／ASR／LipSync）＋紅脫敏＋付費 API 硬門禁；K07＝多 Provider
TTS/ASR adapter 與路由；**K07 不重做混音、時間軸時序或 K06 render queue**
（K06＝本機 local_tts_asr＋字幕同步與混音）。

硬門禁（fail-closed，如實）：
1. 付費 API 須用戶核准：``invoke`` 未帶 ``authorized=True`` → ``PAID_API_AUTHORIZATION_REQUIRED``。
2. transport 必須注入：``transport=None`` → ``TRANSPORT_NOT_CONFIGURED``；
   **絕不實連外網**（L1–L4 純 CPU＋FakeTransport；L5 付費 API 實連 GATED NOT RUN）。
3. 敏感資訊紅脫敏：``SENSITIVE_KEYS``／``REDACTED``／``redact_secrets``；
   upstream 錯誤訊息與回應 payload 皆經脫敏；不編造定價（無 cost 欄位→cost=None）。

零新增第三方依賴（純 stdlib）。base 重錨 f348d78e913ad95e9a4c1956d6fb28ce50d4559e。
"""
from __future__ import annotations

from typing import Any, Mapping, Optional, Sequence

SENSITIVE_KEYS = ("api_key", "authorization", "bearer")
REDACTED = "[REDACTED]"


def redact_secrets(value: Any, secrets: Any) -> Any:
    """遞迴紅脫敏：dict 敏感 key 值改 REDACTED；str 把 secrets 子字串改 REDACTED；
    list 逐項遞迴；其餘原樣。"""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if k in SENSITIVE_KEYS:
                out[k] = REDACTED
            else:
                out[k] = redact_secrets(v, secrets)
        return out
    if isinstance(value, list):
        return [redact_secrets(v, secrets) for v in value]
    if isinstance(value, str):
        s = value
        for sec in (secrets or ()):
            if isinstance(sec, str) and sec and sec in s:
                s = s.replace(sec, REDACTED)
        return s
    return value


class ApiProviderError(Exception):
    """API provider 操作失敗；``code`` 為穩定錯誤碼。"""

    def __init__(self, code, message=None):
        self.code = code
        super().__init__(message if message is not None else code)


class ApiProvider:
    """雲端 API provider 基類（硬門禁＋request 映射＋transport protocol＋紅脫敏）。"""

    id = ""
    kind = ""
    capabilities: Sequence[str] = ()
    endpoint = ""
    request_fields: Mapping[str, str] = {}
    required_fields: Sequence[str] = ()

    def __init__(self, api_key, model=None):
        if not isinstance(api_key, str) or not api_key.strip():
            raise ValueError("api_key 必須是非空字串")
        self.api_key = api_key
        self.model = model

    def descriptor(self):
        return {"id": self.id, "kind": self.kind, "model": self.model,
                "requires_paid_authorization": True,
                "capabilities": list(self.capabilities)}

    def _check_capability(self, request):
        if "capability" in request and request["capability"] not in self.capabilities:
            raise ApiProviderError(
                "CAPABILITY_NOT_SUPPORTED",
                f"{self.id} 不支援 capability {request['capability']!r}")

    def _finalize(self, payload):
        payload = redact_secrets(payload, (self.api_key,))
        if isinstance(payload, dict) and not any(
                k in payload for k in ("cost", "total_cost", "total_cost_usd", "cost_usd")):
            payload["cost"] = None  # 不編造定價
        return payload

    def invoke(self, request, *, authorized=False, transport=None):
        # ① 付費 API 用戶核准硬門禁
        if not authorized:
            raise ApiProviderError(
                "PAID_API_AUTHORIZATION_REQUIRED",
                f"{self.id} 為付費 API；須用戶核准（authorized=True）後才可呼叫")
        # ② transport 注入硬門禁（絕不實連）
        if transport is None:
            raise ApiProviderError(
                "TRANSPORT_NOT_CONFIGURED",
                f"{self.id} transport 未設定；拒绝实连（K07-B 硬边界）")
        # ③ capability 檢查
        self._check_capability(request)
        # ④ 必填欄位
        missing = [f for f in self.required_fields if f not in request]
        if missing:
            raise ApiProviderError(
                "MISSING_REQUEST_FIELD",
                f"{self.id} 缺必填欄位：{', '.join(missing)}")
        # ⑤ body 映射（request key → body key；缺 model 補 self.model or "default"）
        body = {}
        for req_key, body_key in self.request_fields.items():
            if req_key in request:
                body[body_key] = request[req_key]
        if "model" not in body:
            body["model"] = self.model or "default"
        headers = {"Content-Type": "application/json",
                   "Authorization": "Bearer " + self.api_key}
        status, payload = transport.post(url=self.endpoint, headers=headers, body=body)
        # ⑥ 非 2xx → UPSTREAM_ERROR（訊息已 redact）
        try:
            ok = 200 <= int(status) < 300
        except (TypeError, ValueError):
            ok = False
        if not ok:
            raise ApiProviderError(
                "UPSTREAM_ERROR",
                redact_secrets(f"upstream status {status}", (self.api_key,)))
        # ⑦ finalize（紅脫敏＋不編造定價）
        return self._finalize(payload)


class ApiLlmAdapter(ApiProvider):
    id = "api-llm"
    kind = "llm"
    capabilities = ("text_generation",)
    endpoint = "/v1/llm"
    request_fields = {"prompt": "prompt", "model": "model",
                      "max_tokens": "max_tokens", "temperature": "temperature",
                      "system": "system"}
    required_fields = ("prompt",)


class ApiTtsAdapter(ApiProvider):
    id = "api-tts"
    kind = "tts"
    capabilities = ("text_to_speech",)
    endpoint = "/v1/tts"
    request_fields = {"text": "text", "model": "model", "voice": "voice"}
    required_fields = ("text",)


class ApiAsrAdapter(ApiProvider):
    id = "api-asr"
    kind = "asr"
    capabilities = ("speech_to_text",)
    endpoint = "/v1/asr"
    request_fields = {"audio": "audio", "model": "model", "language": "language"}
    required_fields = ("audio",)


class ApiLipSyncAdapter(ApiProvider):
    id = "api-lip-sync"
    kind = "lip_sync"
    capabilities = ("lip_sync",)
    endpoint = "/v1/lip-sync"
    request_fields = {"audio": "audio", "text": "text"}
    required_fields = ("audio", "text")


__all__ = [
    "SENSITIVE_KEYS",
    "REDACTED",
    "ApiProviderError",
    "ApiProvider",
    "ApiLlmAdapter",
    "ApiTtsAdapter",
    "ApiAsrAdapter",
    "ApiLipSyncAdapter",
    "redact_secrets",
]