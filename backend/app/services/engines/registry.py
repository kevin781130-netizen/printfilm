"""Engine Registry：集中註冊 Engine Adapter、Runtime Driver 與 Model Manifest，並做相容性檢查。

新增模型的流程：
1. 新增 Manifest（內建 manifests/ 或 FILMPRINT_ENGINE_MANIFEST_DIRS）。
2. 若 Runtime／協定不同，再新增 Adapter 或 Runtime Driver 並在此註冊。
3. 於管理後台建立 Profile、設定路徑、驗證、載入與推論測試。
主業務流程、任務系統與管理 API 都不需要修改。
"""
from __future__ import annotations

from typing import Any

from .contract import EngineAdapter, EngineContext
from .manifest import EngineManifest, ManifestLoadIssue, load_manifests
from .profile import EngineProfile, engine_slot_for
from .runtimes import KNOWN_UNIMPLEMENTED_RUNTIMES, RuntimeDriver


class EngineRegistryError(ValueError):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


class EngineRegistry:
    def __init__(self) -> None:
        self._adapters: dict[str, EngineAdapter] = {}
        self._runtimes: dict[str, RuntimeDriver] = {}
        self._manifests: dict[str, EngineManifest] = {}
        self._issues: list[ManifestLoadIssue] = []

    # ---- 註冊 ----
    def register_adapter(self, adapter: EngineAdapter) -> EngineAdapter:
        if not isinstance(adapter, EngineAdapter) or not adapter.adapter_id:
            raise TypeError("adapter 必須繼承 EngineAdapter 並宣告 adapter_id")
        if adapter.adapter_id in self._adapters:
            raise ValueError(f"Engine Adapter 已註冊：{adapter.adapter_id}")
        self._adapters[adapter.adapter_id] = adapter
        return adapter

    def register_runtime(self, driver: RuntimeDriver) -> RuntimeDriver:
        if not isinstance(driver, RuntimeDriver) or not driver.kind:
            raise TypeError("driver 必須繼承 RuntimeDriver 並宣告 kind")
        if driver.kind in self._runtimes:
            raise ValueError(f"Runtime Driver 已註冊：{driver.kind}")
        self._runtimes[driver.kind] = driver
        return driver

    def register_manifest(self, manifest: EngineManifest) -> EngineManifest:
        if manifest.key in self._manifests:
            raise ValueError(f"Manifest 已註冊：{manifest.key}")
        self._manifests[manifest.key] = manifest
        return manifest

    def reload_manifests(self) -> None:
        manifests, issues = load_manifests()
        self._manifests = {item.key: item for item in manifests}
        self._issues = issues

    # ---- 查詢 ----
    def adapters(self) -> list[EngineAdapter]:
        return list(self._adapters.values())

    def runtimes(self) -> list[RuntimeDriver]:
        return list(self._runtimes.values())

    def manifests(self, *, include_test: bool = False) -> list[EngineManifest]:
        return [item for item in self._manifests.values() if include_test or not item.test_only]

    def issues(self) -> list[ManifestLoadIssue]:
        return list(self._issues)

    def manifest(self, manifest_id: str, version: str | None = None) -> EngineManifest:
        if version:
            found = self._manifests.get(f"{manifest_id}@{version}")
        else:
            candidates = [item for item in self._manifests.values() if item.manifest_id == manifest_id]
            found = max(candidates, key=lambda item: _version_key(item.manifest_version)) if candidates else None
        if found is None:
            raise EngineRegistryError("MANIFEST_NOT_FOUND", f"找不到 Manifest：{manifest_id}{'@' + version if version else ''}")
        return found

    def compatibility(self, manifest: EngineManifest) -> dict[str, Any]:
        """Manifest 能否被執行：Adapter 與 Runtime Driver 是否存在且相容。"""
        problems: list[dict[str, str]] = []
        adapter = self._adapters.get(manifest.adapter_id)
        if adapter is None:
            problems.append({"code": "ADAPTER_REQUIRED", "message": f"尚未實作 Engine Adapter：{manifest.adapter_id}"})
        else:
            problems += [{"code": "ADAPTER_INCOMPATIBLE", "message": msg} for msg in adapter.supports(manifest)]
        driver = self._runtimes.get(manifest.runtime.kind)
        if driver is None:
            hint = KNOWN_UNIMPLEMENTED_RUNTIMES.get(manifest.runtime.kind, manifest.runtime.kind)
            problems.append({"code": "RUNTIME_DRIVER_REQUIRED", "message": f"尚未實作 Runtime Driver：{hint}"})
        return {"compatible": not problems, "problems": problems,
                "adapter_id": manifest.adapter_id, "runtime_kind": manifest.runtime.kind,
                "engine_slot": engine_slot_for(manifest)}

    def context(self, profile: EngineProfile, *, controller=None) -> EngineContext:
        """組出執行用的 Context；不相容時拋出 EngineRegistryError。"""
        manifest = self.manifest(profile.manifest_id, profile.manifest_version)
        compat = self.compatibility(manifest)
        if not compat["compatible"]:
            first = compat["problems"][0]
            raise EngineRegistryError(first["code"], first["message"])
        return EngineContext(manifest=manifest, profile=profile, runtime=self._runtimes[manifest.runtime.kind],
                             controller=controller, engine_slot=engine_slot_for(manifest))

    def adapter_for(self, manifest: EngineManifest) -> EngineAdapter:
        adapter = self._adapters.get(manifest.adapter_id)
        if adapter is None:
            raise EngineRegistryError("ADAPTER_REQUIRED", f"尚未實作 Engine Adapter：{manifest.adapter_id}")
        return adapter

    def runtime_for(self, manifest: EngineManifest) -> RuntimeDriver:
        driver = self._runtimes.get(manifest.runtime.kind)
        if driver is None:
            raise EngineRegistryError("RUNTIME_DRIVER_REQUIRED", f"尚未實作 Runtime Driver：{manifest.runtime.kind}")
        return driver


def _version_key(version: str) -> tuple:
    parts = []
    for part in version.replace("-", ".").split("."):
        parts.append((0, int(part)) if part.isdigit() else (1, part))
    return tuple(parts)


_REGISTRY: EngineRegistry | None = None


def get_engine_registry() -> EngineRegistry:
    """全站唯一 Engine Registry（啟動時註冊內建 Adapter／Runtime 並讀取 Manifest）。"""
    global _REGISTRY
    if _REGISTRY is None:
        from app.services.local_video_provider import register_openai_video_adapter, register_sdcpp_video_adapter

        from .adapters import builtin_engine_adapters
        from .runtimes import builtin_runtime_drivers

        register_sdcpp_video_adapter()
        register_openai_video_adapter()
        registry = EngineRegistry()
        for adapter in builtin_engine_adapters():
            registry.register_adapter(adapter)
        for driver in builtin_runtime_drivers():
            registry.register_runtime(driver)
        registry.reload_manifests()
        _REGISTRY = registry
    return _REGISTRY
