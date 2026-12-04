"""UNI-01A: configured local text is an isolated, fail-closed route."""
import json

import httpx
import pytest

from app.config import Settings
from app.schemas_routing import DefaultModels, LogicalModel, LogicalModelBinding, SystemModelChannel
from app.services import llm_client, model_settings
from app.services.logical_model_router import resolve_logical_model_candidates
from app.services.model_settings import RoutingSnapshot


@pytest.fixture
def local_text(monkeypatch):
    settings = Settings(_env_file=None, local_text_enabled=True,
        local_text_model="qwen/local-test", openai_api_key="cloud-secret",
        openai_base_url="https://cloud.invalid/v1")
    monkeypatch.setattr("app.config.get_settings", lambda: settings)
    monkeypatch.setattr(llm_client, "get_settings", lambda: settings)
    channel = SystemModelChannel(id="cloud", name="Cloud", base_url="https://cloud.invalid/v1",
        api_key="cloud-secret", has_api_key=True, models=["cloud-model"])
    old = RoutingSnapshot([channel], [LogicalModel(id="cloud-model", capability="text",
        bindings=[LogicalModelBinding(channel_id="cloud", upstream_model="cloud-model")])],
        DefaultModels(text_model="cloud-model"))
    monkeypatch.setattr(model_settings, "_routing_snapshot", old)
    return settings, old


def test_overlay_does_not_mutate_saved_snapshot(local_text):
    settings, old = local_text
    snapshot = model_settings.get_routing_snapshot()
    assert snapshot.default_models.text_model == "cloud-model"
    # Provider-scoped local IDs avoid collisions with an existing cloud model ID.
    assert {m.id for m in snapshot.logical_models} == {f"local:{settings.local_text_model}", "cloud-model"}
    assert old.default_models.text_model == "cloud-model"
    assert len(old.channels) == 1
    cloud = resolve_logical_model_candidates("text", "cloud-model")
    assert len(cloud) == 1
    assert cloud[0].channel_id == "cloud"


@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("key", ["", "local-secret"])
async def test_local_request_never_uses_cloud_credentials(local_text, monkeypatch, streaming, key):
    settings, _ = local_text
    settings.local_text_api_key = key
    requests = []
    original = httpx.AsyncClient

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": "ok"}}]})

    def client(**kwargs):
        assert kwargs["trust_env"] is False
        return original(transport=httpx.MockTransport(respond), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", client)
    if streaming:
        from app.printfilm_studio.integration.llm_stream import chat_completions_stream
        result = "".join([chunk async for chunk in chat_completions_stream(
            "system", "user", model_id=f"local:{settings.local_text_model}")])
    else:
        result = await llm_client.chat_completions(
            "system", "user", model_id=f"local:{settings.local_text_model}")
    assert result == "ok"
    assert len(requests) == 1
    assert str(requests[0].url) == "http://127.0.0.1:1234/v1/chat/completions"
    assert json.loads(requests[0].content)["model"] == settings.local_text_model
    assert requests[0].headers.get("authorization") == ("Bearer " + key if key else None)


@pytest.mark.parametrize("base", ["https://cloud.invalid/v1", "http://localhost:1234/v1?x=1",
    "http://localhost:1234@cloud.invalid/v1", "http://127.0.0.1:1234/other"])
def test_invalid_endpoint_fails_closed(local_text, base):
    settings, _ = local_text
    settings.local_text_base_url = base
    with pytest.raises(llm_client.LlmUnavailableError):
        llm_client.prepare_chat_request("system", "user")


def test_wrong_or_empty_model_fails_closed(local_text):
    settings, _ = local_text
    with pytest.raises(llm_client.LlmUnavailableError):
        llm_client.prepare_chat_request("system", "user", model_id="not-configured-model")
    settings.local_text_model = ""
    with pytest.raises(llm_client.LlmUnavailableError):
        llm_client.prepare_chat_request("system", "user")


def test_disabled_mode_keeps_original_route(local_text):
    settings, old = local_text
    settings.local_text_enabled = False
    assert model_settings.get_routing_snapshot() is old
    url, headers, payload = llm_client.prepare_chat_request("system", "user")
    assert url == "https://cloud.invalid/v1/chat/completions"
    assert headers["Authorization"] == "Bearer cloud-secret"
    assert payload["model"] == "cloud-model"
