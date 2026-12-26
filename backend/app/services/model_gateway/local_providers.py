"""K07-A｜本機 Provider Adapters：LMStudio(LLM)／ComfyUI(T2I/I2I/T2V/I2V)／LocalTtsAsr(TTS/ASR)。

硬边界（工單）：transport／handler 必須注入——未設定一律 fail-closed
``TRANSPORT_NOT_CONFIGURED``；**絕不實連 localhost／外網、絕不啟動真 GPU／LM Studio／ComfyUI**。
測試以 FakeTransport（純 CPU L1–L4；L5 實機 ``GATED NOT RUN``）。

與既有模块唯讀對齊（未修改、未重複開發、runtime 不 import——避免耦合既有 subprocess 路徑）：
- ``h3_comfy_executor.H3ComfyExecutor``：POST ``{base_url}/prompt`` ``{"prompt": workflow,
  "client_id": ...}`` → 回應承載 ``prompt_id``；單卡互斥走 ``video_gate.slot``。
  ComfyUIAdapter 僅保留互通欄位（base_url／endpoint／client_id 前綴／gate 名），
  生產 GPU 派發仍由 H3ComfyExecutor 執行（K07 不重寫 executor）。
- ``video_gate.video_gate``：單卡嚴格互斥（max_concurrency=1）。ComfyUI／LocalTtsAsr
  descriptor ``requires_gpu=True``；K07 routing 層**不搶 slot**（實際執行由 executor／
  TTS adapter 於派發時取得）——如實。
- ``local_tts_asr``：``LocalTtsAdapter.submit``（``validate_tts_item`` 契約：text／voice_id／
  lang／speed）與 ``LocalAsrAdapter.transcribe(src, out, lang)``。LocalTtsAsrAdapter 為薄層：
  可注入 tts_handler／asr_handler（生產綁定上述契約）；**K07 不重做混音／字幕時序**。
"""
from __future__ import annotations

from typing import Any, Callable, Dict, Mapping, Optional

from app.services.model_gateway.base import (
    BaseProviderAdapter,
    CapabilityType,
    GatewayRequest,
    GatewayResponse,
    ModelDescriptor,
    ProviderError,
    redact_secrets,
)


def _unwrap_transport_result(raw: Any, *, provider: str, code_prefix: str) -> Dict[str, Any]:
    """transport 回傳映射（三 adapter 共用）：非 dict 拒；error 欄位→ProviderError。"""
    if not isinstance(raw, dict):
        raise ProviderError(f"{code_prefix}_BAD_RESPONSE",
                            f"transport 回傳非 dict（得到 {type(raw).__name__}）",
                            provider=provider)
    if raw.get("error"):
        raise ProviderError(f"{code_prefix}_PROVIDER_ERROR", str(raw["error"]),
                            retryable=bool(raw.get("retryable", False)), provider=provider)
    return raw


class LMStudioAdapter(BaseProviderAdapter):
    """LM Studio 本機 LLM adapter（LLM）。

    transport callable 契約：``transport(url: str, payload: dict) -> dict``。
    未注入 transport → ``TRANSPORT_NOT_CONFIGURED``（**絕不實連 localhost:1234**）。
    """

    name = "lmstudio"
    DEFAULT_BASE_URL = "http://127.0.0.1:1234/v1"  # 互通欄位記錄；K07 絕不實連
    ENDPOINT = "/chat/completions"

    def __init__(self, *, transport: Optional[Callable[..., Any]] = None,
                 base_url: str = DEFAULT_BASE_URL, model: str = "local-llm",
                 model_version: str = "") -> None:
        super().__init__(transport=transport)
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._model_version = model_version

    def descriptors(self):
        return (ModelDescriptor(
            provider=self.name, model=self._model, model_version=self._model_version,
            capabilities=(CapabilityType.LLM,),
            requires_gpu=False, estimated_vram_mb=0,
            requires_paid_authorization=False, pricing_known=True,  # 本機＝無計價
        ),)

    def execute(self, request: GatewayRequest) -> GatewayResponse:
        self._require_capability(request)  # 僅 LLM
        transport = self._require_transport()
        url = self._base_url + self.ENDPOINT
        # K07-FIX B2：OpenAI chat 格式 messages；未帶 messages 時由 prompt 構成（空→fail-closed）。
        messages = request.payload.get("messages")
        if not isinstance(messages, list) or not messages:
            prompt = request.payload.get("prompt", "")
            if not isinstance(prompt, str) or not prompt.strip():
                raise ProviderError("EMPTY_PROMPT",
                                    "LM Studio 請求需 messages 或非空 prompt（fail-closed）",
                                    retryable=False, provider=self.name,
                                    capability=request.capability.value)
            messages = [{"role": "user", "content": prompt}]
        payload = {"model": request.model, "messages": list(messages)}
        try:
            raw = transport(url, payload)
        except ProviderError:
            raise
        except Exception as exc:  # noqa: BLE001
            # K07-FIX B6：例外訊息先紅脫敏再包 ProviderError。
            raise ProviderError("LMSTUDIO_TRANSPORT_ERROR", redact_secrets(str(exc), ()),
                                retryable=True, provider=self.name,
                                capability=request.capability.value) from exc
        raw = _unwrap_transport_result(raw, provider=self.name, code_prefix="LMSTUDIO")
        # K07-FIX B2：解析 choices[0].message.content；空字串或缺少有效文字→fail-closed。
        try:
            text = raw["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            text = None
        if not isinstance(text, str) or not text.strip():
            raise ProviderError("EMPTY_RESPONSE",
                                "LM Studio 回應無有效文字（choices[0].message.content 缺少或為空；fail-closed）",
                                retryable=False, provider=self.name,
                                capability=request.capability.value)
        return GatewayResponse(
            request_id=request.request_id, provider=self.name, model=request.model,
            capability=request.capability,
            result={"text": text, "raw": raw,
                    "output_assets": [{"kind": "text", "text": text}]},
            metadata={"endpoint": self.ENDPOINT})


class ComfyUIAdapter(BaseProviderAdapter):
    """ComfyUI 視覺生成 adapter（T2I／I2I／T2V／I2V）。``requires_gpu=True``。

    互通欄位（與 ``h3_comfy_executor`` 同源，K07 不重寫 executor）：
    ``base_url`` 預設 ``http://127.0.0.1:8188``、endpoint ``/prompt``、POST 形
    ``{"prompt": workflow, "client_id": "<prefix>-<request_id>"}``、回應 ``prompt_id``；
    單卡互斥由 ``video_gate``（``GATE_NAME``）於生產派發時仲裁——K07 routing 層不搶 slot。
    transport 未注入 → ``TRANSPORT_NOT_CONFIGURED``（**絕不實連**）。
    """

    name = "comfyui"
    DEFAULT_BASE_URL = "http://127.0.0.1:8188"  # 與 h3_comfy_executor 預設同源
    ENDPOINT = "/prompt"
    GATE_NAME = "video_gate"
    CLIENT_ID_PREFIX = "k07-comfy"

    def __init__(self, *, transport: Optional[Callable[..., Any]] = None,
                 base_url: str = DEFAULT_BASE_URL, model: str = "h3-local",
                 model_version: str = "") -> None:
        super().__init__(transport=transport)
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._model_version = model_version

    def descriptors(self):
        return (ModelDescriptor(
            provider=self.name, model=self._model, model_version=self._model_version,
            capabilities=(CapabilityType.T2I, CapabilityType.I2I,
                          CapabilityType.T2V, CapabilityType.I2V),
            requires_gpu=True, estimated_vram_mb=24000,
            requires_paid_authorization=False, pricing_known=True,  # 本機＝無計價
        ),)

    def execute(self, request: GatewayRequest) -> GatewayResponse:
        self._require_capability(request)  # T2I/I2I/T2V/I2V 之一
        transport = self._require_transport()
        url = self._base_url + self.ENDPOINT
        workflow = request.payload.get("workflow", request.payload)
        payload = {"prompt": dict(workflow) if isinstance(workflow, Mapping) else workflow,
                   "client_id": f"{self.CLIENT_ID_PREFIX}-{request.request_id}"}
        try:
            raw = transport(url, payload)
        except ProviderError:
            raise
        except Exception as exc:  # noqa: BLE001
            # K07-FIX B6：例外訊息先紅脫敏再包 ProviderError。
            raise ProviderError("COMFYUI_TRANSPORT_ERROR", redact_secrets(str(exc), ()),
                                retryable=True, provider=self.name,
                                capability=request.capability.value) from exc
        raw = _unwrap_transport_result(raw, provider=self.name, code_prefix="COMFYUI")
        # K07-FIX B2：{} 或空回應→fail-closed。
        if not raw:
            raise ProviderError("EMPTY_RESPONSE", "ComfyUI 回應為空（fail-closed）",
                                retryable=False, provider=self.name,
                                capability=request.capability.value)
        # K07-FIX B2：只回 prompt_id＝已送出非完成→INCOMPLETE_OUTPUT（不得標 succeeded）。
        assets = raw.get("output_assets") or raw.get("assets")
        if not isinstance(assets, list) or not assets:
            raise ProviderError("INCOMPLETE_OUTPUT",
                                "ComfyUI 只回 prompt_id（已送出）而無最終產出資產；不得標 succeeded",
                                retryable=False, provider=self.name,
                                capability=request.capability.value)
        # K07-FINAL-2FIX：每個產出資產必須是非空字串或含有效非空內容的 dict——
        # [""]／[None]／全空資產清單→EMPTY_OUTPUT（fail-closed）。
        for a in assets:
            if isinstance(a, str):
                if not a.strip():
                    raise ProviderError("EMPTY_OUTPUT", "ComfyUI 資產含空字串（fail-closed）",
                                        retryable=False, provider=self.name,
                                        capability=request.capability.value)
            elif isinstance(a, dict):
                if not a:
                    raise ProviderError("EMPTY_OUTPUT", "ComfyUI 資產含空物件（fail-closed）",
                                        retryable=False, provider=self.name,
                                        capability=request.capability.value)
            else:
                raise ProviderError("EMPTY_OUTPUT",
                                    f"ComfyUI 資產型別非法（{type(a).__name__}；需非空字串或非空物件；fail-closed）",
                                    retryable=False, provider=self.name,
                                    capability=request.capability.value)
        return GatewayResponse(
            request_id=request.request_id, provider=self.name, model=request.model,
            capability=request.capability,
            result={"prompt_id": raw.get("prompt_id", ""), "raw": raw,
                    "output_assets": list(assets)},
            metadata={"endpoint": self.ENDPOINT, "gate": self.GATE_NAME,
                      "requires_gpu": True})


class LocalTtsAsrAdapter(BaseProviderAdapter):
    """本機 TTS／ASR 薄層 adapter。契約對齊 ``local_tts_asr``（唯讀、runtime 不 import）：

    - TTS payload：``validate_tts_item`` 相容項（text／voice_id／lang／speed）；
      生產綁定 ``LocalTtsAdapter.submit``；K07 注入 ``tts_handler(payload)->dict``。
    - ASR payload：``src``／``out``／``lang``（``LocalAsrAdapter.transcribe`` 形）；
      生產綁定該契約；K07 注入 ``asr_handler(payload)->dict``。
    - handler 未注入 → ``TRANSPORT_NOT_CONFIGURED``（fail-closed；**絕不實啟 subprocess**）。
    - ``requires_gpu=True``（video_gate docstring：IndexTTS／Whisper 均單卡互斥）；
      K07 routing 層不搶 slot。K07 不重做混音／字幕時序。
    """

    name = "local_tts_asr"
    GATE_NAME = "video_gate"

    def __init__(self, *, tts_handler: Optional[Callable[..., Any]] = None,
                 asr_handler: Optional[Callable[..., Any]] = None,
                 model: str = "local-tts-asr", model_version: str = "") -> None:
        super().__init__(transport=None)  # 本 adapter 以 handler 替代 transport（語意同）
        self._tts_handler = tts_handler
        self._asr_handler = asr_handler
        self._model = model
        self._model_version = model_version

    def descriptors(self):
        return (ModelDescriptor(
            provider=self.name, model=self._model, model_version=self._model_version,
            capabilities=(CapabilityType.TTS, CapabilityType.ASR),
            requires_gpu=True, estimated_vram_mb=8000,
            requires_paid_authorization=False, pricing_known=True,
        ),)

    def execute(self, request: GatewayRequest) -> GatewayResponse:
        self._require_capability(request)  # TTS／ASR
        if request.capability == CapabilityType.TTS:
            if self._tts_handler is None:
                raise ProviderError(
                    "TRANSPORT_NOT_CONFIGURED",
                    "TTS handler 未設定（生產綁定 local_tts_asr.LocalTtsAdapter.submit 契約）",
                    provider=self.name, capability="tts")
            raw = self._invoke(self._tts_handler, request, "TTS")
            # K07-FINAL-2FIX：產出實質非空檢查——{}／空字串／非物件→EMPTY_OUTPUT（fail-closed）。
            if not isinstance(raw, dict) or not raw:
                raise ProviderError("EMPTY_OUTPUT",
                                    "TTS handler 回傳空或非物件回應（{} 或非法型別；fail-closed）",
                                    retryable=False, provider=self.name, capability="tts")
            raw = _unwrap_transport_result(raw, provider=self.name, code_prefix="LOCAL_TTS_ASR")
            # 實質音檔路徑：讀 audio 與 out 鍵（對齊真實 local_tts_asr 慣例）；
            # 空字串／缺少／{"status":"queued"} 等非產出→EMPTY_OUTPUT。
            audio = raw.get("audio")
            if not (isinstance(audio, str) and audio.strip()):
                audio = raw.get("out")
            if not (isinstance(audio, str) and audio.strip()):
                raise ProviderError("EMPTY_OUTPUT",
                                    "TTS handler 未取得有效音檔路徑（audio／out 鍵；"
                                    "如 {\"status\":\"queued\"} 不屬產出；fail-closed）",
                                    retryable=False, provider=self.name, capability="tts")
            return GatewayResponse(
                request_id=request.request_id, provider=self.name, model=request.model,
                capability=request.capability,
                result={"audio": audio, "raw": raw,
                        "output_assets": [{"kind": "audio", "path": audio}]},
                metadata={"gate": self.GATE_NAME, "capability": "tts"})
        if self._asr_handler is None:
            raise ProviderError(
                "TRANSPORT_NOT_CONFIGURED",
                "ASR handler 未設定（生產綁定 local_tts_asr.LocalAsrAdapter.transcribe 契約）",
                provider=self.name, capability="asr")
        raw = self._invoke(self._asr_handler, request, "ASR")
        # K07-FINAL-2FIX：產出實質非空檢查——{}／空字串／非物件→EMPTY_OUTPUT。
        if not isinstance(raw, dict) or not raw:
            raise ProviderError("EMPTY_OUTPUT",
                                "ASR handler 回傳空或非物件回應（{} 或非法型別；fail-closed）",
                                retryable=False, provider=self.name, capability="asr")
        raw = _unwrap_transport_result(raw, provider=self.name, code_prefix="LOCAL_TTS_ASR")
        cues = raw.get("cues", raw.get("segments"))
        # 非空 cues 清單（且內容非空）——[] 或缺 cues→EMPTY_OUTPUT。
        if not isinstance(cues, list) or not cues:
            raise ProviderError("EMPTY_OUTPUT",
                                "ASR handler 未取得有效 cues（缺 cues 或空清單；fail-closed）",
                                retryable=False, provider=self.name, capability="asr")
        for c in cues:
            if isinstance(c, dict):
                if not c:
                    raise ProviderError("EMPTY_OUTPUT", "ASR cues 含空項目（fail-closed）",
                                        retryable=False, provider=self.name, capability="asr")
            elif isinstance(c, str):
                if not c.strip():
                    raise ProviderError("EMPTY_OUTPUT", "ASR cues 含空字串（fail-closed）",
                                        retryable=False, provider=self.name, capability="asr")
            else:
                raise ProviderError("EMPTY_OUTPUT",
                                    f"ASR cues 含非法項目（{type(c).__name__}；fail-closed）",
                                    retryable=False, provider=self.name, capability="asr")
        return GatewayResponse(
            request_id=request.request_id, provider=self.name, model=request.model,
            capability=request.capability,
            result={"cues": cues, "raw": raw,
                    "output_assets": [{"kind": "cues", "cues": cues}]},
            metadata={"gate": self.GATE_NAME, "capability": "asr"})

    def _invoke(self, handler: Callable[..., Any], request: GatewayRequest, label: str) -> Dict[str, Any]:
        try:
            raw = handler(dict(request.payload))
        except ProviderError:
            raise
        except Exception as exc:  # noqa: BLE001
            # K07-FIX B6：例外訊息先紅脫敏再包 ProviderError。
            raise ProviderError(f"LOCAL_TTS_ASR_{label}_ERROR", redact_secrets(str(exc), ()),
                                retryable=False, provider=self.name,
                                capability=request.capability.value) from exc
        # K07-FINAL-2FIX：空／型別檢查與 _unwrap 移至各 capability 分支
        # （空字串／{} 需映射 EMPTY_OUTPUT，而非 BAD_RESPONSE）。
        return raw


__all__ = ["LMStudioAdapter", "ComfyUIAdapter", "LocalTtsAsrAdapter"]