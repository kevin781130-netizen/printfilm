"""Engine Adapter 契約：每個本機模型引擎的生命週期與推論介面。

職責切分（避免重複系統）：
- 程序啟停：Local Engine Controller（engine_controller.py）。
- GPU 載入／卸載與互斥：GpuLeaseManager（唯一權威）；Adapter 的 load/unload 經由它觸發。
- HTTP 協定轉譯：provider_adapters 的 ProviderAdapter（例如 SdCppVideoAdapter）。
- 任務排程、計費、儲存：既有 TaskRuntime；Adapter 不另建佇列。

Engine Adapter 把以上元件串成一個以 Manifest 為中心的模型介面，讓 H4／H5
只需新增 Manifest（相容 Runtime 時）或新增一個 Adapter 子類別。
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from .manifest import EngineManifest
from .profile import EngineProfile
from .runtimes import RuntimeDriver

if TYPE_CHECKING:
    from app.services.provider_adapters import ProviderDelivery, ProviderRequest, ProviderResult, ProviderSubmission

    from .controller_client import ControllerClient


@dataclass
class EngineContext:
    """一次操作所需的全部資料：Manifest、Profile、Runtime Driver 與 Controller 連線。"""

    manifest: EngineManifest
    profile: EngineProfile
    runtime: RuntimeDriver
    controller: "ControllerClient | None" = None
    engine_slot: str = ""


@dataclass
class CheckItem:
    """單項檢查結果；status 只用 PASS／FAIL／WARN／BLOCKED／NOT_RUN。"""

    id: str
    label: str
    status: str
    message: str = ""
    detail: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "label": self.label, "status": self.status, "message": self.message, "detail": self.detail}


@dataclass
class EngineReport:
    """多項檢查彙總；ok 只有在沒有 FAIL／BLOCKED 時為真。"""

    state: str
    items: list[CheckItem] = field(default_factory=list)
    data: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return all(item.status in {"PASS", "WARN"} for item in self.items) and bool(self.items)

    def to_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "state": self.state, "items": [item.to_dict() for item in self.items], **self.data}


class EngineAdapter(ABC):
    """受信任的引擎介面。Manifest 透過 adapter_id 選擇 Adapter；Manifest 本身不能執行程式。"""

    adapter_id: str = ""
    label: str = ""
    capability: str = ""  # video | image
    runtime_kinds: tuple[str, ...] = ()
    api_protocols: tuple[str, ...] = ()

    def supports(self, manifest: EngineManifest) -> list[str]:
        """相容性檢查：回傳不相容原因（空清單代表相容）。"""
        problems: list[str] = []
        if manifest.capability != self.capability:
            problems.append(f"Adapter 只支援 {self.capability}，Manifest 為 {manifest.capability}")
        if manifest.runtime.kind not in self.runtime_kinds:
            problems.append(f"Adapter 不支援 Runtime {manifest.runtime.kind}")
        if manifest.api_protocol not in self.api_protocols:
            problems.append(f"Adapter 不支援協定 {manifest.api_protocol}")
        return problems

    # ---- 生命週期 ----
    @abstractmethod
    async def initialize(self, ctx: EngineContext) -> EngineReport:
        """確認 Adapter、Runtime 與 Manifest 可以組合（不啟動任何程序）。"""

    @abstractmethod
    async def validate_configuration(self, ctx: EngineContext, *, check_files: bool = True) -> EngineReport:
        """驗證 Profile：必要元件、選項型別；check_files 時由 Controller 檢查檔案存在與格式。"""

    @abstractmethod
    async def discover_models(self, ctx: EngineContext) -> list[str]:
        """向執行中的 Runtime 查詢實際提供的模型 ID。"""

    @abstractmethod
    async def load_model(self, ctx: EngineContext) -> EngineReport:
        """經 GPU Lease 載入（啟動 Runtime 並通過健康檢查）。"""

    @abstractmethod
    async def unload_model(self, ctx: EngineContext) -> EngineReport:
        """經 GPU Lease 卸載（終止 Runtime 程序、釋放 VRAM）。"""

    @abstractmethod
    async def health_check(self, ctx: EngineContext) -> EngineReport:
        """分別檢查 Controller、GPU、Runtime 程序、Runtime API 與模型。"""

    @abstractmethod
    def get_capabilities(self, ctx: EngineContext) -> dict[str, Any]:
        """Manifest 宣告的能力與實際可用的生成模式。"""

    def prepare_generation_parameters(self, manifest: EngineManifest, params: dict[str, Any]) -> dict[str, Any]:
        """依模型特性調整生成參數（預設不調整）；主流程不需要知道模型專屬參數。"""
        return params

    # ---- 推論 ----
    @abstractmethod
    async def submit_generation(self, ctx: EngineContext, request: "ProviderRequest") -> "ProviderSubmission":
        """提交一次生成（呼叫端須已持有 GPU Lease）。"""

    @abstractmethod
    async def get_task_status(self, ctx: EngineContext, provider_task_id: str) -> "ProviderResult":
        """查詢生成任務狀態。"""

    @abstractmethod
    async def retrieve_result(self, ctx: EngineContext, result: "ProviderResult") -> "ProviderDelivery":
        """把完成的結果正規化為可儲存的素材。"""

    @abstractmethod
    async def cancel_task(self, ctx: EngineContext, provider_task_id: str) -> "ProviderResult":
        """取消生成任務。"""

    @abstractmethod
    async def release_resources(self, ctx: EngineContext) -> EngineReport:
        """釋放 GPU 資源（等同卸載）。"""
