"""K07-A｜Model Gateway：標準契約（base）＋本機 Provider Adapters（local_providers）。

工單 FILMPRINT-K07-A-LOCAL-PROVIDERS。硬边界：transport／handler 必須注入，
未設定 fail-closed ``TRANSPORT_NOT_CONFIGURED``；絕不實連外網／localhost、絕不啟動
真 GPU／LM Studio／ComfyUI（L5 實機 GATED NOT RUN）。
"""
from app.services.model_gateway.base import (
    BaseProviderAdapter,
    CapabilityType,
    FeatureFlags,
    GatewayRequest,
    GatewayResponse,
    ModelDescriptor,
    ProviderError,
    ProviderRegistry,
)
from app.services.model_gateway.local_providers import (
    ComfyUIAdapter,
    LMStudioAdapter,
    LocalTtsAsrAdapter,
)

__all__ = [
    "BaseProviderAdapter",
    "CapabilityType",
    "ComfyUIAdapter",
    "FeatureFlags",
    "GatewayRequest",
    "GatewayResponse",
    "LMStudioAdapter",
    "LocalTtsAsrAdapter",
    "ModelDescriptor",
    "ProviderError",
    "ProviderRegistry",
]