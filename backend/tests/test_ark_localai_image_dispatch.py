from __future__ import annotations

import httpx
import pytest

from app.config import Settings
from app.schemas_routing import ResolvedModelRoute
from app.services import ark, localai_image_provider, storage
from app.services.media_models import LocalAIImageStrategy


def _mock_client(monkeypatch, handler):
    original = httpx.AsyncClient

    def client(**kwargs):
        return original(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(localai_image_provider.httpx, "AsyncClient", client)


@pytest.mark.asyncio
async def test_ark_gateway_dispatches_localai_image_route_and_delivers_file(tmp_path, monkeypatch):
    calls = []

    def respond(request):
        calls.append(str(request.url))
        return httpx.Response(200, json={
            "data": [{"url": "http://127.0.0.1:8080/generated-images/local.png"}]
        })

    _mock_client(monkeypatch, respond)
    route = ResolvedModelRoute(
        capability="image",
        logical_model_id="localai-image:flux.1-dev-ggml-test",
        upstream_model="flux.1-dev-ggml-test",
        channel_id="localai-image",
        channel_name="LocalAI image",
        base_url="http://127.0.0.1:8080/v1",
        api_key="",
        protocol="openai",
        api_format="openai",
    )
    strategy = LocalAIImageStrategy("flux.1-dev-ggml-test")
    normalized = strategy.normalize_and_validate({
        "prompt": "a cinematic character portrait",
        "size": "1024x1024",
        "aspect_ratio": "1:1",
    })
    monkeypatch.setattr(
        ark,
        "execution_params",
        lambda *_args, **_kwargs: (strategy, normalized, route),
    )
    monkeypatch.setattr(storage, "project_dir", lambda _project_id: tmp_path)

    async def download(url, dest, headers=None):
        assert url == "http://127.0.0.1:8080/generated-images/local.png"
        assert headers is None
        dest.write_bytes(b"local-image-fixture")

    monkeypatch.setattr(storage, "download_to", download)
    monkeypatch.setattr(storage, "publish_local", lambda _path, sync=True: "/media/localai-image.png")

    gateway = ark.ArkGateway(Settings(_env_file=None, local_media_mock=False, ark_api_key="must-not-leak"))
    result = await gateway._seedream_once(
        "a cinematic character portrait",
        [],
        project_id=7,
        shot_no=1,
        size="1K",
        model="localai-image:flux.1-dev-ggml-test",
        aspect_ratio="1:1",
    )

    assert calls == ["http://127.0.0.1:8080/v1/images/generations"]
    assert result.local_url == "/media/localai-image.png"
    assert result.remote_url == "http://127.0.0.1:8080/generated-images/local.png"
    assert result.upstream_cost_fen == 0
    assert len(list(tmp_path.iterdir())) == 1
    assert next(tmp_path.iterdir()).read_bytes() == b"local-image-fixture"
