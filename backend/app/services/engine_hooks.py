"""P2-05 Engine lifecycle hook wiring for production startup.

Registers load/release hooks on the GpuLeaseManager so that residency handoffs
between local inference engines (local-video, localai-image) trigger orderly
unload/load sequences. Hooks are registered at application startup before GPU
lease recovery runs.

When no external engine controller is connected, hooks log the transition and
return immediately (no-op). When an engine controller IS available (e.g. via
FILMPRINT_ENGINE_HOOK_URL), hooks delegate to it over HTTP.
"""
from __future__ import annotations

import logging
import os
from typing import Any

logger = logging.getLogger("app.services.engine_hooks")


async def _noop_hook(engine: str, model_id: str) -> None:
    """Default no-op hook that logs the residency transition."""
    logger.info(
        "engine hook fired (no-op): engine=%s model=%s",
        engine,
        model_id,
    )


async def _http_hook(engine: str, model_id: str) -> None:
    """Delegate to an external engine controller over HTTP POST."""
    import httpx

    base_url = os.environ.get("FILMPRINT_ENGINE_HOOK_URL", "").rstrip("/")
    if not base_url:
        await _noop_hook(engine, model_id)
        return
    payload: dict[str, Any] = {"engine": engine, "model_id": model_id}
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.post(f"{base_url}/hook", json=payload)
        resp.raise_for_status()


def register_production_engine_hooks() -> None:
    """Register engine lifecycle hooks for all known local inference engines.

    Called once at application startup (before GPU lease recovery).
    Idempotent — safe to call multiple times.
    """
    from app.services.gpu_lease import get_gpu_lease_manager
    from app.services.local_video_provider import LOCAL_VIDEO_CHANNEL_ID
    from app.services.localai_image_provider import LOCALAI_IMAGE_CHANNEL_ID

    hook_fn = _http_hook if os.environ.get("FILMPRINT_ENGINE_HOOK_URL") else _noop_hook

    manager = get_gpu_lease_manager()
    for engine in (LOCAL_VIDEO_CHANNEL_ID, LOCALAI_IMAGE_CHANNEL_ID):
        manager.register_engine_hooks(engine, on_load=hook_fn, on_release=hook_fn)

    logger.info(
        "registered production engine hooks for engines=%s hook=%s",
        [LOCAL_VIDEO_CHANNEL_ID, LOCALAI_IMAGE_CHANNEL_ID],
        "http" if os.environ.get("FILMPRINT_ENGINE_HOOK_URL") else "noop",
    )