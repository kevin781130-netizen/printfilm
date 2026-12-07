from __future__ import annotations

import json

import httpx
import pytest

from app.services.localai_image_provider import OpenAICompatibleImageAdapter
from app.services.provider_adapters import ProviderConnection, ProviderRequest


def _connection(**overrides):
    values = {
        "provider_id": "localai-image",
        "protocol": "openai",
        "api_format": "openai",
        "base_url": "http://127.0.0.1:8080/v1",
        "upstream_model": "flux.1-dev-ggml",
        "api_key": "",
    }
    values.update(overrides)
    return ProviderConnection(**values)


_ORIGINAL_ASYNC_CLIENT = httpx.AsyncClient


def _mock_client(monkeypatch, handler, captured_options=None):
    def client(**kwargs):
        if captured_options is not None:
            captured_options.append(dict(kwargs))
        return _ORIGINAL_ASYNC_CLIENT(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", client)


async def test_localai_image_probe_uses_models_endpoint(monkeypatch):
    calls = []

    def respond(request):
        calls.append(str(request.url))
        return httpx.Response(200, json={"data": [{"id": "flux.1-dev-ggml"}]})

    _mock_client(monkeypatch, respond)
    result = await OpenAICompatibleImageAdapter().probe(_connection())

    assert result.reachable is True
    assert result.authenticated is True
    assert result.model_found is True
    assert result.readiness_state == "AVAILABLE"
    assert result.available_models == ("flux.1-dev-ggml",)
    assert calls == ["http://127.0.0.1:8080/v1/models"]


async def test_localai_image_probe_rejects_missing_model_and_clears_effective_capability(monkeypatch):
    """Negative control (e.g. LM Studio :1234 exposing only text models): must NOT declare image capability available."""
    def respond(request):
        return httpx.Response(
            200,
            json={"data": [{"id": "qwen4-35b-a3b-uncensored"}, {"id": "text-embedding-nomic"}]},
        )

    _mock_client(monkeypatch, respond)
    adapter = OpenAICompatibleImageAdapter()
    conn = _connection(base_url="http://127.0.0.1:1234/v1", upstream_model="flux2-klein-4b")
    result = await adapter.probe(conn)

    assert result.reachable is True
    assert result.authenticated is True
    assert result.model_found is False
    assert result.readiness_state == "UNAVAILABLE"
    assert result.error_code == "MODEL_NOT_FOUND"
    assert "qwen4-35b-a3b-uncensored" in result.available_models
    assert adapter.effective_capabilities(conn, "flux2-klein-4b", result).supported_capabilities == frozenset()


async def test_localai_image_probe_reports_external_blocked_when_unreachable(monkeypatch):
    def respond(request):
        raise httpx.ConnectError("connection refused")

    _mock_client(monkeypatch, respond)
    adapter = OpenAICompatibleImageAdapter()
    conn = _connection()
    result = await adapter.probe(conn)

    assert result.reachable is False
    assert result.model_found is False
    assert result.readiness_state == "EXTERNAL_BLOCKED"
    assert adapter.effective_capabilities(conn, conn.upstream_model, result).supported_capabilities == frozenset()


async def test_submit_sends_openai_image_request_and_keeps_credentials_out_of_body(monkeypatch):
    calls = []
    options = []

    def respond(request):
        calls.append(request)
        return httpx.Response(200, json={
            "created": 1,
            "data": [{"url": "http://127.0.0.1:8080/generated-images/result.png"}],
        })

    _mock_client(monkeypatch, respond, options)
    connection = _connection(api_key="local-private-key")
    request = ProviderRequest(
        operation_id="image:test-1",
        capability="image",
        model_id=connection.upstream_model,
        parameters={
            "prompt": "A cinematic character portrait",
            "size": "1024x1024",
            "negative_prompt": "blurry",
            "reference_images": ["https://assets.example.test/character.png"],
        },
    )

    adapter = OpenAICompatibleImageAdapter()
    submission = await adapter.submit(connection, request)
    delivery = await adapter.deliver(connection, submission.result)

    assert submission.status == "succeeded"
    assert delivery.assets[0].uri == "http://127.0.0.1:8080/generated-images/result.png"
    assert str(calls[0].url) == "http://127.0.0.1:8080/v1/images/generations"
    assert calls[0].headers["authorization"] == "Bearer local-private-key"
    payload = json.loads(calls[0].content)
    assert payload["model"] == "flux.1-dev-ggml"
    assert payload["size"] == "1024x1024"
    assert payload["negative_prompt"] == "blurry"
    assert payload["ref_images"] == ["https://assets.example.test/character.png"]
    assert "local-private-key" not in calls[0].content.decode()
    assert options[0]["trust_env"] is False


async def test_submit_accepts_base64_image_and_rejects_empty_response(monkeypatch):
    from base64 import b64encode

    encoded = b64encode(b"not-a-real-png-fixture").decode()

    def respond(request):
        return httpx.Response(200, json={"data": [{"b64_json": encoded}]})

    _mock_client(monkeypatch, respond)
    connection = _connection()
    request = ProviderRequest(
        operation_id="image:test-base64",
        capability="image",
        model_id=connection.upstream_model,
        parameters={"prompt": "test", "size": "512x512"},
    )
    result = await OpenAICompatibleImageAdapter().submit(connection, request)
    assert result.result.assets[0].uri == f"data:image/png;base64,{encoded}"

    def empty(request):
        return httpx.Response(200, json={"data": []})

    _mock_client(monkeypatch, empty)
    with pytest.raises(RuntimeError, match="no image"):
        await OpenAICompatibleImageAdapter().submit(connection, request)


async def test_submit_fails_closed_on_bad_size_and_provider_error(monkeypatch):
    adapter = OpenAICompatibleImageAdapter()
    connection = _connection()
    invalid = ProviderRequest(
        operation_id="image:bad-size",
        capability="image",
        model_id=connection.upstream_model,
        parameters={"prompt": "test", "size": "1K"},
    )
    with pytest.raises(ValueError, match="pixel dimension"):
        await adapter.submit(connection, invalid)

    def failed(request):
        return httpx.Response(400, json={"error": {"message": "unsupported image mode"}})

    _mock_client(monkeypatch, failed)
    valid = ProviderRequest(
        operation_id="image:provider-error",
        capability="image",
        model_id=connection.upstream_model,
        parameters={"prompt": "test", "size": "512x512"},
    )
    with pytest.raises(RuntimeError, match="HTTP 400"):
        await adapter.submit(connection, valid)


def test_registration_is_idempotent_and_exact():
    from app.services.localai_image_provider import register_openai_image_adapter
    from app.services.provider_adapters import resolve_provider_adapter

    first = register_openai_image_adapter()
    second = register_openai_image_adapter()
    assert first is second
    assert resolve_provider_adapter("openai", "openai", "image") is first
