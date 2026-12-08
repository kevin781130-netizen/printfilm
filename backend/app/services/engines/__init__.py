"""統一 AI 引擎架構：Model Manifest、Engine Adapter、Runtime Driver、Engine Registry 與模型管理服務。

詳見 docs/FILMPRINT_UNIFIED_ENGINE_ACCEPTANCE.md。
"""
from .contract import CheckItem, EngineAdapter, EngineContext, EngineReport
from .manifest import EngineManifest, load_manifests, parse_manifest
from .profile import ENGINE_SLOTS, EngineProfile
from .registry import EngineRegistry, EngineRegistryError, get_engine_registry
from .runtimes import RuntimeDriver

__all__ = [
    "CheckItem", "EngineAdapter", "EngineContext", "EngineReport", "EngineManifest", "load_manifests",
    "parse_manifest", "ENGINE_SLOTS", "EngineProfile", "EngineRegistry", "EngineRegistryError",
    "get_engine_registry", "RuntimeDriver",
]
