"""P2-05 Engine lifecycle hook wiring for production startup.

Registers explicit load/unload hooks on the single authoritative GpuLeaseManager
for local inference engines (local-video, localai-image) at application startup
before GPU lease recovery runs.

Invariants:
- No silent no-op default: if FILMPRINT_ENGINE_HOOK_URL is not configured,
  hooks fail closed with EngineHookNotConfiguredError (ENGINE_HOOK_NOT_CONFIGURED)
  so unverified residency or fabricated handoff is NEVER reported as success.
- HTTP delegation sends distinct action ("load" vs "unload") payloads, validates
  HTTP 2xx and response {"ok": true}, keeps auth tokens strictly in headers, and
  propagates failures so GpuLeaseManager preserves original lease ownership.
"""
from __future__ import annotations

import ipaddress
import logging
import os
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.services.gpu_lease import (
    ENGINE_HOOK_NOT_CONFIGURED,
    EngineHookError,
    EngineHookNotConfiguredError,
    GpuLeaseManager,
    get_gpu_lease_manager,
)

logger = logging.getLogger("app.services.engine_hooks")

_REGISTERED_STATUS: dict[str, dict[str, Any]] = {}


def _validate_controller_url(raw_url: str) -> str:
    cleaned = (raw_url or "").strip().rstrip("/")
    parsed = urlsplit(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise EngineHookError(
            f"Invalid FILMPRINT_ENGINE_HOOK_URL: expected http(s)://host[:port], got {raw_url!r}"
        )
    return cleaned


def _client_options(base_url: str) -> dict[str, Any]:
    host = urlsplit(base_url).hostname or ""
    try:
        is_local = ipaddress.ip_address(host).is_loopback
    except ValueError:
        is_local = host.casefold() == "localhost"
    return {"trust_env": False} if is_local else {}


def _build_headers(token: str) -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _make_unconfigured_hook(action: str):
    async def _fail_closed_unconfigured(engine: str, model_id: str) -> None:
        logger.warning(
            "engine hook blocked (%s): action=%s engine=%s model=%s",
            ENGINE_HOOK_NOT_CONFIGURED,
            action,
            engine,
            model_id,
        )
        raise EngineHookNotConfiguredError(
            f"{ENGINE_HOOK_NOT_CONFIGURED}: cannot {action} engine={engine!r} model={model_id!r}; "
            "configure FILMPRINT_ENGINE_HOOK_URL or register an explicit engine controller hook"
        )

    return _fail_closed_unconfigured


def _make_http_hook(action: str, base_url: str, *, token: str = "", timeout_sec: float = 30.0):
    async def _invoke_http_hook(engine: str, model_id: str) -> None:
        payload: dict[str, Any] = {
            "action": action,
            "engine": engine,
            "model_id": model_id,
        }
        try:
            async with httpx.AsyncClient(
                timeout=timeout_sec, **_client_options(base_url)
            ) as client:
                resp = await client.post(
                    f"{base_url}/hook",
                    headers=_build_headers(token),
                    json=payload,
                )
        except httpx.TimeoutException as exc:
            raise EngineHookError(
                f"Engine {action} hook timed out for engine={engine!r} model={model_id!r}: {type(exc).__name__}"
            ) from exc
        except httpx.RequestError as exc:
            raise EngineHookError(
                f"Engine {action} hook unreachable for engine={engine!r} model={model_id!r}: {type(exc).__name__}"
            ) from exc

        if resp.status_code >= 400:
            detail = (resp.text or "")[:300]
            raise EngineHookError(
                f"Engine {action} hook failed (HTTP {resp.status_code}) for engine={engine!r}: {detail}"
            )
        if resp.content:
            try:
                body = resp.json()
            except ValueError as exc:
                raise EngineHookError(
                    f"Engine {action} hook returned invalid JSON for engine={engine!r}"
                ) from exc
            if isinstance(body, dict) and body.get("ok") is False:
                err_msg = str(body.get("error") or body.get("detail") or "controller rejected hook")
                raise EngineHookError(
                    f"Engine {action} hook rejected for engine={engine!r}: {err_msg}"
                )

    return _invoke_http_hook


def engine_hooks_status() -> dict[str, dict[str, Any]]:
    """Return credential-free diagnostic status of registered production engine hooks."""
    return {eng: dict(info) for eng, info in _REGISTERED_STATUS.items()}


def register_production_engine_hooks(
    manager: GpuLeaseManager | None = None,
    *,
    controller_url: str | None = None,
    controller_token: str | None = None,
    timeout_sec: float = 30.0,
) -> dict[str, dict[str, Any]]:
    """Register production load/unload hooks for local inference engines.

    Called once at application startup (before GPU lease recovery).
    Idempotent — safe to call multiple times.
    """
    from app.services.local_video_provider import LOCAL_VIDEO_CHANNEL_ID
    from app.services.localai_image_provider import LOCALAI_IMAGE_CHANNEL_ID

    raw_url = (
        controller_url
        if controller_url is not None
        else os.environ.get("FILMPRINT_ENGINE_HOOK_URL", "")
    ).strip()
    token = (
        controller_token
        if controller_token is not None
        else os.environ.get("FILMPRINT_ENGINE_HOOK_TOKEN", "")
    ).strip()

    target_manager = manager if manager is not None else get_gpu_lease_manager()
    engines = (LOCAL_VIDEO_CHANNEL_ID, LOCALAI_IMAGE_CHANNEL_ID)

    if raw_url:
        validated_url = _validate_controller_url(raw_url)
        on_load = _make_http_hook("load", validated_url, token=token, timeout_sec=timeout_sec)
        on_release = _make_http_hook("unload", validated_url, token=token, timeout_sec=timeout_sec)
        mode = "http"
        error = ""
        configured = True
    else:
        validated_url = ""
        on_load = _make_unconfigured_hook("load")
        on_release = _make_unconfigured_hook("unload")
        mode = "not_configured"
        error = ENGINE_HOOK_NOT_CONFIGURED
        configured = False

    for eng in engines:
        target_manager.register_engine_hooks(eng, on_load=on_load, on_release=on_release)
        _REGISTERED_STATUS[eng] = {
            "engine": eng,
            "configured": configured,
            "mode": mode,
            "endpoint": validated_url,
            "error": error,
        }

    logger.info(
        "registered production engine hooks for engines=%s mode=%s",
        list(engines),
        mode,
    )
    return engine_hooks_status()
