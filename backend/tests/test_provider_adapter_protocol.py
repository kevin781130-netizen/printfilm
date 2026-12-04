from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from app.services.provider_adapters import (
    ProviderAdapter,
    ProviderAdapterRegistry,
    ProviderAdapterRequiredError,
    ProviderAsset,
    ProviderCapabilities,
    ProviderConnection,
    ProviderDelivery,
    ProviderProbeResult,
    ProviderRequest,
    ProviderResult,
    ProviderSubmission,
    ProviderOperationUnsupportedError,
)


class FakeOpenAITextAdapter(ProviderAdapter):
    adapter_id = "test.openai.text.v1"
    protocols = ("openai",)
    api_formats = ("openai",)
    supported_capabilities = ("text",)

    async def probe(self, connection):
        return ProviderProbeResult(reachable=True, authenticated=True, latency_ms=2.5)

    def capabilities(self, connection, model_id):
        return ProviderCapabilities(
            supported_capabilities=frozenset({"text"}),
            supports_polling=True,
            supports_cancel=True,
        )

    async def submit(self, connection, request):
        return ProviderSubmission(status="queued", provider_task_id="provider-task-1")

    async def poll(self, connection, provider_task_id):
        return ProviderResult(status="succeeded", provider_task_id=provider_task_id, text="ready")

    async def cancel(self, connection, provider_task_id):
        return ProviderResult(status="cancelled", provider_task_id=provider_task_id)

    async def deliver(self, connection, result):
        return ProviderDelivery(text=result.text, assets=result.assets)


class FakeOpenAIImageAdapter(FakeOpenAITextAdapter):
    adapter_id = "test.openai.image.v1"
    supported_capabilities = ("image",)

    def capabilities(self, connection, model_id):
        return ProviderCapabilities(supported_capabilities=frozenset({"image"}))


class FakeWrongCapabilityAdapter(FakeOpenAITextAdapter):
    adapter_id = "test.openai.wrong-capability.v1"
    supported_capabilities = ("text",)

    def capabilities(self, connection, model_id):
        return ProviderCapabilities(supported_capabilities=frozenset({"image"}))


class FakeUnimplementedPollingAdapter(FakeOpenAITextAdapter):
    adapter_id = "test.openai.unimplemented-poll.v1"
    supported_capabilities = ("text",)

    async def poll(self, connection, provider_task_id):
        return await super().poll(connection, provider_task_id)

    def capabilities(self, connection, model_id):
        return ProviderCapabilities(
            supported_capabilities=frozenset({"text"}),
            supports_polling=True,
        )


class FakeStreamingClaimAdapter(FakeOpenAITextAdapter):
    adapter_id = "test.openai.text.streaming-claim.v1"

    def capabilities(self, connection, model_id):
        return ProviderCapabilities(
            supported_capabilities=frozenset({"text"}),
            supports_streaming=True,
        )


class FakeSyncAdapter(ProviderAdapter):
    adapter_id = "test.openai.sync.v1"
    protocols = ("openai-sync",)
    api_formats = ("openai",)
    supported_capabilities = ("text",)

    async def probe(self, connection):
        return ProviderProbeResult(reachable=True)

    def capabilities(self, connection, model_id):
        return ProviderCapabilities(supported_capabilities=frozenset({"text"}))

    async def submit(self, connection, request):
        result = ProviderResult(status="succeeded", text="synchronous")
        return ProviderSubmission(status="succeeded", result=result)

    async def deliver(self, connection, result):
        return ProviderDelivery(text=result.text)


def _connection(**overrides):
    values = {
        "provider_id": "lm-studio",
        "protocol": "openai",
        "api_format": "openai",
        "base_url": "http://127.0.0.1:1234/v1",
        "upstream_model": "qwen-local",
        "api_key": "private-test-secret",
    }
    values.update(overrides)
    return ProviderConnection(**values)


def test_provider_connection_hides_secret_from_repr_and_public_metadata():
    connection = _connection()
    assert "private-test-secret" not in repr(connection)
    assert "private-test-secret" not in str(connection.public_metadata())
    assert connection.public_metadata()["provider_id"] == "lm-studio"


def test_provider_connection_can_be_created_from_a_pinned_route():
    route = SimpleNamespace(
        channel_id="cloud-a", protocol="openai", api_format="openai",
        base_url="https://api.example.test/v1", upstream_model="model-a", api_key="route-secret",
    )
    connection = ProviderConnection.from_route(route)
    assert connection.provider_id == "cloud-a"
    assert connection.upstream_model == "model-a"
    assert "route-secret" not in repr(connection)


@pytest.mark.parametrize("url", [
    "http://api.example.test/v1",
    "https://user:pass@api.example.test/v1",
    "https://api.example.test/v1?token=secret",
    "https://api.example.test/v1#fragment",
])
def test_provider_connection_rejects_unsafe_endpoint_urls(url):
    with pytest.raises(ValueError):
        _connection(base_url=url)


def test_provider_connection_requires_concrete_protocol():
    with pytest.raises(ValueError, match="resolved"):
        _connection(protocol="auto")


def test_registry_resolves_only_exact_protocol_format_and_capability():
    registry = ProviderAdapterRegistry()
    adapter = registry.register(FakeOpenAITextAdapter())
    assert registry.resolve("openai", "openai", "text") is adapter
    with pytest.raises(ProviderAdapterRequiredError) as error:
        registry.resolve("openai", "openai", "video")
    assert error.value.code == "PROVIDER_ADAPTER_REQUIRED"
    with pytest.raises(ProviderAdapterRequiredError):
        registry.resolve("anthropic", "openai", "text")
    with pytest.raises(ProviderAdapterRequiredError):
        registry.resolve("auto", "openai", "text")


def test_registry_rejects_duplicate_adapter_ids_and_route_collisions():
    registry = ProviderAdapterRegistry()
    registry.register(FakeOpenAITextAdapter())
    with pytest.raises(ValueError, match="already registered"):
        registry.register(FakeOpenAITextAdapter())

    class Collision(FakeOpenAITextAdapter):
        adapter_id = "test.openai.text.collision"

    with pytest.raises(ValueError, match="route already registered"):
        registry.register(Collision())


def test_adapter_capabilities_cannot_exceed_reviewed_declaration():
    registry = ProviderAdapterRegistry()
    registry.register(FakeWrongCapabilityAdapter())
    with pytest.raises(ValueError, match="cannot claim undeclared"):
        registry.resolve_request(
            _connection(),
            ProviderRequest(operation_id="op-1", capability="text", model_id="qwen-local"),
        )


def test_adapter_cannot_claim_streaming_without_a_stream_implementation():
    registry = ProviderAdapterRegistry()
    registry.register(FakeStreamingClaimAdapter())
    with pytest.raises(ValueError, match="streaming support"):
        registry.resolve_request(
            _connection(),
            ProviderRequest(operation_id="op-stream", capability="text", model_id="qwen-local"),
        )


def test_request_must_match_pinned_upstream_model():
    registry = ProviderAdapterRegistry()
    registry.register(FakeOpenAITextAdapter())
    with pytest.raises(ValueError, match="does not match"):
        registry.resolve_request(
            _connection(),
            ProviderRequest(operation_id="op-1", capability="text", model_id="different-model"),
        )


def test_sync_adapter_does_not_need_poll_or_cancel():
    registry = ProviderAdapterRegistry()
    adapter = registry.register(FakeSyncAdapter())
    connection = _connection(protocol="openai-sync")
    request = ProviderRequest(operation_id="op-2", capability="text", model_id="qwen-local")
    resolved, features = registry.resolve_request(connection, request)
    assert resolved is adapter
    assert features.supports_polling is False
    submission = asyncio.run(adapter.submit(connection, request))
    assert submission.status == "succeeded"
    assert submission.result.text == "synchronous"


def test_async_adapter_lifecycle_submit_poll_cancel_and_deliver():
    registry = ProviderAdapterRegistry()
    adapter = registry.register(FakeOpenAITextAdapter())
    connection = _connection()
    request = ProviderRequest(
        operation_id="op-3", capability="text", model_id="qwen-local",
        parameters={"prompt": "hello"}, idempotency_key="op-3",
    )
    resolved, features = registry.resolve_request(connection, request)
    assert resolved is adapter
    assert features.supports_polling and features.supports_cancel

    async def exercise():
        probe = await adapter.probe(connection)
        submission = await adapter.submit(connection, request)
        result = await adapter.poll(connection, submission.provider_task_id)
        delivery = await adapter.deliver(connection, result)
        cancelled = await adapter.cancel(connection, submission.provider_task_id)
        return probe, submission, result, delivery, cancelled

    probe, submission, result, delivery, cancelled = asyncio.run(exercise())
    assert probe.reachable is True
    assert submission.status == "queued"
    assert result.status == "succeeded"
    assert delivery.text == "ready"
    assert cancelled.status == "cancelled"


def test_default_registry_registers_only_the_implemented_text_adapter():
    from app.services import llm_client  # noqa: F401
    from app.services.provider_adapters import resolve_provider_adapter

    assert resolve_provider_adapter("openai", "openai", "text").adapter_id == "openai-compatible.text.v1"
    with pytest.raises(ProviderAdapterRequiredError):
        resolve_provider_adapter("openai", "openai", "video")


def test_unsupported_optional_lifecycle_operations_fail_closed():
    with pytest.raises(ProviderOperationUnsupportedError):
        asyncio.run(FakeSyncAdapter().poll(_connection(protocol="openai-sync"), "task-id"))
