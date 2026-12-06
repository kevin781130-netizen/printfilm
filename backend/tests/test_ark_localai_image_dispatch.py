from __future__ import annotations

import httpx
import pytest

from app.config import Settings
from app.schemas_routing import ResolvedModelRoute
from app.services import ark, localai_image_provider, storage
from app.services.media_models import LocalAIImageStrategy


_ORIGINAL_ASYNC_CLIENT = httpx.AsyncClient


def _mock_client(monkeypatch, handler):
    def client(**kwargs):
        return _ORIGINAL_ASYNC_CLIENT(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(localai_image_provider.httpx, "AsyncClient", client)


@pytest.mark.asyncio
async def test_ark_gateway_dispatches_localai_image_route_and_delivers_file(tmp_path, monkeypatch):
    calls = []

    def respond(request):
        calls.append(str(request.url))
        if str(request.url).endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "flux.1-dev-ggml-test"}]})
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

    import io
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (4, 4), "#112233").save(buf, format="PNG")
    valid_png = buf.getvalue()

    async def download(url, dest, headers=None):
        assert url == "http://127.0.0.1:8080/generated-images/local.png"
        assert headers is None
        dest.write_bytes(valid_png)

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

    assert calls == [
        "http://127.0.0.1:8080/v1/models",
        "http://127.0.0.1:8080/v1/images/generations",
    ]
    assert result.local_url == "/media/localai-image.png"
    assert result.remote_url == "http://127.0.0.1:8080/generated-images/local.png"
    assert result.upstream_cost_fen == 0
    assert result.raw_usage["artifact_width"] == 4
    assert result.raw_usage["artifact_height"] == 4
    assert len(result.raw_usage["artifact_sha256"]) == 64
    assert len(list(tmp_path.iterdir())) == 1
    assert next(tmp_path.iterdir()).read_bytes() == valid_png


@pytest.mark.asyncio
async def test_p2_03_image_pipeline_rejects_corrupt_artifact_missing_model_and_unreachable(
    tmp_path, monkeypatch
):
    """P2-03: missing model blocks dispatch, unreachable fails clearly, corrupt artifact is rejected & deleted."""
    from app.services.gpu_lease import GpuLeaseManager

    manager = GpuLeaseManager(state_file=tmp_path / "gpu.json")
    monkeypatch.setattr("app.services.ark.get_gpu_lease_manager", lambda: manager)
    monkeypatch.setattr(storage, "project_dir", lambda _project_id: tmp_path)

    route = ResolvedModelRoute(
        capability="image",
        logical_model_id="localai-image:flux-dev",
        upstream_model="flux-dev",
        channel_id="localai-image",
        channel_name="LocalAI image",
        base_url="http://127.0.0.1:8080/v1",
        api_key="",
        protocol="openai",
        api_format="openai",
    )
    gateway = ark.ArkGateway(Settings(_env_file=None, local_media_mock=False))

    # 1) Missing model in /v1/models -> blocks dispatch before POST /images/generations and never holds lease.
    dispatched = []

    def missing_model_handler(request):
        dispatched.append(str(request.url))
        if str(request.url).endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "text-only-llm"}]})
        return httpx.Response(200, json={"data": []})

    _mock_client(monkeypatch, missing_model_handler)
    # Default verify_readiness=True blocks formal dispatch without explicit flag!
    with pytest.raises(RuntimeError, match="MODEL_NOT_READY"):
        await gateway._localai_image_once(
            route, {"prompt": "test", "size": "512x512"}, project_id=7, shot_no=1
        )
    assert dispatched == ["http://127.0.0.1:8080/v1/models"]
    assert manager.active_lease("gpu:0") is None

    # 2) Unreachable provider -> reports MODEL_NOT_READY / LOCAL_PROVIDER_UNREACHABLE and produces no artifact.
    _mock_client(monkeypatch, lambda _req: (_ for _ in ()).throw(httpx.ConnectError("down")))
    with pytest.raises(RuntimeError, match="LOCAL_PROVIDER_UNREACHABLE"):
        await gateway._localai_image_once(
            route, {"prompt": "test", "size": "512x512"}, project_id=7, shot_no=1
        )
    assert manager.active_lease("gpu:0") is None

    # 3) Corrupt artifact bytes (HTML error page disguised as PNG) -> rejected and file cleaned up!
    import base64

    corrupt_b64 = base64.b64encode(b"<html>502 Bad Gateway</html>").decode("ascii")

    def corrupt_handler(req):
        if str(req.url).endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "flux-dev"}]})
        return httpx.Response(200, json={"data": [{"b64_json": corrupt_b64}]})

    _mock_client(monkeypatch, corrupt_handler)
    with pytest.raises(RuntimeError, match="CORRUPT_IMAGE_ARTIFACT"):
        await gateway._localai_image_once(
            route, {"prompt": "test", "size": "512x512"}, project_id=7, shot_no=2
        )
    assert list(tmp_path.glob("shot_002_*")) == []
    assert manager.active_lease("gpu:0") is None
