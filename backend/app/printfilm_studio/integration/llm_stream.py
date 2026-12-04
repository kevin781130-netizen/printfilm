"""Stream text through the same selected provider adapter as non-streaming calls."""
from __future__ import annotations

import asyncio
import logging
from time import monotonic
from contextlib import aclosing
from collections.abc import AsyncIterator

from app.services.llm_client import DEFAULT_MAX_TOKENS, prepare_provider_request
from app.services.openai_text_provider import MAX_RESPONSE_CHARS as MAX_RESPONSE_CHARS
from app.services.provider_adapters import (
    ProviderOperationUnsupportedError,
    resolve_provider_request,
)

logger = logging.getLogger(__name__)
TEXT_WRITING_TIMEOUT = 180.0


async def _chat_completions_stream(
    system: str,
    user: str,
    *,
    model_id: str | None = None,
    temperature: float = 0.6,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    timeout: float = 300.0,
) -> AsyncIterator[str]:
    connection, request = prepare_provider_request(
        system,
        user,
        model_id=model_id,
        temperature=temperature,
        max_tokens=max_tokens,
        timeout=timeout,
    )
    adapter, features = resolve_provider_request(connection, request)
    if not features.supports_streaming:
        raise ProviderOperationUnsupportedError(adapter.adapter_id, "stream")
    async with aclosing(adapter.stream(connection, request)) as source:
        async for content in source:
            yield content


async def chat_completions_stream(
    system: str,
    user: str,
    *,
    model_id: str | None = None,
    temperature: float = 0.6,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    timeout: float = 300.0,
) -> AsyncIterator[str]:
    started, count = monotonic(), 0
    logger.info(
        "LLM stream start model=%s input_chars=%s timeout=%ss",
        model_id or "default",
        len(user),
        timeout,
    )
    try:
        async with asyncio.timeout(timeout):
            async with aclosing(
                _chat_completions_stream(
                    system,
                    user,
                    model_id=model_id,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    timeout=timeout,
                )
            ) as source:
                async for content in source:
                    if not count:
                        logger.info(
                            "LLM stream first content model=%s after=%.2fs",
                            model_id or "default",
                            monotonic() - started,
                        )
                    count += len(content)
                    yield content
        logger.info(
            "LLM stream complete model=%s chars=%s elapsed=%.2fs",
            model_id or "default",
            count,
            monotonic() - started,
        )
    except TimeoutError as exc:
        logger.warning(
            "LLM stream timeout model=%s chars=%s elapsed=%.2fs",
            model_id or "default",
            count,
            monotonic() - started,
        )
        raise RuntimeError(
            f"文字模型响应超时（{timeout:g}秒），请更换模型或缩短要求后重试"
        ) from exc
