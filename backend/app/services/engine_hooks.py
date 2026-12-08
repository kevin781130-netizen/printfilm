"""P2-05A Engine lifecycle hook wiring for production startup.

Registers explicit load/unload hooks on the single authoritative GpuLeaseManager
for local inference engines (local-video, localai-image) at application startup
before GPU lease recovery runs.

Strict Fail-Closed Contract (P2-05A):
- No silent no-op default: if FILMPRINT_ENGINE_HOOK_URL is not configured,
  hooks fail closed with EngineHookNotConfiguredError (ENGINE_NOT_CONFIGURED /
  ENGINE_HOOK_NOT_CONFIGURED) so unverified residency or fabricated handoff is
  NEVER reported as success.
- Strict HTTP Controller response contract:
  - Must return HTTP 200 or 201 (204 empty body is REJECTED).
  - Must return non-empty JSON object with strict boolean `"ok": true`.
  - Must return explicit terminal state:
      action="load"   -> state/status == "LOADED"
      action="unload" -> state/status in {"UNLOADED", "RELEASED"}
  - Any echoed engine / device_id / operation_id / request_id MUST match the
    outgoing request.
  - Empty body, `{}`, `{"status": "error"}`, wrong state, timeout, HTTP error,
    or connection error ALL raise EngineHookError.
- Restart residency reconciliation queries the controller `/status` endpoint;
  unreachable or mismatched responses remain UNKNOWN (never trusting stale disk LOADED).
"""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import uuid
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.services.gpu_lease import (
    ENGINE_HOOK_NOT_CONFIGURED,
    ENGINE_NOT_CONFIGURED,
    EngineHookError,
    EngineHookNotConfiguredError,
    GpuLeaseManager,
    current_hook_context,
    get_gpu_lease_manager,
)

logger = logging.getLogger("app.services.engine_hooks")

_REGISTERED_STATUS: dict[str, dict[str, Any]] = {}
_ALLOWED_LOAD_STATES = frozenset({"LOADED"})
_ALLOWED_UNLOAD_STATES = frozenset({"UNLOADED", "RELEASED"})
_ALLOWED_SUCCESS_HTTP = frozenset({200, 201})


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


def _build_headers(token: str, *, request_id: str = "") -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if request_id:
        headers["Idempotency-Key"] = request_id
        headers["X-Request-Id"] = request_id
    return headers


def _validate_controller_hook_response(
    resp: httpx.Response,
    *,
    action: str,
    engine: str,
    model_id: str,
    device_id: str,
    operation_id: str,
    request_id: str,
) -> dict[str, Any]:
    """Strictly validate Engine Controller HTTP hook response; fail closed on any ambiguity."""
    if resp.status_code not in _ALLOWED_SUCCESS_HTTP:
        detail = (resp.text or "")[:300]
        raise EngineHookError(
            f"Engine {action} hook failed (HTTP {resp.status_code}) for engine={engine!r}: {detail or 'unexpected status'}"
        )
    if not resp.content or not resp.content.strip():
        raise EngineHookError(
            f"Engine {action} hook returned empty body for engine={engine!r}; strict controller confirmation required"
        )
    try:
        body = resp.json()
    except ValueError as exc:
        raise EngineHookError(
            f"Engine {action} hook returned invalid JSON for engine={engine!r}"
        ) from exc
    if not isinstance(body, dict):
        raise EngineHookError(
            f"Engine {action} hook returned non-object JSON ({type(body).__name__}) for engine={engine!r}"
        )
    if body.get("ok") is not True:
        err_msg = str(body.get("error") or body.get("detail") or body.get("status") or "missing ok=true")
        raise EngineHookError(
            f"Engine {action} hook did not confirm ok=true for engine={engine!r}: {err_msg}"
        )
    raw_state = str(body.get("state") or body.get("status") or "").strip().upper()
    allowed_states = _ALLOWED_LOAD_STATES if action == "load" else _ALLOWED_UNLOAD_STATES
    if raw_state not in allowed_states:
        raise EngineHookError(
            f"Engine {action} hook returned invalid state={raw_state!r} for engine={engine!r} "
            f"(expected one of {sorted(allowed_states)})"
        )
    if "engine" in body and str(body.get("engine") or "").strip().casefold() != engine.strip().casefold():
        raise EngineHookError(
            f"Engine {action} hook engine mismatch: expected {engine!r}, got {body.get('engine')!r}"
        )
    if device_id and "device_id" in body and str(body.get("device_id") or "").strip() != device_id:
        raise EngineHookError(
            f"Engine {action} hook device_id mismatch: expected {device_id!r}, got {body.get('device_id')!r}"
        )
    if operation_id and "operation_id" in body and str(body.get("operation_id") or "").strip() != operation_id:
        raise EngineHookError(
            f"Engine {action} hook operation_id mismatch: expected {operation_id!r}, got {body.get('operation_id')!r}"
        )
    if request_id and "request_id" in body and str(body.get("request_id") or "").strip() != request_id:
        raise EngineHookError(
            f"Engine {action} hook request_id mismatch: expected {request_id!r}, got {body.get('request_id')!r}"
        )
    return body


def _make_unconfigured_hook(action: str):
    async def _fail_closed_unconfigured(engine: str, model_id: str) -> None:
        logger.warning(
            "engine hook blocked (%s/%s): action=%s engine=%s model=%s",
            ENGINE_NOT_CONFIGURED,
            ENGINE_HOOK_NOT_CONFIGURED,
            action,
            engine,
            model_id,
        )
        raise EngineHookNotConfiguredError(
            f"{ENGINE_NOT_CONFIGURED} ({ENGINE_HOOK_NOT_CONFIGURED}): cannot {action} "
            f"engine={engine!r} model={model_id!r}; configure FILMPRINT_ENGINE_HOOK_URL "
            "or register an explicit engine controller hook"
        )

    return _fail_closed_unconfigured


def _make_http_hook(
    action: str,
    base_url: str,
    *,
    token: str = "",
    timeout_sec: float = 30.0,
    max_retries: int = 1,
):
    async def _invoke_http_hook(engine: str, model_id: str) -> None:
        ctx = current_hook_context()
        device_id = str(ctx.get("device_id") or "gpu:0")
        operation_id = str(ctx.get("operation_id") or f"hook-{action}-{uuid.uuid4().hex[:10]}")
        request_id = f"req-{uuid.uuid4().hex[:16]}"
        payload: dict[str, Any] = {
            "action": action,
            "engine": engine,
            "model_id": model_id,
            "device_id": device_id,
            "operation_id": operation_id,
            "request_id": request_id,
        }
        headers = _build_headers(token, request_id=request_id)
        attempts = max(1, int(max_retries) + 1)
        last_exc: Exception | None = None
        for attempt in range(attempts):
            try:
                async with httpx.AsyncClient(
                    timeout=timeout_sec, **_client_options(base_url)
                ) as client:
                    resp = await client.post(
                        f"{base_url}/hook",
                        headers=headers,
                        json=payload,
                    )
            except asyncio.CancelledError:
                raise
            except httpx.TimeoutException as exc:
                # Never retry blind on timeout — controller may already be executing.
                raise EngineHookError(
                    f"Engine {action} hook timed out for engine={engine!r} model={model_id!r} "
                    f"request_id={request_id}: {type(exc).__name__}"
                ) from exc
            except httpx.RequestError as exc:
                last_exc = exc
                if attempt + 1 < attempts:
                    await asyncio.sleep(0.05 * (attempt + 1))
                    continue
                raise EngineHookError(
                    f"Engine {action} hook unreachable for engine={engine!r} model={model_id!r} "
                    f"request_id={request_id}: {type(exc).__name__}"
                ) from exc

            _validate_controller_hook_response(
                resp,
                action=action,
                engine=engine,
                model_id=model_id,
                device_id=device_id,
                operation_id=operation_id,
                request_id=request_id,
            )
            return

        raise EngineHookError(
            f"Engine {action} hook failed after {attempts} attempts for engine={engine!r}: {last_exc}"
        )

    return _invoke_http_hook


async def query_controller_residency(
    base_url: str,
    *,
    device_id: str = "gpu:0",
    token: str = "",
    timeout_sec: float = 10.0,
) -> dict[str, Any]:
    """Query the Engine Controller `/status` endpoint to verify authoritative GPU residency after restart."""
    validated = _validate_controller_url(base_url)
    try:
        async with httpx.AsyncClient(timeout=timeout_sec, **_client_options(validated)) as client:
            resp = await client.get(
                f"{validated}/status",
                params={"device_id": device_id},
                headers=_build_headers(token),
            )
    except Exception as exc:  # noqa: BLE001
        return {
            "device_id": device_id,
            "verified": False,
            "status": "UNKNOWN",
            "error": f"{type(exc).__name__}: {exc}",
        }
    if resp.status_code not in _ALLOWED_SUCCESS_HTTP or not resp.content:
        return {
            "device_id": device_id,
            "verified": False,
            "status": "UNKNOWN",
            "error": f"HTTP_{resp.status_code}",
        }
    try:
        body = resp.json()
    except ValueError:
        return {
            "device_id": device_id,
            "verified": False,
            "status": "UNKNOWN",
            "error": "INVALID_JSON",
        }
    if not isinstance(body, dict) or body.get("ok") is not True:
        return {
            "device_id": device_id,
            "verified": False,
            "status": "UNKNOWN",
            "error": str((body or {}).get("error") if isinstance(body, dict) else "NOT_OK"),
        }
    state = str(body.get("state") or body.get("status") or "").strip().upper()
    if state == "LOADED":
        eng = str(body.get("engine") or "").strip().casefold()
        mid = str(body.get("model_id") or "").strip()
        if not eng or not mid:
            return {
                "device_id": device_id,
                "verified": False,
                "status": "UNKNOWN",
                "error": "MISSING_ENGINE_OR_MODEL",
            }
        return {
            "device_id": device_id,
            "verified": True,
            "status": "LOADED",
            "engine": eng,
            "model_id": mid,
        }
    if state in {"UNLOADED", "RELEASED", "IDLE"}:
        return {
            "device_id": device_id,
            "verified": True,
            "status": "UNLOADED",
            "engine": "",
            "model_id": "",
        }
    return {
        "device_id": device_id,
        "verified": False,
        "status": "UNKNOWN",
        "error": f"UNRECOGNIZED_STATE:{state}",
    }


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
    # 大型模型的 Runtime 啟動可能超過 30 秒：允許以環境變數延長（不改變逾時不重試的語意）
    env_timeout = os.environ.get("FILMPRINT_ENGINE_HOOK_TIMEOUT_SEC", "").strip()
    if env_timeout:
        try:
            timeout_sec = max(5.0, min(3600.0, float(env_timeout)))
        except ValueError:
            pass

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
        error = ENGINE_NOT_CONFIGURED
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
