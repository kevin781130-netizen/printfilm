"""Trusted media strategies and explicit model-architecture adapter registry."""

from .strategies import ImageModelStrategy, LocalAIImageStrategy, MediaModelStrategy, MediaValidationError, VideoModelStrategy
from .registry import (
    MediaAdapterRequiredError,
    MediaModelAdapter,
    MediaStrategyRegistry,
    create_strategy_for_pack,
    get_strategy,
    register_architecture_adapter,
    register_localai_image_strategy,
    register_strategy,
    resolve_architecture_adapter,
    strategies,
)

__all__ = [
    "ImageModelStrategy", "LocalAIImageStrategy", "MediaAdapterRequiredError", "MediaModelAdapter",
    "MediaModelStrategy", "MediaStrategyRegistry", "MediaValidationError",
    "VideoModelStrategy", "create_strategy_for_pack", "get_strategy",
    "register_architecture_adapter", "register_localai_image_strategy", "register_strategy",
    "resolve_architecture_adapter", "strategies",
]
