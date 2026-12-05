from types import SimpleNamespace

import pytest

from app.schemas_routing import SystemModelChannel
from app.services.media_models import runtime


def _saved_route():
    return {
        "capability": "image",
        "logical_model_id": "localai-image:flux.1-dev-ggml",
        "upstream_model": "flux.1-dev-ggml",
        "channel_id": "localai-image",
        "channel_name": "LocalAI image",
        "base_url": "http://127.0.0.1:8080/v1",
        "protocol": "openai",
        "api_format": "openai",
    }


def test_restore_route_allows_keyless_loopback_local_provider(monkeypatch):
    channel = SystemModelChannel(
        id="localai-image",
        name="LocalAI image",
        base_url="http://127.0.0.1:8080/v1",
        protocol="openai",
        api_format="openai",
        models=["flux.1-dev-ggml"],
        api_key="",
    )
    monkeypatch.setattr(
        runtime,
        "get_routing_snapshot",
        lambda: SimpleNamespace(channels=[channel]),
    )

    restored = runtime.restore_route(_saved_route())

    assert restored.api_key == ""
    assert restored.channel_id == "localai-image"


@pytest.mark.parametrize(
    "base_url",
    [
        "https://remote-image.example/v1",
        "http://192.168.1.20:8080/v1",
    ],
)
def test_restore_route_still_rejects_keyless_non_loopback_provider(monkeypatch, base_url):
    channel = SystemModelChannel(
        id="localai-image",
        name="LocalAI image",
        base_url=base_url,
        protocol="openai",
        api_format="openai",
        models=["flux.1-dev-ggml"],
        api_key="",
    )
    monkeypatch.setattr(
        runtime,
        "get_routing_snapshot",
        lambda: SimpleNamespace(channels=[channel]),
    )

    with pytest.raises(RuntimeError, match="不会自动切换"):
        runtime.restore_route(_saved_route())
