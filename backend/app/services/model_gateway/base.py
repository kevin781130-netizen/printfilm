"""K07-A｜Model Gateway 基礎契約：能力列舉／Feature Flags／模型描述／請求回應／錯誤／註冊表。

工單 FILMPRINT-K07-A-LOCAL-PROVIDERS（R2/L2；純 Python 標準庫、零新第三方依賴）。
K07 只做 provider adapter／routing 契約與本機 provider 接線：
- **絕不發真實外網請求**：transport 必須注入；未設定一律 fail-closed `TRANSPORT_NOT_CONFIGURED`。
- **絕不啟動真 GPU／LM Studio／ComfyUI**：L1–L4 純 CPU＋FakeTransport；L5 實機 `GATED NOT RUN`。

與既有模块唯讀對齊（未修改、未重複開發）：video_gate（單卡互斥 slot 契約）、
h3_comfy_executor（`/prompt`＋`prompt_id` 互通欄位）、local_tts_asr（TTS/ASR 契約形）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Dict, FrozenSet, Iterable, Mapping, Optional, Tuple

# ---- 紅脫敏（K07-FIX B6：自 api_providers 移入；key 比對不分大小寫＋sk- token 模式）----
SENSITIVE_KEYS = ("api_key", "authorization", "bearer")
REDACTED = "[REDACTED]"
_SK_TOKEN_RE = re.compile(r"sk-[A-Za-z0-9_\-]{8,}")


def redact_secrets(value: Any, secrets: Any) -> Any:
    """遞迴紅脫敏：dict 敏感 key（**比對不分大小寫**：Authorization/API_KEY/Bearer…）值改
    REDACTED；dict 其餘 key 亦遞迴；str 把 secrets 子字串與 ``sk-`` 前綴 token 改 REDACTED；
    list/tuple/set/frozenset/bytes 逐項遞迴；其餘原樣。"""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if isinstance(k, str) and k.lower() in SENSITIVE_KEYS:
                out[k] = REDACTED
            else:
                out[redact_secrets(k, secrets) if isinstance(k, str) else k] = redact_secrets(v, secrets)
        return out
    if isinstance(value, tuple):
        return tuple(redact_secrets(v, secrets) for v in value)
    if isinstance(value, (list, set, frozenset)):
        red = [redact_secrets(v, secrets) for v in value]
        if isinstance(value, frozenset):
            return frozenset(red)
        if isinstance(value, set):
            return set(red)
        return red
    if isinstance(value, bytes):
        try:
            value = value.decode("utf-8")
        except UnicodeDecodeError:
            return value
    if isinstance(value, str):
        s = value
        for sec in (secrets or ()):
            if isinstance(sec, str) and sec and sec in s:
                s = s.replace(sec, REDACTED)
        return _SK_TOKEN_RE.sub(REDACTED, s)
    return value


class CapabilityType(str, Enum):
    """標準能力列舉（工單指定 8 值）。"""

    T2I = "t2i"
    I2I = "i2i"
    T2V = "t2v"
    I2V = "i2v"
    LLM = "llm"
    TTS = "tts"
    ASR = "asr"
    LIP_SYNC = "lip_sync"

    @classmethod
    def coerce(cls, value: Any) -> "CapabilityType":
        """接受 CapabilityType 或字串（大小寫不敏感）；非法值 raise ValueError。"""
        if isinstance(value, cls):
            return value
        try:
            return cls(str(value).lower())
        except ValueError:
            raise ValueError(f"unknown capability: {value!r}") from None


class ProviderError(Exception):
    """Provider／gateway 操作失敗；``code`` 為穩定錯誤碼，``retryable`` 標記可否重試。"""

    def __init__(self, code: str, message: str, *, retryable: bool = False,
                 provider: Optional[str] = None, capability: Optional[str] = None) -> None:
        self.code = code
        self.retryable = bool(retryable)
        self.provider = provider
        self.capability = capability
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True)
class FeatureFlags:
    """逐能力開關；關閉時 ``ProviderRegistry.dispatch`` fail-closed 拒止 ``FEATURE_DISABLED``。

    預設全開（表決關閉＝加入 ``disabled``）。K07 不做 per-user／per-tenant 授權——
    ``ModelDescriptor.requires_paid_authorization`` 僅為 routing metadata，強制屬后續切片（如實）。
    """

    disabled: FrozenSet[CapabilityType] = frozenset()

    def is_enabled(self, capability: CapabilityType) -> bool:
        return capability not in self.disabled

    @classmethod
    def only(cls, *capabilities: CapabilityType) -> "FeatureFlags":
        """Only the given capabilities are enabled; all others are disabled."""
        chosen = {CapabilityType.coerce(c) for c in capabilities}
        return cls(disabled=frozenset(set(CapabilityType) - chosen))


@dataclass(frozen=True)
class ModelDescriptor:
    """模型描述（provider／model／能力／GPU／VRAM／授權／計價 metadata）。"""

    provider: str
    model: str
    model_version: str = ""
    capabilities: Tuple[CapabilityType, ...] = ()
    requires_gpu: bool = False
    estimated_vram_mb: int = 0
    requires_paid_authorization: bool = False
    pricing_known: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.provider, str) or not self.provider.strip():
            raise ValueError("ModelDescriptor.provider 必須是非空字串")
        if not isinstance(self.model, str) or not self.model.strip():
            raise ValueError("ModelDescriptor.model 必須是非空字串")
        caps = tuple(CapabilityType.coerce(c) for c in (self.capabilities or ()))
        if not caps:
            raise ValueError(f"ModelDescriptor {self.provider}/{self.model} 必須宣告至少一個能力")
        order = list(CapabilityType)
        object.__setattr__(self, "capabilities",
                           tuple(sorted(set(caps), key=lambda c: order.index(c))))
        if self.estimated_vram_mb < 0:
            raise ValueError("ModelDescriptor.estimated_vram_mb 不可為負")


@dataclass(frozen=True)
class GatewayRequest:
    """閘道請求：request_id＋capability＋model（＋provider 可選）＋payload／options。"""

    request_id: str
    capability: CapabilityType
    model: str
    provider: Optional[str] = None
    payload: Mapping[str, Any] = field(default_factory=dict)
    options: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "capability", CapabilityType.coerce(self.capability))
        if not isinstance(self.request_id, str) or not self.request_id.strip():
            raise ValueError("GatewayRequest.request_id 必須是非空字串")
        if not isinstance(self.model, str) or not self.model.strip():
            raise ValueError("GatewayRequest.model 必須是非空字串")


@dataclass(frozen=True)
class GatewayResponse:
    """閘道回應：成功承載 result／metadata；失敗以 ProviderError 抛擲（不回填 response）。"""

    request_id: str
    provider: str
    model: str
    capability: CapabilityType
    result: Mapping[str, Any] = field(default_factory=dict)
    metadata: Mapping[str, Any] = field(default_factory=dict)


class BaseProviderAdapter:
    """Provider adapter 基類。子類實作 ``descriptors``／``execute``；守衛統一 fail-closed。"""

    name: str = ""

    def __init__(self, *, transport: Optional[Callable[..., Any]] = None) -> None:
        self._transport = transport

    @property
    def transport(self) -> Optional[Callable[..., Any]]:
        return self._transport

    # ---- 子類實作 ----
    def descriptors(self) -> Tuple[ModelDescriptor, ...]:
        raise NotImplementedError

    def execute(self, request: GatewayRequest) -> GatewayResponse:
        raise NotImplementedError

    # ---- 查詢 ----
    def supports(self, capability: Any) -> bool:
        cap = CapabilityType.coerce(capability)
        return any(cap in d.capabilities for d in self.descriptors())

    def descriptor_for(self, model: str) -> Optional[ModelDescriptor]:
        for d in self.descriptors():
            if d.model == model:
                return d
        return None

    # ---- 共用守衛（各 adapter 統一錯誤碼）----
    def _require_transport(self) -> Callable[..., Any]:
        if self._transport is None:
            raise ProviderError(
                "TRANSPORT_NOT_CONFIGURED",
                f"adapter {self.name!r} transport 未設定；拒绝实连（K07 硬边界）",
                provider=self.name)
        return self._transport

    def _require_capability(self, request: GatewayRequest) -> ModelDescriptor:
        descriptor = self.descriptor_for(request.model)
        if descriptor is None:
            raise ProviderError("MODEL_NOT_FOUND",
                                f"{self.name} 未注册模型 {request.model!r}",
                                provider=self.name, capability=request.capability.value)
        if request.capability not in descriptor.capabilities:
            raise ProviderError("CAPABILITY_UNSUPPORTED",
                                f"{self.name}/{request.model} 不支援 {request.capability.value}",
                                provider=self.name, capability=request.capability.value)
        return descriptor


class ProviderRegistry:
    """註冊／查詢／依 capability 過濾／Feature Flag 檢查／dispatch。"""

    def __init__(self, *, flags: Optional[FeatureFlags] = None,
                 authorized_providers: Optional[Iterable[str]] = None) -> None:
        self._adapters: Dict[str, BaseProviderAdapter] = {}
        self._models: Dict[Tuple[str, str], BaseProviderAdapter] = {}
        self._flags = flags if flags is not None else FeatureFlags()
        # K07-FIX B3：付費授權清單（用戶核准紀錄）——dispatch 對
        # descriptor.requires_paid_authorization=True 之 provider fail-closed 檢查。
        self._authorized: FrozenSet[str] = frozenset(str(p) for p in (authorized_providers or ()))

    def authorize(self, provider: str) -> None:
        """顯式核准某 provider 的付費 API（僅記錄用戶核准；不構成任何實連）。"""
        self._authorized = self._authorized | {str(provider)}

    @property
    def authorized(self) -> FrozenSet[str]:
        return self._authorized

    @property
    def flags(self) -> FeatureFlags:
        return self._flags

    def set_feature_flags(self, flags: FeatureFlags) -> None:
        self._flags = flags

    def register(self, adapter: BaseProviderAdapter) -> BaseProviderAdapter:
        if not isinstance(adapter, BaseProviderAdapter):
            raise TypeError(f"adapter 必須是 BaseProviderAdapter（得到 {type(adapter).__name__}）")
        if not adapter.name or not adapter.name.strip():
            raise ValueError("adapter.name 必須是非空字串")
        if adapter.name in self._adapters:
            raise ProviderError("PROVIDER_CONFLICT",
                                f"provider {adapter.name!r} 已註冊", provider=adapter.name)
        descriptors = adapter.descriptors()
        if not descriptors:
            raise ValueError(f"adapter {adapter.name!r} 必须至少一个 ModelDescriptor")
        for d in descriptors:
            key = (d.provider, d.model)
            if key in self._models:
                raise ProviderError("MODEL_CONFLICT",
                                    f"模型 {d.provider}/{d.model} 已註冊", provider=d.provider)
        self._adapters[adapter.name] = adapter
        for d in descriptors:
            self._models[(d.provider, d.model)] = adapter
        return adapter

    def adapters(self) -> Tuple[BaseProviderAdapter, ...]:
        return tuple(self._adapters.values())

    def get_adapter(self, provider: str) -> Optional[BaseProviderAdapter]:
        return self._adapters.get(provider)

    def resolve(self, model: str, provider: Optional[str] = None) -> BaseProviderAdapter:
        candidates = [(k, v) for k, v in self._models.items()
                      if k[1] == model and (provider is None or k[0] == provider)]
        if not candidates:
            suffix = f"@{provider}" if provider else ""
            raise ProviderError("MODEL_NOT_FOUND", f"未注册模型 {model!r}{suffix}")
        if len(candidates) > 1:
            names = ", ".join(sorted(k[0] for k, _ in candidates))
            raise ProviderError("MODEL_AMBIGUOUS", f"模型 {model!r} 匹配多个 provider：{names}")
        return candidates[0][1]

    def providers_for_capability(self, capability: Any) -> Tuple[str, ...]:
        cap = CapabilityType.coerce(capability)
        return tuple(sorted(name for name, a in self._adapters.items() if a.supports(cap)))

    def dispatch(self, request: GatewayRequest) -> GatewayResponse:
        cap = CapabilityType.coerce(request.capability)
        if not self._flags.is_enabled(cap):
            raise ProviderError("FEATURE_DISABLED",
                                f"能力 {cap.value} 已被 FeatureFlags 关闭（fail-closed）",
                                capability=cap.value)
        adapter = self.resolve(request.model, request.provider)
        if not adapter.supports(cap):
            raise ProviderError("CAPABILITY_UNSUPPORTED",
                                f"{adapter.name} 不支援 {cap.value}",
                                provider=adapter.name, capability=cap.value)
        # K07-FIX B3：付費授權統一閘門（與 FeatureFlags 同在 dispatch——任何路徑都套用）。
        descriptor = adapter.descriptor_for(request.model)
        if descriptor is not None and descriptor.requires_paid_authorization:
            prov = request.provider or descriptor.provider
            if prov not in self._authorized:
                raise ProviderError(
                    "PAID_API_AUTHORIZATION_REQUIRED",
                    f"provider {prov!r} 為付費 API；須用戶核准（registry.authorize）後才可派發（fail-closed）",
                    retryable=False, provider=prov, capability=cap.value)
        return adapter.execute(request)