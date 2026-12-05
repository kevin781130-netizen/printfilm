"""Opt-in real LM Studio + PrintFilm Agent acceptance test.

Run from backend after configuring LOCAL_TEXT_ENABLED, LOCAL_TEXT_BASE_URL,
LOCAL_TEXT_MODEL and optional LOCAL_TEXT_API_KEY in the backend environment:

    $env:RUN_LIVE_LOCAL_AGENT_ACCEPTANCE = "1"
    python -m pytest -q tests/test_live_local_agent_acceptance.py -s

This test contacts only the explicitly configured local text endpoint. It does
not submit image/video jobs or call a cloud provider. Normal CI skips it.
"""
from __future__ import annotations

import os
from typing import Any

import pytest


pytestmark = pytest.mark.skipif(
    os.getenv("RUN_LIVE_LOCAL_AGENT_ACCEPTANCE") != "1",
    reason="requires an operator-enabled live LM Studio endpoint",
)


class _MemoryCanvas:
    """In-memory canvas so live Agent acceptance cannot modify a real project."""

    def __init__(self) -> None:
        self.document: dict[str, Any] = {
            "nodes": [],
            "edges": [],
            "viewport": {"x": 0, "y": 0, "zoom": 1},
        }
        self.version = 1

    async def load(self):
        return self.document, self.version

    async def save(self, document):
        self.document = document
        self.version += 1
        return self.version


@pytest.mark.asyncio
async def test_live_local_lm_studio_text_and_agent_tool_loop():
    from app.printfilm_studio.agent.runtime import iter_agent_turn
    from app.printfilm_studio.integration.llm_stream import chat_completions_stream
    from app.services.llm_client import chat_completions
    from app.services.local_text import local_text_channel, local_text_model
    from app.services.provider_adapters import ProviderConnection, resolve_provider_adapter

    channel = local_text_channel()
    assert channel is not None, (
        "LOCAL_TEXT_ENABLED must be true and LOCAL_TEXT_MODEL must contain "
        "the exact model ID served by LM Studio"
    )
    logical_model = local_text_model(channel)
    model_id = logical_model.id
    connection = ProviderConnection(
        provider_id=channel.id,
        protocol=channel.protocol,
        api_format="openai",
        base_url=channel.base_url,
        upstream_model=channel.models[0],
        api_key=channel.api_key or "",
    )

    adapter = resolve_provider_adapter("openai", "openai", "text")
    probe = await adapter.probe(connection)
    assert probe.reachable is True and probe.error_code == "", (
        f"LM Studio /v1/models probe failed: {probe.message} "
        f"({probe.error_code or 'no error code'})"
    )

    reply = await chat_completions(
        "You are a local inference acceptance probe. Reply briefly.",
        "Reply with a short confirmation that the local model is responding.",
        model_id=model_id,
        max_tokens=128,
        timeout=120,
    )
    assert isinstance(reply, str) and reply.strip(), "local non-streaming inference returned no text"

    provider_turns: list[str] = []

    async def local_stream(system: str, user: str):
        provider_turns.append("stream")
        async for chunk in chat_completions_stream(
            system,
            user,
            model_id=model_id,
            max_tokens=2048,
            timeout=180,
        ):
            yield chunk

    async def local_complete(system: str, user: str) -> str:
        provider_turns.append("complete")
        return await chat_completions(
            system,
            user,
            model_id=model_id,
            max_tokens=2048,
            timeout=180,
        )

    canvas = _MemoryCanvas()
    events = [
        event
        async for event in iter_agent_turn(
            view={
                "id": 1,
                "title": "Live LM Studio acceptance",
                "description": "Ephemeral in-memory test canvas",
                "workflow": "canvas",
            },
            canvas=canvas,
            prompt=(
                "请立即只调用 add_canvas_node，创建一个 script 节点。"
                "type 必须是 script，label 必须是 LIVE LOCAL ACCEPTANCE，"
                "text 必须包含唯一标记 LOCAL_AGENT_TOOL_LOOP_OK。"
                "只创建一次，不要提交图片或视频任务。"
            ),
            enabled_tools=["add_canvas_node"],
            required_tool="add_canvas_node",
            stream=local_stream,
            complete=local_complete,
        )
    ]

    starts = [
        event for event in events
        if event.get("type") == "tool_start" and event.get("tool") == "add_canvas_node"
    ]
    results = [
        event for event in events
        if event.get("type") == "tool_result" and event.get("tool") == "add_canvas_node"
    ]
    assert starts, "local model did not issue the required add_canvas_node tool call"
    assert results and results[-1].get("ok") is True, (
        f"Agent tool execution failed: {results[-1] if results else 'no tool result'}"
    )
    assert any(event.get("type") == "canvas_updated" for event in events), (
        "Agent tool succeeded without emitting canvas_updated"
    )
    assert len(provider_turns) >= 2, (
        "expected a second local-model turn after the tool result; "
        f"observed provider turns: {provider_turns}"
    )
    assert len(canvas.document["nodes"]) == 1, "Agent did not create exactly one canvas node"
    node_data = canvas.document["nodes"][0].get("data") or {}
    assert "LOCAL_AGENT_TOOL_LOOP_OK" in str(node_data.get("text") or ""), (
        "created canvas node does not contain the acceptance marker"
    )
