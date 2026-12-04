"""OpenAI-compatible text provider adapter.

This adapter implements the existing chat-completions wire format only. Routing,
credentials, task admission, billing and delivery ownership remain in PrintFilm.
"""
from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Mapping
from time import monotonic
from typing import Any

import httpx

from app.services.provider_adapters import (
    ProviderAdapter,
    ProviderCapabilities,
    ProviderConnection,
    ProviderDelivery,
    ProviderProbeResult,
    ProviderRequest,
    ProviderResult,
    ProviderSubmission,
)

logger = logging.getLogger(__name__)
MAX_RESPONSE_CHARS = 2_000_000


def _headers(connection: ProviderConnection) -> dict[str, str]:
    result = {"Content-Type": "application/json"}
    if connection.api_key:
        result["Authorization"] = f"Bearer {connection.api_key}"
    return result


def _url(connection: ProviderConnection, suffix: str) -> str:
    return f"{connection.base_url.rstrip('/')}/{suffix.lstrip('/')}"


def _client_options(connection: ProviderConnection) -> dict[str, Any]:
    from app.services.local_text import loopback_request

    return {"trust_env": False} if loopback_request(connection.base_url) else {}


def build_chat_payload(
    connection: ProviderConnection, request: ProviderRequest, *, stream: bool = False
) -> dict[str, Any]:
    params = request.parameters
    system = params.get("system")
    user = params.get("user")
    if not isinstance(system, str) or not isinstance(user, str):
        raise ValueError("text provider request requires string system and user messages")
    try:
        temperature = float(params.get("temperature", 0.6))
        max_tokens = int(params.get("max_tokens", 32768))
        timeout = float(params.get("timeout", 300.0))
    except (TypeError, ValueError, OverflowError):
        raise ValueError("text provider temperature, max_tokens and timeout must be numeric") from None
    if max_tokens <= 0 or timeout <= 0:
        raise ValueError("text provider max_tokens and timeout must be positive")
    model = connection.upstream_model
    payload: dict[str, Any] = {
        "model": model,
        "temperature": 0.6 if model.casefold().startswith("kimi") else temperature,
        "max_tokens": max_tokens,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    }
    mid = model.casefold()
    if mid.startswith("kimi") or mid.startswith("deepseek"):
        payload["thinking"] = {"type": "disabled"}
    response_format = params.get("response_format")
    if response_format:
        if not isinstance(response_format, Mapping):
            raise ValueError("response_format must be a mapping")
        payload["response_format"] = dict(response_format)
    if stream:
        payload["stream"] = True
    return payload


def _message_content(data: Mapping[str, Any]) -> str:
    choices = data.get("choices") or []
    if not choices or not isinstance(choices[0], Mapping):
        return ""
    message = choices[0].get("message") or {}
    if not isinstance(message, Mapping):
        return ""
    content = message.get("content")
    if content:
        return str(content)
    return str(message.get("reasoning_content") or "")


def _response_data(response: httpx.Response, base_url: str) -> dict[str, Any]:
    if response.status_code >= 400:
        raise RuntimeError(f"LLM error {response.status_code}: {response.text[:800]}")
    body = (response.text or "").strip()
    if not body:
        raise RuntimeError(f"LLM 返回空响应体 (HTTP {response.status_code})")
    lowered = body[:256].lower()
    if lowered.startswith("<!doctype") or lowered.startswith("<html"):
        raise RuntimeError(
            "LLM 渠道 Base URL 配置错误（返回了网页 HTML 而非 API JSON）。"
            f"当前 base={base_url}，请检查模型渠道 Base URL 是否为 OpenAI 兼容 API 地址。"
        )
    try:
        data = response.json()
    except (json.JSONDecodeError, ValueError) as exc:
        raise RuntimeError(f"LLM 响应不是合法 JSON: {body[:200]}") from exc
    if not isinstance(data, dict):
        raise RuntimeError("LLM 响应 JSON 格式不正确")
    return data


def _parse_stream_event(raw: str) -> dict[str, Any]:
    try:
        data = json.loads(raw)
    except (ValueError, TypeError) as exc:
        raise RuntimeError("LLM 流式响应不是合法 JSON") from exc
    if not isinstance(data, dict) or data.get("error"):
        raise RuntimeError("LLM 流式服务返回错误")
    return data


async def _sse_data(response: httpx.Response) -> AsyncIterator[str]:
    lines: list[str] = []
    size = 0
    async for line in response.aiter_lines():
        if line.startswith("data:"):
            value = line[5:].removeprefix(" ")
            size += len(value)
            if size > MAX_RESPONSE_CHARS:
                raise RuntimeError("LLM 流式事件超过大小限制")
            lines.append(value)
        elif not line and lines:
            yield "\n".join(lines)
            lines, size = [], 0
    if lines:
        yield "\n".join(lines)


class OpenAICompatibleTextAdapter(ProviderAdapter):
    """Synchronous chat-completions and SSE streaming over an OpenAI-compatible endpoint."""

    adapter_id = "openai-compatible.text.v1"
    protocols = ("openai",)
    api_formats = ("openai",)
    supported_capabilities = ("text",)

    async def probe(self, connection: ProviderConnection) -> ProviderProbeResult:
        started = monotonic()
        try:
            async with httpx.AsyncClient(timeout=15.0, **_client_options(connection)) as client:
                response = await client.get(_url(connection, "models"), headers=_headers(connection))
            code = response.status_code
            return ProviderProbeResult(
                reachable=code < 500,
                authenticated=True if 200 <= code < 300 else False if code in {401, 403} else None,
                latency_ms=round((monotonic() - started) * 1000, 1),
                message="reachable" if code < 400 else f"HTTP {code}",
                error_code="" if code < 400 else f"HTTP_{code}",
            )
        except Exception as exc:  # noqa: BLE001
            return ProviderProbeResult(
                reachable=False,
                latency_ms=round((monotonic() - started) * 1000, 1),
                message=type(exc).__name__,
                error_code=type(exc).__name__,
            )

    def capabilities(
        self, connection: ProviderConnection, model_id: str
    ) -> ProviderCapabilities:
        if model_id.casefold() != connection.upstream_model.casefold():
            return ProviderCapabilities(supported_capabilities=frozenset())
        return ProviderCapabilities(
            supported_capabilities=frozenset({"text"}),
            supports_streaming=True,
        )

    async def submit(
        self, connection: ProviderConnection, request: ProviderRequest
    ) -> ProviderSubmission:
        payload = build_chat_payload(connection, request)
        timeout = float(request.parameters.get("timeout", 300.0))
        endpoint = _url(connection, "chat/completions")
        from app.services.tasks.upstream import observed_request

        async with httpx.AsyncClient(timeout=timeout, **_client_options(connection)) as client:
            response = await observed_request(
                client, "POST", endpoint, provider=connection.provider_id,
                headers=_headers(connection), json=payload,
            )
        data = _response_data(response, connection.base_url)
        choices = data.get("choices") or []
        choice = choices[0] if choices and isinstance(choices[0], Mapping) else {}
        message = choice.get("message") or {}
        if not isinstance(message, Mapping):
            message = {}
        finish_reason = choice.get("finish_reason")
        content = _message_content(data)
        if request.parameters.get("strict_output"):
            if finish_reason in {"length", "content_filter", "tool_calls"}:
                raise RuntimeError("模型未完成正文，请调整要求后重试")
            if not message.get("content"):
                raise RuntimeError("模型没有返回正文，请重试")
        usage = data.get("usage")
        result = ProviderResult(
            status="succeeded",
            text=content,
            usage=usage if isinstance(usage, Mapping) else {},
            metadata={
                "finish_reason": finish_reason,
                "response_id": str(data.get("id") or ""),
                "has_message_content": bool(message.get("content")),
            },
        )
        return ProviderSubmission(
            status="succeeded",
            result=result,
            metadata={"provider_id": connection.provider_id},
        )

    async def stream(
        self, connection: ProviderConnection, request: ProviderRequest
    ) -> AsyncIterator[str]:
        payload = build_chat_payload(connection, request, stream=True)
        timeout = float(request.parameters.get("timeout", 300.0))
        endpoint = _url(connection, "chat/completions")
        async with httpx.AsyncClient(timeout=timeout, **_client_options(connection)) as client:
            async with client.stream(
                "POST", endpoint, headers=_headers(connection), json=payload
            ) as response:
                if response.status_code >= 400:
                    raise RuntimeError(f"LLM 流式服务错误 HTTP {response.status_code}")
                if "application/json" in response.headers.get("content-type", ""):
                    body = bytearray()
                    async for part in response.aiter_bytes():
                        body.extend(part)
                        if len(body) > MAX_RESPONSE_CHARS:
                            raise RuntimeError("LLM 响应超过大小限制")
                    data = _parse_stream_event(body.decode("utf-8"))
                    choices = data.get("choices") or []
                    choice = choices[0] if choices and isinstance(choices[0], Mapping) else {}
                    message = choice.get("message") or {}
                    content = message.get("content") if isinstance(message, Mapping) else None
                    if choice.get("finish_reason") not in (None, "stop"):
                        raise RuntimeError("LLM 回复未完整结束，请缩短请求后重试")
                    if not isinstance(content, str) or not content:
                        raise RuntimeError("LLM 未返回正文")
                    yield content
                    return
                finished = False
                received = 0
                async for raw in _sse_data(response):
                    if raw.strip() == "[DONE]":
                        finished = True
                        break
                    data = _parse_stream_event(raw)
                    for choice in data.get("choices") or []:
                        if not isinstance(choice, Mapping) or choice.get("index", 0) != 0:
                            continue
                        reason = choice.get("finish_reason")
                        if reason is not None:
                            if reason != "stop":
                                raise RuntimeError("LLM 回复未完整结束，请缩短请求后重试")
                            finished = True
                        delta = choice.get("delta") or {}
                        content = delta.get("content") if isinstance(delta, Mapping) else None
                        if isinstance(content, str) and content:
                            received += len(content)
                            if received > MAX_RESPONSE_CHARS:
                                raise RuntimeError("LLM 回复超过大小限制")
                            yield content
                    if finished:
                        break
                if not finished:
                    raise RuntimeError("LLM 流式连接中断，回复未完整结束")
                if not received:
                    raise RuntimeError("LLM 未返回正文")

    async def deliver(
        self, connection: ProviderConnection, result: ProviderResult
    ) -> ProviderDelivery:
        if result.status != "succeeded":
            raise RuntimeError(f"OpenAI-compatible text result is not successful: {result.status}")
        return ProviderDelivery(text=result.text, assets=result.assets, metadata=dict(result.metadata))


def register_openai_text_adapter() -> OpenAICompatibleTextAdapter:
    from app.services.provider_adapters import provider_adapters, register_provider_adapter

    existing = next(
        (item for item in provider_adapters() if item.adapter_id == OpenAICompatibleTextAdapter.adapter_id),
        None,
    )
    if existing is not None:
        if not isinstance(existing, OpenAICompatibleTextAdapter):
            raise RuntimeError("OpenAI-compatible text adapter ID is owned by another implementation")
        return existing
    return register_provider_adapter(OpenAICompatibleTextAdapter())
