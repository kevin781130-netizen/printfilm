from __future__ import annotations

import pytest

from app.services.media_models import (
    MediaAdapterRequiredError,
    MediaModelAdapter,
    MediaModelStrategy,
    MediaStrategyRegistry,
    create_strategy_for_pack,
    get_strategy,
    strategies,
)
from app.services.media_models.registry import _DEFAULT_REGISTRY
from app.services.media_models.strategies import GptImage25Strategy, Seedance25Strategy


class QwenImageAdapter(MediaModelAdapter):
    adapter_id = "test.qwen-image.v1"
    architectures = ("qwen-image-transformer",)
    capabilities = ("image", "vision")

    def create_strategy(self, *, model_id, capability, manifest):
        strategy = GptImage25Strategy()
        strategy.model_id = model_id
        return strategy


class DuplicateQwenAdapter(QwenImageAdapter):
    adapter_id = "test.qwen-image.duplicate"


class VideoOnlyAdapter(MediaModelAdapter):
    adapter_id = "test.qwen-image.video-only"
    architectures = ("qwen-image-video-test",)
    capabilities = ("video",)

    def create_strategy(self, *, model_id, capability, manifest):
        strategy = Seedance25Strategy()
        strategy.model_id = model_id
        return strategy


class WrongIdentityAdapter(QwenImageAdapter):
    adapter_id = "test.qwen-image.wrong-identity"

    def create_strategy(self, *, model_id, capability, manifest):
        return GptImage25Strategy()


def _pack_manifest(**overrides):
    result = {
        "id": "qwen-image-local",
        "architecture": "qwen-image-transformer",
        "capabilities": ["image", "vision"],
    }
    result.update(overrides)
    return result


def test_existing_nine_strategies_and_legacy_aliases_are_preserved():
    assert len(strategies()) == 9
    assert get_strategy("MiniMax-H3").model_id == "MiniMax-H3"
    assert get_strategy("seedance-2-5").model_id == "seedance-2.5"
    assert get_strategy("doubao-seedance-2-0-260128").model_id == "seedance-2.0"
    assert get_strategy("doubao-seedance-2-0-fast-260128").model_id == "seedance-2.0-fast"
    assert get_strategy("ark-seedream").model_id == "seedream-5.0-pro"
    assert get_strategy("kie-seedream-5").model_id == "seedream-5.0"


def test_unknown_model_fails_closed_with_adapter_required_code():
    with pytest.raises(MediaAdapterRequiredError) as error:
        get_strategy("brand-new-unregistered-model")
    assert error.value.code == "ADAPTER_REQUIRED"


def test_strategy_registry_rejects_duplicate_registration():
    registry = MediaStrategyRegistry()
    registry.register_strategy(GptImage25Strategy(), aliases=("gpt-image-current",))
    with pytest.raises(ValueError, match="strategy already registered"):
        registry.register_strategy(GptImage25Strategy())
    other = GptImage25Strategy()
    other.model_id = "gpt-image-other"
    with pytest.raises(ValueError, match="alias already registered"):
        registry.register_strategy(other, aliases=("gpt-image-current",))


def test_strategy_registry_registers_explicit_aliases_and_dated_ids():
    registry = MediaStrategyRegistry()
    registry.register_strategy(
        Seedance25Strategy(),
        aliases=("doubao-seedance-2-5",),
        dated_prefixes=("doubao-seedance-2-5-",),
    )
    assert registry.resolve_strategy("doubao-seedance-2-5").model_id == "seedance-2.5"
    assert registry.resolve_strategy("doubao-seedance-2-5-260628").model_id == "seedance-2.5"


def test_architecture_adapter_registry_accepts_trusted_adapter_class():
    registry = MediaStrategyRegistry()
    adapter = registry.register_adapter(QwenImageAdapter())
    assert adapter.adapter_id == "test.qwen-image.v1"
    assert registry.resolve_adapter("qwen-image-transformer", ["image", "vision"]) is adapter


def test_architecture_adapter_duplicate_architecture_is_rejected():
    registry = MediaStrategyRegistry()
    registry.register_adapter(QwenImageAdapter())
    with pytest.raises(ValueError, match="architecture adapter already registered"):
        registry.register_adapter(DuplicateQwenAdapter())


def test_unknown_architecture_returns_adapter_required():
    registry = MediaStrategyRegistry()
    with pytest.raises(MediaAdapterRequiredError) as error:
        registry.resolve_adapter("future-minimax-h4-transformer", ["video"])
    assert error.value.code == "ADAPTER_REQUIRED"
    assert error.value.architecture == "future-minimax-h4-transformer"


def test_adapter_capability_mismatch_returns_adapter_required():
    registry = MediaStrategyRegistry()
    registry.register_adapter(VideoOnlyAdapter())
    with pytest.raises(MediaAdapterRequiredError, match="does not support"):
        registry.resolve_adapter("qwen-image-video-test", ["image"])


def test_adapter_creates_only_matching_strategy_for_declared_pack_capability():
    registry = MediaStrategyRegistry()
    registry.register_adapter(QwenImageAdapter())
    strategy = registry.create_strategy_for_pack(_pack_manifest(), capability="image")
    assert isinstance(strategy, MediaModelStrategy)
    assert strategy.model_id == "qwen-image-local"
    assert strategy.capability == "image"


def test_adapter_cannot_claim_capability_not_declared_by_pack():
    registry = MediaStrategyRegistry()
    registry.register_adapter(QwenImageAdapter())
    with pytest.raises(MediaAdapterRequiredError, match="does not declare"):
        registry.create_strategy_for_pack(_pack_manifest(), capability="video")


def test_adapter_returning_wrong_model_identity_is_rejected():
    registry = MediaStrategyRegistry()
    registry.register_adapter(WrongIdentityAdapter())
    with pytest.raises(MediaAdapterRequiredError, match="does not match"):
        registry.create_strategy_for_pack(_pack_manifest(), capability="image")


def test_global_pack_adapter_lookup_is_fail_closed_until_trusted_adapter_is_added():
    with pytest.raises(MediaAdapterRequiredError) as error:
        _DEFAULT_REGISTRY.resolve_adapter("qwen-image-transformer", ["image", "vision"])
    assert error.value.code == "ADAPTER_REQUIRED"


def test_global_pack_helper_uses_only_registered_adapters():
    with pytest.raises(MediaAdapterRequiredError):
        create_strategy_for_pack(_pack_manifest(), capability="image")
