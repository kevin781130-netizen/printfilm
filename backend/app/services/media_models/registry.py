"""Explicit, trusted registries for media strategies and model-architecture adapters."""
from __future__ import annotations

import re
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from typing import Any

from .strategies import (
    GptImage2Strategy, GptImage25Strategy, LocalAIImageStrategy, LocalVideoStrategy, MediaModelStrategy, MediaValidationError,
    MiniMaxH3Strategy, Seedance20FastStrategy, Seedance20Strategy, Seedance25Strategy,
    Seedream50FlashStrategy, Seedream50ProStrategy, Seedream50Strategy,
)

MODEL_CAPABILITIES = frozenset({"llm", "text", "image", "video", "3d", "audio", "vision"})
_MEDIA_CAPABILITIES = frozenset({"image", "video"})
_IDENTIFIER = re.compile(r"^[a-z0-9][a-z0-9._-]{0,99}$")
_ARCHITECTURE = re.compile(r"^[a-z0-9][a-z0-9._:/+-]{0,127}$")


class MediaAdapterRequiredError(MediaValidationError):
    """Fail-closed error used when no trusted strategy/architecture adapter exists."""
    code = "ADAPTER_REQUIRED"

    def __init__(self, field: str, message: str, *, architecture: str | None = None):
        self.code = "ADAPTER_REQUIRED"
        self.architecture = architecture
        super().__init__(field, f"ADAPTER_REQUIRED: {message}")


class MediaModelAdapter(ABC):
    """Trusted application-code adapter. Model-pack metadata is never imported."""
    adapter_id: str = ""
    architectures: tuple[str, ...] = ()
    capabilities: tuple[str, ...] = ()

    @abstractmethod
    def create_strategy(
        self, *, model_id: str, capability: str, manifest: Mapping[str, Any]
    ) -> MediaModelStrategy:
        """Create a strategy from validated metadata; do not load model weights."""


class LocalAIImageModelAdapter(MediaModelAdapter):
    """Trusted LocalAI model-pack adapter; it creates metadata strategy only."""

    adapter_id = "localai.image.v1"
    architectures = ("localai.diffusers", "localai.stablediffusion-ggml")
    capabilities = ("image",)

    def create_strategy(
        self, *, model_id: str, capability: str, manifest: Mapping[str, Any]
    ) -> MediaModelStrategy:
        if capability != "image" or "image" not in (manifest.get("capabilities") or ()):
            raise MediaAdapterRequiredError(
                "capability", "LocalAI image adapter supports image capability only",
                architecture=str(manifest.get("architecture") or ""),
            )
        return LocalAIImageStrategy(model_id)


class ComfyImageStrategy(LocalAIImageStrategy):
    """Reuse the local image request schema used by ComfyUI channels."""

    def describe(self) -> dict[str, Any]:
        return {**super().describe(), "engine": "comfyui"}


class ComfyImageModelAdapter(MediaModelAdapter):
    """Metadata only. Workflow checks and inference evidence remain mandatory."""

    adapter_id = "comfyui.image.v1"
    architectures = ("minimax-h3.image",)
    capabilities = ("image",)

    def create_strategy(self, *, model_id: str, capability: str, manifest: Mapping[str, Any]) -> MediaModelStrategy:
        if capability != "image" or "image" not in (manifest.get("capabilities") or ()):
            raise MediaAdapterRequiredError("capability", "ComfyUI image adapter requires image capability")
        return ComfyImageStrategy(model_id)


class LocalVideoModelAdapter(MediaModelAdapter):
    """Trusted local video model-pack adapter; creates metadata strategy only."""

    adapter_id = "local.video.v1"
    architectures = ("local.video.diffusers", "local.video.sglang", "local.video.localai")
    capabilities = ("video",)

    def create_strategy(
        self, *, model_id: str, capability: str, manifest: Mapping[str, Any]
    ) -> MediaModelStrategy:
        if capability != "video" or "video" not in (manifest.get("capabilities") or ()):
            raise MediaAdapterRequiredError(
                "capability", "Local video adapter supports video capability only",
                architecture=str(manifest.get("architecture") or ""),
            )
        return LocalVideoStrategy(model_id)


class MediaStrategyRegistry:
    """Explicit registry for legacy model strategies and trusted architecture adapters."""

    def __init__(self) -> None:
        self._strategies: dict[str, MediaModelStrategy] = {}
        self._aliases: dict[str, str] = {}
        self._dated_prefixes: dict[str, str] = {}
        self._adapters_by_id: dict[str, MediaModelAdapter] = {}
        self._adapters_by_architecture: dict[str, MediaModelAdapter] = {}

    @staticmethod
    def _key(value: str, *, field: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{field} must be a non-empty string")
        return value.strip().casefold()

    def register_strategy(
        self, strategy: MediaModelStrategy, *, aliases: Sequence[str] = (),
        dated_prefixes: Sequence[str] = (),
    ) -> MediaModelStrategy:
        if not isinstance(strategy, MediaModelStrategy):
            raise TypeError("strategy must be a MediaModelStrategy instance")
        canonical = self._key(strategy.model_id, field="model_id")
        if strategy.capability not in _MEDIA_CAPABILITIES:
            raise ValueError(f"unsupported media strategy capability: {strategy.capability}")
        alias_keys = tuple(self._key(value, field="alias") for value in aliases)
        prefix_keys = tuple(self._key(value, field="dated_prefix") for value in dated_prefixes)
        if len(alias_keys) != len(set(alias_keys)) or len(prefix_keys) != len(set(prefix_keys)):
            raise ValueError("strategy aliases and dated prefixes must be unique")
        if canonical in self._strategies or canonical in self._aliases:
            raise ValueError(f"strategy already registered: {strategy.model_id}")
        for alias in alias_keys:
            if alias == canonical or alias in self._strategies or alias in self._aliases:
                raise ValueError(f"strategy alias already registered: {alias}")
        for prefix in prefix_keys:
            existing = self._dated_prefixes.get(prefix)
            if existing is not None and existing != canonical:
                raise ValueError(f"strategy dated prefix already registered: {prefix}")
        self._strategies[canonical] = strategy
        for alias in alias_keys:
            self._aliases[alias] = canonical
        for prefix in prefix_keys:
            self._dated_prefixes[prefix] = canonical
        return strategy

    def register_adapter(self, adapter: MediaModelAdapter) -> MediaModelAdapter:
        if not isinstance(adapter, MediaModelAdapter):
            raise TypeError("adapter must inherit MediaModelAdapter")
        adapter_id = self._key(adapter.adapter_id, field="adapter_id")
        if not _IDENTIFIER.fullmatch(adapter_id):
            raise ValueError("adapter_id contains unsupported characters")
        architectures = tuple(self._key(value, field="architecture") for value in adapter.architectures)
        capabilities = tuple(self._key(value, field="capability") for value in adapter.capabilities)
        if not architectures or len(architectures) != len(set(architectures)):
            raise ValueError("adapter must declare unique supported architectures")
        if not capabilities or len(capabilities) != len(set(capabilities)):
            raise ValueError("adapter must declare unique supported capabilities")
        if any(not _ARCHITECTURE.fullmatch(value) for value in architectures):
            raise ValueError("adapter architecture contains unsupported characters")
        unsupported = set(capabilities) - MODEL_CAPABILITIES
        if unsupported:
            raise ValueError(f"adapter declares unknown capabilities: {', '.join(sorted(unsupported))}")
        if adapter_id in self._adapters_by_id:
            raise ValueError(f"adapter already registered: {adapter_id}")
        collisions = sorted(value for value in architectures if value in self._adapters_by_architecture)
        if collisions:
            raise ValueError(f"architecture adapter already registered: {', '.join(collisions)}")
        self._adapters_by_id[adapter_id] = adapter
        for architecture in architectures:
            self._adapters_by_architecture[architecture] = adapter
        return adapter

    def resolve_adapter(self, architecture: str, capabilities: Sequence[str] = ()) -> MediaModelAdapter:
        key = self._key(architecture, field="architecture")
        adapter = self._adapters_by_architecture.get(key)
        if adapter is None:
            raise MediaAdapterRequiredError(
                "architecture", f"no trusted adapter is registered for architecture {architecture!r}",
                architecture=architecture,
            )
        requested = {self._key(value, field="capability") for value in capabilities}
        unsupported = requested - set(adapter.capabilities)
        if unsupported:
            raise MediaAdapterRequiredError(
                "capabilities",
                f"adapter {adapter.adapter_id!r} does not support: {', '.join(sorted(unsupported))}",
                architecture=architecture,
            )
        return adapter

    def create_strategy_for_pack(self, manifest: Mapping[str, Any], *, capability: str) -> MediaModelStrategy:
        architecture = str(manifest.get("architecture") or "")
        model_id = str(manifest.get("id") or "")
        declared_capabilities = manifest.get("capabilities") or ()
        if capability not in declared_capabilities:
            raise MediaAdapterRequiredError(
                "capability", f"model pack {model_id!r} does not declare capability {capability!r}",
                architecture=architecture or None,
            )
        adapter = self.resolve_adapter(architecture, declared_capabilities)
        strategy = adapter.create_strategy(
            model_id=model_id, capability=capability, manifest=dict(manifest)
        )
        if not isinstance(strategy, MediaModelStrategy):
            raise TypeError("trusted adapter must return a MediaModelStrategy")
        if strategy.model_id.casefold() != model_id.casefold() or strategy.capability != capability:
            raise MediaAdapterRequiredError(
                "strategy", "adapter returned a strategy that does not match model pack identity/capability",
                architecture=architecture,
            )
        return strategy

    def resolve_strategy(self, model_id: str) -> MediaModelStrategy:
        from app.services.media_model_presets import resolve_preset_alias
        raw = str(model_id or "").strip()
        if not raw:
            raise MediaAdapterRequiredError("model", "model ID is empty")
        key = self._key(resolve_preset_alias(raw), field="model")
        canonical = self._aliases.get(key, key)
        strategy = self._strategies.get(canonical)
        if strategy is None:
            for prefix, target in sorted(self._dated_prefixes.items(), key=lambda item: len(item[0]), reverse=True):
                suffix = key[len(prefix):] if key.startswith(prefix) else ""
                if suffix.isdigit():
                    strategy = self._strategies.get(target)
                    break
        if strategy is None:
            raise MediaAdapterRequiredError("model", f"no trusted strategy is registered for model {model_id!r}")
        return strategy

    def strategies(self) -> tuple[MediaModelStrategy, ...]:
        return tuple(self._strategies.values())


_DEFAULT_REGISTRY = MediaStrategyRegistry()


def _register_builtin_strategies() -> None:
    _DEFAULT_REGISTRY.register_strategy(
        Seedream50ProStrategy(), aliases=("ark-seedream",), dated_prefixes=("doubao-seedream-5-0-pro-",)
    )
    _DEFAULT_REGISTRY.register_strategy(
        Seedream50Strategy(), aliases=("kie-seedream-5",), dated_prefixes=("doubao-seedream-5-0-",)
    )
    _DEFAULT_REGISTRY.register_strategy(Seedream50FlashStrategy())
    _DEFAULT_REGISTRY.register_strategy(GptImage2Strategy())
    _DEFAULT_REGISTRY.register_strategy(GptImage25Strategy())
    _DEFAULT_REGISTRY.register_strategy(
        Seedance25Strategy(), aliases=("doubao-seedance-2-5",), dated_prefixes=("doubao-seedance-2-5-",)
    )
    _DEFAULT_REGISTRY.register_strategy(
        Seedance20Strategy(), aliases=("doubao-seedance-2-0",), dated_prefixes=("doubao-seedance-2-0-",)
    )
    _DEFAULT_REGISTRY.register_strategy(
        Seedance20FastStrategy(), dated_prefixes=("doubao-seedance-2-0-fast-",)
    )
    _DEFAULT_REGISTRY.register_strategy(MiniMaxH3Strategy())


_register_builtin_strategies()
_DEFAULT_REGISTRY.register_adapter(LocalAIImageModelAdapter())
_DEFAULT_REGISTRY.register_adapter(ComfyImageModelAdapter())
_DEFAULT_REGISTRY.register_adapter(LocalVideoModelAdapter())


def register_localai_image_strategy(model_id: str) -> MediaModelStrategy:
    """Register a generic image strategy only for an explicitly trusted LocalAI channel."""
    existing = None
    try:
        existing = _DEFAULT_REGISTRY.resolve_strategy(model_id)
    except MediaAdapterRequiredError:
        pass
    if existing is not None:
        if existing.capability != "image":
            raise ValueError(f"LocalAI image model ID collides with non-image strategy: {model_id}")
        return existing
    return _DEFAULT_REGISTRY.register_strategy(LocalAIImageStrategy(model_id))


def register_local_video_strategy(model_id: str) -> MediaModelStrategy:
    """Register a local video strategy only for an explicitly trusted local-video channel."""
    existing = None
    try:
        existing = _DEFAULT_REGISTRY.resolve_strategy(model_id)
    except MediaAdapterRequiredError:
        pass
    if existing is not None:
        if existing.capability != "video":
            raise ValueError(f"Local video model ID collides with non-video strategy: {model_id}")
        return existing
    return _DEFAULT_REGISTRY.register_strategy(LocalVideoStrategy(model_id))


def get_strategy(model_id: str) -> MediaModelStrategy:
    return _DEFAULT_REGISTRY.resolve_strategy(model_id)


def strategies() -> tuple[MediaModelStrategy, ...]:
    return _DEFAULT_REGISTRY.strategies()


def register_strategy(
    strategy: MediaModelStrategy, *, aliases: Sequence[str] = (), dated_prefixes: Sequence[str] = ()
) -> MediaModelStrategy:
    """Register a strategy from trusted application code; never from a model pack."""
    return _DEFAULT_REGISTRY.register_strategy(strategy, aliases=aliases, dated_prefixes=dated_prefixes)


def register_architecture_adapter(adapter: MediaModelAdapter) -> MediaModelAdapter:
    """Register an adapter from trusted application code only."""
    return _DEFAULT_REGISTRY.register_adapter(adapter)


def resolve_architecture_adapter(
    architecture: str, capabilities: Sequence[str] = ()
) -> MediaModelAdapter:
    return _DEFAULT_REGISTRY.resolve_adapter(architecture, capabilities)


def create_strategy_for_pack(manifest: Mapping[str, Any], *, capability: str) -> MediaModelStrategy:
    return _DEFAULT_REGISTRY.create_strategy_for_pack(manifest, capability=capability)
