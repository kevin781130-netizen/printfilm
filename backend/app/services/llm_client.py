"""OpenAI-compatible text model client routed through trusted provider adapters."""

from __future__ import annotations

import logging
import httpx as httpx  # Backward-compatible monkeypatch seam for existing integrations.
from typing import Any

from app.config import get_settings
from app.services.logical_model_router import (
    resolve_logical_model,
    resolve_logical_model_id,
    resolve_upstream_model,
)
from app.services.provider_adapters import (
    ProviderConnection,
    ProviderRequest,
    resolve_provider_request,
)
from app.services.openai_text_provider import (
    _message_content,
    build_chat_payload,
    register_openai_text_adapter,
)

logger = logging.getLogger(__name__)
DEFAULT_MAX_TOKENS = 32768

# Register only reviewed application code. Model packs cannot register adapters.
register_openai_text_adapter()


class LlmUnavailableError(RuntimeError):
    """文字 LLM 未配置或不可用。"""


def resolve_llm_api_key() -> str:
    key = (get_settings().openai_api_key or "").strip()
    if not key or key.lower() in {'dummy', 'placeholder', 'your-api-key'}:
        raise LlmUnavailableError(
            "未配置 OPENAI_API_KEY，无法调用文字模型。"
            "请在管理后台「系统设置 → 模型」填写 TokenFree API Key 并选择文本模型。"
        )
    return key


def resolve_llm_base_url() -> str:
    base = (get_settings().openai_base_url or "").strip().rstrip("/")
    return base or "https://api.openai.com/v1"


def _llm_extra_body(model: str) -> dict[str, Any]:
    mid = (model or "").strip().lower()
    if mid.startswith("kimi") or mid.startswith("deepseek"):
        return {"thinking": {"type": "disabled"}}
    return {}


def _resolve_chat_connection(model_id: str | None) -> ProviderConnection:
    settings = get_settings()
    try:
        resolve_upstream_model("text", model_id)
        logical_id = resolve_logical_model_id("text", model_id)
        route = resolve_logical_model("text", logical_id)
        if route is not None:
            return ProviderConnection.from_route(route)
        api_key = resolve_llm_api_key()
        model = (
            resolve_upstream_model("text", model_id) if model_id else settings.model_llm or ""
        ).strip()
        if not model:
            raise LlmUnavailableError(
                "未解析到可用文字模型。请在管理后台填写 TokenFree API Key，拉取并选择文本模型。"
            )
        return ProviderConnection(
            provider_id="legacy-environment",
            protocol="openai",
            api_format="openai",
            base_url=resolve_llm_base_url(),
            upstream_model=model,
            api_key=api_key,
        )
    except LlmUnavailableError:
        raise
    except ValueError as exc:
        raise LlmUnavailableError(str(exc)) from exc


def prepare_provider_request(
    system: str,
    user: str,
    *,
    temperature: float = 0.6,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    timeout: float = 300.0,
    response_format: dict[str, Any] | None = None,
    model_id: str | None = None,
    strict_output: bool = False,
) -> tuple[ProviderConnection, ProviderRequest]:
    connection = _resolve_chat_connection(model_id)
    parameters: dict[str, Any] = {
        "system": system,
        "user": user,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "timeout": timeout,
        "strict_output": strict_output,
    }
    if response_format:
        parameters["response_format"] = response_format
    request = ProviderRequest(
        operation_id=f"text:{connection.provider_id}:{connection.upstream_model}",
        capability="text",
        model_id=connection.upstream_model,
        parameters=parameters,
    )
    return connection, request


def prepare_chat_request(
    system: str,
    user: str,
    *,
    temperature: float = 0.6,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    response_format: dict[str, Any] | None = None,
    model_id: str | None = None,
) -> tuple[str, dict[str, str], dict[str, Any]]:
    """Backward-compatible OpenAI wire request builder for existing callers."""
    connection, request = prepare_provider_request(
        system,
        user,
        temperature=temperature,
        max_tokens=max_tokens,
        response_format=response_format,
        model_id=model_id,
    )
    headers = {"Content-Type": "application/json"}
    if connection.api_key:
        headers["Authorization"] = f"Bearer {connection.api_key}"
    return (
        f"{connection.base_url}/chat/completions",
        headers,
        build_chat_payload(connection, request),
    )


async def chat_completions(
    system: str,
    user: str,
    *,
    temperature: float = 0.6,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    timeout: float = 300.0,
    response_format: dict[str, Any] | None = None,
    model_id: str | None = None,
    strict_output: bool = False,
) -> str:
    connection, request = prepare_provider_request(
        system,
        user,
        temperature=temperature,
        max_tokens=max_tokens,
        timeout=timeout,
        response_format=response_format,
        model_id=model_id,
        strict_output=strict_output,
    )
    adapter, _ = resolve_provider_request(connection, request)
    logger.info(
        "调用文字 Provider adapter=%s model=%s provider=%s user_len=%s max_tokens=%s",
        adapter.adapter_id,
        connection.upstream_model,
        connection.provider_id,
        len(user or ""),
        max_tokens,
    )
    submission = await adapter.submit(connection, request)
    if submission.status != "succeeded" or submission.result is None:
        raise RuntimeError("文字 Provider 未返回同步完成结果")
    delivery = await adapter.deliver(connection, submission.result)
    logger.info("文字 Provider 返回 content_len=%s", len(delivery.text))
    return delivery.text
