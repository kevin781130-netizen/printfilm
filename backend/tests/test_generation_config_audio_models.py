"""Audio model options expose only enabled logical models plus the configured default."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.api import tools


@pytest.mark.asyncio
async def test_generation_config_includes_enabled_audio_models(monkeypatch):
    monkeypatch.setattr(
        "app.config.get_settings",
        lambda: SimpleNamespace(model_video="video-default", model_image="image-default", model_audio="audio-default"),
    )
    monkeypatch.setattr(
        "app.services.model_settings.get_routing_snapshot",
        lambda: SimpleNamespace(
            logical_models=[
                SimpleNamespace(id="tts-a", name="TTS A", capability="audio", enabled=True),
                SimpleNamespace(id="tts-off", name="Disabled TTS", capability="audio", enabled=False),
                SimpleNamespace(id="image-a", name="Image A", capability="image", enabled=True),
            ],
            default_models=SimpleNamespace(audio_model="tts-a"),
        ),
    )

    result = await tools.generation_config(user=SimpleNamespace(id=1))

    assert result["models"]["audio"] == "tts-a"
    assert result["audio_models"] == [{"id": "tts-a", "label": "TTS A"}]


@pytest.mark.asyncio
async def test_generation_config_keeps_environment_audio_default_when_no_logical_audio_model(monkeypatch):
    monkeypatch.setattr(
        "app.config.get_settings",
        lambda: SimpleNamespace(model_video="video-default", model_image="image-default", model_audio="audio-default"),
    )
    monkeypatch.setattr(
        "app.services.model_settings.get_routing_snapshot",
        lambda: SimpleNamespace(logical_models=[], default_models=SimpleNamespace(audio_model="")),
    )

    result = await tools.generation_config(user=SimpleNamespace(id=1))

    assert result["audio_models"] == [{"id": "audio-default", "label": "audio-default"}]


@pytest.mark.asyncio
async def test_generation_config_does_not_offer_a_disabled_audio_default_when_other_models_are_enabled(monkeypatch):
    monkeypatch.setattr(
        "app.config.get_settings",
        lambda: SimpleNamespace(model_video="video-default", model_image="image-default", model_audio="audio-disabled"),
    )
    monkeypatch.setattr(
        "app.services.model_settings.get_routing_snapshot",
        lambda: SimpleNamespace(
            logical_models=[
                SimpleNamespace(id="audio-disabled", name="Disabled", capability="audio", enabled=False),
                SimpleNamespace(id="audio-ready", name="Ready TTS", capability="audio", enabled=True),
            ],
            default_models=SimpleNamespace(audio_model="audio-disabled"),
        ),
    )

    result = await tools.generation_config(user=SimpleNamespace(id=1))

    assert result["models"]["audio"] == "audio-ready"
    assert result["audio_models"] == [{"id": "audio-ready", "label": "Ready TTS"}]
