from __future__ import annotations

import json

import httpx
import pytest

from app.config import Settings
from app.schemas_routing import DefaultModels
from app.services import llm_client, model_settings
from app.services.model_settings import RoutingSnapshot
from app.services.openai_text_provider import OpenAICompatibleTextAdapter
from app.services.provider_adapters import ProviderConnection, ProviderRequest, resolve_provider_adapter, resolve_provider_request


@pytest.fixture
def configured_text(monkeypatch):
    settings = Settings(
        _env_file=None,
        local_text_enabled=True,
        local_text_model="qwen-local",
        local_text_api_key="local-secret",
        cloud_text_enabled=True,
        cloud_text_base_url="https://cloud.example.test/v1",
        cloud_text_model="qwen-local",
        cloud_text_api_key="cloud-secret",
    )
    monkeypatch.setattr("app.config.get_settings", lambda: settings)
    monkeypatch.setattr(llm_client, "get_settings", lambda: settings)
    monkeypatch.setattr(model_settings, "get_settings", lambda: settings)
    monkeypatch.setattr(
        model_settings, "_routing_snapshot", RoutingSnapshot([], [], DefaultModels())
    )
    return settings


def _mock_client(monkeypatch, handler):
    original = httpx.AsyncClient

    def client(**kwargs):
        return original(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", client)


@pytest.mark.parametrize(
    ("model_id", "expected_url", "expected_key"),
    [
        ("local:qwen-local", "http://127.0.0.1:1234/v1/chat/completions", "Bearer local-secret"),
        ("cloud:qwen-local", "https://cloud.example.test/v1/chat/completions", "Bearer cloud-secret"),
    ],
)
async def test_nonstreaming_uses_exact_selected_provider_without_credential_leak(
    configured_text, monkeypatch, model_id, expected_url, expected_key
):
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-test",
                "choices": [
                    {"finish_reason": "stop", "message": {"content": "provider-ready"}}
                ],
                "usage": {"total_tokens": 12},
            },
        )

    _mock_client(monkeypatch, respond)
    result = await llm_client.chat_completions("system", "user", model_id=model_id)
    assert result == "provider-ready"
    assert len(calls) == 1
    assert str(calls[0].url) == expected_url
    assert calls[0].headers.get("authorization") == expected_key
    body = json.loads(calls[0].content)
    assert body["model"] == "qwen-local"
    assert "local-secret" not in calls[0].content.decode()
    assert "cloud-secret" not in calls[0].content.decode()


async def test_local_failure_never_retries_against_configured_cloud(configured_text, monkeypatch):
    calls = []

    def respond(request):
        calls.append(str(request.url))
        return httpx.Response(503, text="local unavailable")

    _mock_client(monkeypatch, respond)
    with pytest.raises(RuntimeError, match="503"):
        await llm_client.chat_completions("system", "user")
    assert calls == ["http://127.0.0.1:1234/v1/chat/completions"]


async def test_streaming_uses_the_same_selected_provider_adapter(configured_text, monkeypatch):
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=(
                b'data: {"choices":[{"index":0,"delta":{"content":"hello "},"finish_reason":null}]}\n\n'
                b'data: {"choices":[{"index":0,"delta":{"content":"world"},"finish_reason":null}]}\n\n'
                b'data: {"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\n'
                b"data: [DONE]\n\n"
            ),
        )

    _mock_client(monkeypatch, respond)
    from app.printfilm_studio.integration.llm_stream import chat_completions_stream

    result = "".join(
        [
            chunk
            async for chunk in chat_completions_stream(
                "system", "user", model_id="cloud:qwen-local"
            )
        ]
    )
    assert result == "hello world"
    assert len(calls) == 1
    assert str(calls[0].url) == "https://cloud.example.test/v1/chat/completions"
    assert calls[0].headers.get("authorization") == "Bearer cloud-secret"
    assert json.loads(calls[0].content)["stream"] is True


async def test_streaming_rejects_incomplete_or_reasoning_only_json_response(
    configured_text, monkeypatch
):
    def respond(request):
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            json={
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"content": "", "reasoning_content": "private reasoning"},
                    }
                ]
            },
        )

    _mock_client(monkeypatch, respond)
    from app.printfilm_studio.integration.llm_stream import chat_completions_stream

    with pytest.raises(RuntimeError, match="未返回正文"):
        _ = [
            chunk
            async for chunk in chat_completions_stream(
                "system", "user", model_id="cloud:qwen-local"
            )
        ]


async def test_strict_output_rejects_truncated_provider_response(configured_text, monkeypatch):
    def respond(request):
        return httpx.Response(
            200,
            json={
                "choices": [
                    {"finish_reason": "length", "message": {"content": "partial"}}
                ]
            },
        )

    _mock_client(monkeypatch, respond)
    with pytest.raises(RuntimeError, match="未完成正文"):
        await llm_client.chat_completions(
            "system", "user", model_id="cloud:qwen-local", strict_output=True
        )


async def test_provider_probe_reports_endpoint_and_auth_state(configured_text, monkeypatch):
    def respond(request):
        assert str(request.url) == "https://cloud.example.test/v1/models"
        assert request.headers.get("authorization") == "Bearer cloud-secret"
        return httpx.Response(200, json={"data": [{"id": "qwen-local"}]})

    _mock_client(monkeypatch, respond)
    connection = ProviderConnection(
        provider_id="universal-cloud-text",
        protocol="openai",
        api_format="openai",
        base_url="https://cloud.example.test/v1",
        upstream_model="qwen-local",
        api_key="cloud-secret",
    )
    adapter = resolve_provider_adapter("openai", "openai", "text")
    assert isinstance(adapter, OpenAICompatibleTextAdapter)
    result = await adapter.probe(connection)
    assert result.reachable is True
    assert result.authenticated is True


def test_openai_text_adapter_declares_text_only_capability(configured_text):
    adapter = resolve_provider_adapter("openai", "openai", "text")
    connection = ProviderConnection(
        provider_id="local",
        protocol="openai",
        api_format="openai",
        base_url="http://127.0.0.1:1234/v1",
        upstream_model="qwen-local",
    )
    request = ProviderRequest(
        operation_id="text-op",
        capability="text",
        model_id="qwen-local",
    )
    _, features = resolve_provider_request(connection, request)
    assert features.supported_capabilities == frozenset({"text"})
    assert features.supports_streaming is True
    assert adapter.supported_capabilities == ("text",)
    with pytest.raises(Exception):
        resolve_provider_adapter("openai", "openai", "3d")

@pytest.mark.asyncio
async def test_agent_tool_cycle_runs_through_selected_provider_sse_adapter(configured_text, monkeypatch):
    """The real SSE adapter feeds a tool call, tool result, and second model turn."""
    from functools import partial

    from app.printfilm_studio.agent.runtime import iter_agent_turn
    from app.printfilm_studio.integration.llm_stream import chat_completions_stream

    class MemoryCanvas:
        def __init__(self):
            self.document = {"nodes": [], "edges": [], "viewport": {"x": 0, "y": 0, "zoom": 1}}
            self.version = 1

        async def load(self):
            return self.document, self.version

        async def save(self, document):
            self.document = document
            self.version += 1
            return self.version

    def sse_response(content):
        frames = []
        for offset in range(0, len(content), 13):
            event = {
                "choices": [{
                    "index": 0,
                    "delta": {"content": content[offset:offset + 13]},
                    "finish_reason": None,
                }]
            }
            frames.append("data: " + json.dumps(event, ensure_ascii=False))
        frames.append("data: " + json.dumps({
            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]
        }))
        frames.append("data: [DONE]")
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content="\n\n".join(frames) + "\n\n",
        )

    tool_call = json.dumps({
        "tool": "add_canvas_node",
        "input": {
            "type": "script",
            "label": "整合測試劇本",
            "text": "第一場：角色進入房間。",
        },
    }, ensure_ascii=False)
    calls = []

    def respond(request):
        body = json.loads(request.content)
        calls.append((request, body))
        assert body["stream"] is True
        assert body["model"] == "qwen-local"
        if len(calls) == 1:
            return sse_response(tool_call)
        if len(calls) == 2:
            return sse_response("劇本節點已建立。")
        raise AssertionError("Agent made an unexpected extra provider request")

    _mock_client(monkeypatch, respond)
    canvas = MemoryCanvas()
    events = [
        event async for event in iter_agent_turn(
            view={"id": 1, "title": "Provider E2E", "description": "", "workflow": "canvas"},
            canvas=canvas,
            prompt="在畫布新增一個劇本節點",
            enabled_tools=["add_canvas_node"],
            stream=partial(
                chat_completions_stream,
                model_id="cloud:qwen-local",
                timeout=10,
            ),
        )
    ]

    assert len(calls) == 2
    assert str(calls[0][0].url) == "https://cloud.example.test/v1/chat/completions"
    assert calls[0][0].headers.get("authorization") == "Bearer cloud-secret"
    assert "在畫布新增一個劇本節點" in calls[0][1]["messages"][1]["content"]
    assert "工具 add_canvas_node 结果" in calls[1][1]["messages"][1]["content"]

    lifecycle = [event for event in events if event["type"] in {"tool_start", "tool_result", "canvas_updated"}]
    assert [event["type"] for event in lifecycle] == ["tool_start", "tool_result", "canvas_updated"]
    assert lifecycle[1]["ok"] is True
    assert canvas.version == 2
    assert canvas.document["nodes"][0]["data"]["text"] == "第一場：角色進入房間。"

    visible = "".join(event.get("content", "") for event in events if event["type"] == "message_delta")
    assert visible == "劇本節點已建立。"
    assert '"tool"' not in visible and '"input"' not in visible
