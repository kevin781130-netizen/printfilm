"""Trusted media strategies and explicit model-architecture adapter registry."""

from .strategies import ImageModelStrategy, MediaModelStrategy, MediaValidationError, VideoModelStrategy
from .registry import (
    MediaAdapterRequiredError,
    MediaModelAdapter,
    MediaStrategyRegistry,
    create_strategy_for_pack,
    get_strategy,
    register_architecture_adapter,
    register_strategy,
    resolve_architecture_adapter,
    strategies,
)

__all__ = [
    "ImageModelStrategy", "MediaAdapterRequiredError", "MediaModelAdapter",
    "MediaModelStrategy", "MediaStrategyRegistry", "MediaValidationError",
    "VideoModelStrategy", "create_strategy_for_pack", "get_strategy",
    "register_architecture_adapter", "register_strategy",
    "resolve_architecture_adapter", "strategies",
]
