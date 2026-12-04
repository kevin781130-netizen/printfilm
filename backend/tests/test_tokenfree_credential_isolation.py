"""TokenFree compatibility credentials must not capture generic OpenAI/Ark keys."""
from app.config import Settings
from app.schemas_routing import SystemModelChannel
from app.services import model_settings
from app.services.tokenfree_gateway import (
    DEFAULT_ARK_BASE_URL, TOKENFREE_BASE_URL, apply_tokenfree_flat_overlay,
    resolve_tokenfree_api_key,
)


def test_tokenfree_does_not_fallback_to_generic_openai_or_ark_keys(monkeypatch):
    settings = Settings(
        _env_file=None, openai_api_key="openai-secret",
        openai_base_url="https://api.openai.com/v1",
        ark_api_key="ark-secret", ark_base_url=DEFAULT_ARK_BASE_URL,
        tokenfree_api_key="",
    )
    monkeypatch.setattr("app.config.get_settings", lambda: settings)
    monkeypatch.setattr(model_settings, "get_routing_snapshot",
                        lambda: model_settings.RoutingSnapshot([], [], model_settings.DefaultModels()))
    assert resolve_tokenfree_api_key() == ""
    settings.tokenfree_api_key = "tokenfree-secret"
    assert resolve_tokenfree_api_key() == "tokenfree-secret"


def test_explicit_legacy_tokenfree_endpoint_is_migratable(monkeypatch):
    settings = Settings(
        _env_file=None, openai_api_key="legacy-tokenfree-key",
        openai_base_url=TOKENFREE_BASE_URL,
        tokenfree_api_key="",
    )
    monkeypatch.setattr("app.config.get_settings", lambda: settings)
    monkeypatch.setattr(model_settings, "get_routing_snapshot",
                        lambda: model_settings.RoutingSnapshot([], [], model_settings.DefaultModels()))
    assert resolve_tokenfree_api_key() == "legacy-tokenfree-key"


def test_tokenfree_overlay_never_overwrites_openai_or_existing_ark_credentials():
    channel = SystemModelChannel(
        id="tokenfree", name="TokenFree", base_url=TOKENFREE_BASE_URL,
        api_key="tokenfree-secret", has_api_key=True, models=[],
    )
    flat = {
        "openai_api_key": "openai-secret",
        "openai_base_url": "https://api.openai.com/v1",
        "ark_api_key": "ark-secret",
        "ark_base_url": DEFAULT_ARK_BASE_URL,
    }
    result = apply_tokenfree_flat_overlay(flat, [channel])
    assert result["openai_api_key"] == "openai-secret"
    assert result["openai_base_url"] == "https://api.openai.com/v1"
    assert result["ark_api_key"] == "ark-secret"
    assert result["ark_base_url"] == DEFAULT_ARK_BASE_URL


def test_tokenfree_media_overlay_only_fills_an_unconfigured_ark_slot():
    channel = SystemModelChannel(
        id="tokenfree", name="TokenFree", base_url=TOKENFREE_BASE_URL,
        api_key="tokenfree-secret", has_api_key=True, models=[],
    )
    flat = {
        "openai_api_key": "openai-secret",
        "openai_base_url": "https://api.openai.com/v1",
        "ark_api_key": "",
        "ark_base_url": DEFAULT_ARK_BASE_URL,
    }
    result = apply_tokenfree_flat_overlay(flat, [channel])
    assert result["openai_api_key"] == "openai-secret"
    assert result["openai_base_url"] == "https://api.openai.com/v1"
    assert result["ark_api_key"] == "tokenfree-secret"
    assert result["ark_base_url"] == TOKENFREE_BASE_URL
