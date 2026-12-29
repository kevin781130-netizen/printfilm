"""Server-side FL2VA runtime: the trusted dependencies that dispatch needs, plus the model -> manifest mapping.

Nothing here is reachable from a request payload. Everything defaults to refusal:
- authorization is None unless the operator sets FILMPRINT_FL2VA_GPU_GRANT in the server environment;
- manifest routing is off unless FILMPRINT_FL2VA_ROUTING=1;
- real routes are registered only when FILMPRINT_FL2VA_REAL_ROUTE=1 and a workflow file is configured; registering
  only constructs the adapter object (no connection, no GPU).
"""
from __future__ import annotations

import logging
import os
import threading
from pathlib import Path
from types import MappingProxyType
from typing import Any, Mapping, Sequence

from app.services import fl2va_real_route as real_routes
from app.services.fl2va_dispatch import GpuAuthorization
from app.services.fl2va_manifest import Fl2vaManifestRegistry
from app.services.fl2va_route_log import RouteLog

logger = logging.getLogger(__name__)

GRANT_ENV = "FILMPRINT_FL2VA_GPU_GRANT"
ROUTING_ENV = "FILMPRINT_FL2VA_ROUTING"
REAL_ROUTE_ENV = "FILMPRINT_FL2VA_REAL_ROUTE"
WORKFLOW_ENV = "FILMPRINT_FL2VA_WORKFLOW"
COMFY_URL_ENV = "FILMPRINT_FL2VA_COMFY_URL"
STEPS_ENV = "FILMPRINT_FL2VA_STEPS"
ROUTE_LOG_ENV = "FILMPRINT_FL2VA_ROUTE_LOG"

BASELINE_MANIFESTS = ("minimax-h3-fl2va", "minimax-h3-ref2va-comfyui")
REAL_ROUTE_ID = "real-comfyui-h3-t2v"
REAL_ROUTE_ENGINE = "minimax-h3-fl2va-comfyui"
REAL_ROUTE_MANIFEST = "minimax-h3-fl2va"
DEFAULT_COMFY_URL = "http://127.0.0.1:8189"
# Fixed server-side list (lower-cased keys): the only model ids that may be routed through a manifest. "minimax-h3" is
# the id of the trusted MiniMaxH3Strategy (media_models/strategies.py, "MiniMax-H3"), i.e. the only H3 video model id that
# passes validate_generation; the UI capability ids ("minimax-h3-fl2va") have no strategy and never reach this point.
MANIFEST_BY_MODEL: Mapping[str, str] = MappingProxyType({"minimax-h3": "minimax-h3-fl2va"})
ADAPTER_MODEL_IDS = frozenset({"minimax-h3", "h3-t2v-basic"})

_LOCK = threading.Lock()
_REGISTRY: Fl2vaManifestRegistry | None = None
_LOG: RouteLog | None = None


def _flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


def get_registry() -> Fl2vaManifestRegistry:
    global _REGISTRY
    with _LOCK:
        if _REGISTRY is None:
            registry = Fl2vaManifestRegistry()
            for manifest_id in BASELINE_MANIFESTS:
                registry.register({"manifest_id": manifest_id, "lora_refs": []})
            _REGISTRY = registry
        return _REGISTRY


def get_route_log() -> RouteLog:
    global _LOG
    with _LOCK:
        if _LOG is None:
            raw = os.environ.get(ROUTE_LOG_ENV, "").strip()
            path = Path(raw) if raw else Path(__file__).resolve().parents[2] / "static" / "fl2va_route.log"
            path.parent.mkdir(parents=True, exist_ok=True)
            log = RouteLog(path)
            log.ensure()
            _LOG = log
        return _LOG


def get_authorization() -> GpuAuthorization | None:
    """Operator-owned GPU grant read from the server environment; absent/blank means refusal."""
    granted_by = os.environ.get(GRANT_ENV, "").strip()
    return GpuAuthorization(granted_by=granted_by) if granted_by else None


def _h3_route_adapter_class():
    from app.services import comfyui_h3_video as video
    from app.services.engine_channels import LOCAL_COMFYUI_VIDEO_CHANNEL_ID

    class H3RouteAdapter(video.ComfyUiH3VideoAdapter):
        """Same adapter, but it also resolves the studio model id (the shot carries the user's model_id)."""

        def resolve_channel(self, model_id: str) -> str | None:
            if str(model_id or "").strip().lower() in ADAPTER_MODEL_IDS:
                return LOCAL_COMFYUI_VIDEO_CHANNEL_ID
            return super().resolve_channel(model_id)

    return H3RouteAdapter


def register_real_routes_from_settings() -> int:
    """Register the ComfyUI H3 real route when enabled. Returns the number of routes newly registered (0 = nothing done).

    Construct-only: builds the adapter object, never connects. Idempotent. Misconfiguration returns 0 and logs; it never
    raises, so a bad setting cannot stop the API from starting.
    """
    if not _flag(REAL_ROUTE_ENV):
        return 0
    workflow = os.environ.get(WORKFLOW_ENV, "").strip()
    if not workflow or not Path(workflow).is_file():
        logger.warning("FL2VA real route enabled but %s is unset or not a file; not registering", WORKFLOW_ENV)
        return 0
    if any(r.route_id == REAL_ROUTE_ID for r in real_routes.registered()):
        return 0
    try:
        from app.services import comfyui_h3_video as video

        steps = int(os.environ.get(STEPS_ENV, "").strip() or 8)
        adapter = _h3_route_adapter_class()(
            video.UrllibComfyHttp(os.environ.get(COMFY_URL_ENV, "").strip() or DEFAULT_COMFY_URL, timeout=120),
            workflow_path=workflow, steps=steps)
        get_registry()
        real_routes.register(real_routes.RealRoute(route_id=REAL_ROUTE_ID, engine=REAL_ROUTE_ENGINE,
                                                   manifest_id=REAL_ROUTE_MANIFEST, est_cost=1.0, adapter=adapter))
    except Exception:  # noqa: BLE001 - startup must survive a bad setting
        logger.exception("FL2VA real route registration failed")
        return 0
    return 1


def _present(value: Any) -> bool:
    if value is None or value is False:
        return False
    if isinstance(value, str):
        return value.strip() not in {"", "[]"}
    if isinstance(value, (list, tuple, dict, set)):
        return len(value) > 0
    return True


def apply_manifest_route(tool_id: str, params: Mapping[str, Any], files: Sequence[Any]) -> dict[str, Any]:
    """Return params with ``fl2va_manifest_id`` chosen by the server only; any client-supplied value is dropped.

    Eligible: routing enabled, tool t2v, no files / LoRAs / video_mode / references, model id in MANIFEST_BY_MODEL.
    """
    out = {k: v for k, v in params.items() if k != "fl2va_manifest_id"}
    if not _flag(ROUTING_ENV) or tool_id != "t2v" or files:
        return out
    if any(_present(out.get(k)) for k in ("lora_selections", "video_mode", "references")):
        return out
    manifest_id = MANIFEST_BY_MODEL.get(str(out.get("model_id") or "").strip().lower())
    if manifest_id is not None:
        out["fl2va_manifest_id"] = manifest_id
    return out


def reset_for_tests() -> None:
    global _REGISTRY, _LOG
    with _LOCK:
        _REGISTRY = None
        _LOG = None
