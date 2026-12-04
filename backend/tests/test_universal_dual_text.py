"""UNI-01B: explicit cloud selection with isolated credentials and model discovery."""
import json
import httpx
import pytest

from app.config import Settings
from app.schemas_routing import DefaultModels, LogicalModel, LogicalModelBinding, SystemModelChannel
from app.services import llm_client, model_settings
from app.services.model_settings import RoutingSnapshot
from app.services.media_model_presets import current_model_selection
from app.services.upstream_model_catalog import list_upstream_models


@pytest.fixture
def dual(monkeypatch):
    settings = Settings(_env_file=None, local_text_enabled=True,
        local_text_model="kimi-local", local_text_api_key="local-key",
        cloud_text_enabled=True, cloud_text_base_url="https://provider.invalid/v1",
        cloud_text_model="kimi-local", cloud_text_api_key="custom-key",
        openai_api_key="legacy-key", openai_base_url="https://legacy.invalid/v1")
    monkeypatch.setattr("app.config.get_settings", lambda: settings)
    monkeypatch.setattr(llm_client, "get_settings", lambda: settings)
    monkeypatch.setattr(model_settings, "get_settings", lambda: settings)
    channel = SystemModelChannel(id="tokenfree", name="Legacy", base_url="https://legacy.invalid/v1",
        api_key="legacy-key", has_api_key=True, models=["legacy-model"])
    snapshot = RoutingSnapshot([channel], [LogicalModel(id="legacy-model", capability="text",
        bindings=[LogicalModelBinding(channel_id="tokenfree", upstream_model="legacy-model")])],
        DefaultModels(text_model="legacy-model"))
    monkeypatch.setattr(model_settings, "_routing_snapshot", snapshot)
    return settings, snapshot


def test_default_local_explicit_cloud_same_upstream_id(dual):
    settings, snapshot = dual
    runtime = model_settings.get_routing_snapshot()
    assert runtime.default_models.text_model == "local:kimi-local"
    assert {m.id for m in runtime.logical_models} == {"local:kimi-local", "cloud:kimi-local"}
    assert snapshot.default_models.text_model == "legacy-model"
    assert current_model_selection("text", "kimi-local") == "kimi-local"
    local = llm_client.prepare_chat_request("system", "user")
    cloud = llm_client.prepare_chat_request("system", "user", model_id="cloud:kimi-local")
    assert local[0] == "http://127.0.0.1:1234/v1/chat/completions"
    assert local[1]["Authorization"] == "Bearer local-key"
    assert cloud[0] == "https://provider.invalid/v1/chat/completions"
    assert cloud[1]["Authorization"] == "Bearer custom-key"
    assert cloud[2]["model"] == "kimi-local"


def test_legacy_requires_explicit_opt_in_and_selection(dual):
    settings, _ = dual
    with pytest.raises(llm_client.LlmUnavailableError):
        llm_client.prepare_chat_request("s", "u", model_id="legacy-model")
    settings.universal_text_include_tokenfree = True
    route = llm_client.prepare_chat_request("s", "u", model_id="legacy-model")
    assert route[0] == "https://legacy.invalid/v1/chat/completions"
    assert route[1]["Authorization"] == "Bearer legacy-key"
    assert llm_client.prepare_chat_request("s", "u")[0] == "https://legacy.invalid/v1/chat/completions"


def test_cloud_only_default_and_no_unknown_fallback(dual):
    settings, _ = dual
    settings.local_text_enabled = False
    assert llm_client.prepare_chat_request("s", "u")[0] == "https://provider.invalid/v1/chat/completions"
    with pytest.raises(llm_client.LlmUnavailableError):
        llm_client.prepare_chat_request("s", "u", model_id="missing")


@pytest.mark.parametrize("endpoint", ["http://provider.invalid/v1",
    "https://user:password@provider.invalid/v1", "https://provider.invalid/v1?x=1"])
def test_invalid_cloud_configuration_rejected(dual, endpoint):
    settings, _ = dual
    settings.cloud_text_base_url = endpoint
    with pytest.raises(llm_client.LlmUnavailableError):
        llm_client.prepare_chat_request("s", "u")


@pytest.mark.parametrize("streaming", [False, True])
async def test_failed_local_does_not_call_cloud(dual, monkeypatch, streaming):
    requests = []
    original = httpx.AsyncClient
    def respond(request):
        requests.append(str(request.url))
        return httpx.Response(503, text="offline")
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original(
        transport=httpx.MockTransport(respond), **kw))
    with pytest.raises(RuntimeError):
        if streaming:
            from app.printfilm_studio.integration.llm_stream import chat_completions_stream
            _ = [chunk async for chunk in chat_completions_stream("s", "u")]
        else:
            await llm_client.chat_completions("s", "u")
    assert requests == ["http://127.0.0.1:1234/v1/chat/completions"]


async def test_local_discovery_no_auth_no_pricing_no_override(dual, monkeypatch):
    settings, _ = dual
    settings.local_text_api_key = ""
    requests = []
    original = httpx.AsyncClient
    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={"data": [{"id": "available-model"}]})
    def client(**kw):
        assert kw.get("trust_env") is False
        return original(transport=httpx.MockTransport(respond), **kw)
    async def unexpected_pricing():
        pytest.fail("configured channel must not fetch TokenFree pricing")
    monkeypatch.setattr(httpx, "AsyncClient", client)
    monkeypatch.setattr("app.services.tokenfree_pricing.ensure_official_rates", unexpected_pricing)
    result = await list_upstream_models(channel_id="universal-local-text", capability="text")
    assert result == [{"id":"available-model", "label":"available-model",
                       "capability":"text", "verification":"UNVERIFIED"}]
    assert str(requests[0].url) == "http://127.0.0.1:1234/v1/models"
    assert requests[0].headers.get("authorization") is None
    with pytest.raises(RuntimeError):
        await list_upstream_models(channel_id="universal-local-text",
                                   base_url="https://wrong.invalid/v1")
    assert len(requests) == 1
