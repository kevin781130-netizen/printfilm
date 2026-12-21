"""K07-A｜Model Gateway：標準契約（base）＋本機 Provider Adapters（local_providers）
＋K07-B 雲端 API Provider Adapters（api_providers）。

工單 FILMPRINT-K07-A-LOCAL-PROVIDERS／K07-B（K07-D 整合匯出）。硬边界：transport／
handler 必須注入，未設定 fail-closed ``TRANSPORT_NOT_CONFIGURED``；付費 API 未授權
fail-closed ``PAID_API_AUTHORIZATION_REQUIRED``；絕不實連外網／localhost、絕不啟動
真 GPU／LM Studio／ComfyUI（L5 實機／付費 API 實連 GATED NOT RUN）。
"""
from app.services.model_gateway.api_providers import (
    ApiAsrAdapter,
    ApiLipSyncAdapter,
    ApiLlmAdapter,
    ApiProviderAdapter,
    ApiTtsAdapter,
    redact_secrets,
)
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
    "ApiAsrAdapter",
    "ApiLipSyncAdapter",
    "ApiLlmAdapter",
    "ApiProviderAdapter",
    "ApiTtsAdapter",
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
    "redact_secrets",
]