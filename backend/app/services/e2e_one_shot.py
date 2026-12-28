"""E2E one shot: idea -> 1 shot -> preflight -> REAL route -> caller GpuAuthorization -> dispatch -> wait -> save."""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

from app.services import fl2va_real_route as real_routes
from app.services.comfyui_h3_video import MODEL_ID, ComfyUiVideoError
from app.services.fl2va_dispatch import Fl2vaDispatchError, GpuAuthorization, dispatch_fl2va
from app.services.fl2va_manifest import Fl2vaManifestRegistry

MANIFEST_ID = "e2e-5090-baseline"
ROUTE_ID = "real-5090-comfyui-h3-t2v"
ENGINE = "minimax-h3-fl2va-comfyui"


SUMMARY_MAX = 300
_MASKS = (
    (re.compile(r"(?i)\b(?:bearer|token|api[_-]?key|secret|password)\b\s*[=:]?\s*\S+"), "[secret]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]+"), "[secret]"),
    (re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b"), "[ip]"),
    (re.compile(r"(?i)[A-Z]:\\Users\\[^\\\s'\"]+"), "[home]"),
    (re.compile(r"/(?:home|Users)/[^/\s'\"]+"), "[home]"),
)


def _mask(text: str) -> str:
    for pat, rep in _MASKS:
        text = pat.sub(rep, text)
    return text


def summarize_cause(exc: BaseException | None) -> str:
    """<=300 chars, masked: node id + class + missing value from ComfyUI node_errors; else the exception type."""
    if exc is None:
        return ""
    body = getattr(exc, "body", None)
    parts = []
    if isinstance(body, dict) and isinstance(body.get("node_errors"), dict):
        for node_id, ne in sorted(body["node_errors"].items(), key=lambda kv: str(kv[0])):
            if not isinstance(ne, dict):
                continue
            for err in ne.get("errors") or []:
                details = str((err or {}).get("details") or (err or {}).get("message") or "")
                details = details.split(" not in ", 1)[0]          # drop the installed-models list
                parts.append(f"{node_id} {ne.get('class_type', '?')}: {details}")
    text = _mask("; ".join(parts)) if parts else type(exc).__name__
    return text if len(text) <= SUMMARY_MAX else text[:SUMMARY_MAX - 3] + "..."


def idea_to_shot(idea: str, *, duration: int = 2) -> dict[str, Any]:
    text = idea.strip() if isinstance(idea, str) else ""
    if not text:
        raise ValueError("idea must be a non-empty sentence")
    return {"prompt": text, "duration": duration, "resolution": "480p", "aspect_ratio": "16:9", "model_id": MODEL_ID}


async def run_one_shot(idea: str, *, out_dir: str | Path, authorize_gpu: bool, adapter: Any, wait_timeout: float) -> dict[str, Any]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    shot = idea_to_shot(idea)
    (out / "shot.json").write_text(json.dumps(shot, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    registry = Fl2vaManifestRegistry()
    registry.register({"manifest_id": MANIFEST_ID, "lora_refs": []})
    log = out / "route.log"
    log.write_text(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} route={ROUTE_ID} manifest={MANIFEST_ID}\n", encoding="utf-8")
    real_routes.register(real_routes.RealRoute(route_id=ROUTE_ID, engine=ENGINE, manifest_id=MANIFEST_ID, est_cost=1.0,
                                               adapter=adapter))
    authz = GpuAuthorization(granted_by="cli:--authorize-gpu") if authorize_gpu else None
    try:
        try:
            result = await dispatch_fl2va({"manifest_id": MANIFEST_ID, "lora_refs": [], "route_log": str(log)}, shot=shot,
                                          registry=registry, authorization=authz)
        except Fl2vaDispatchError as exc:
            return {"status": "REFUSED", "stage": exc.stage, "cause": exc.cause, "retry_safe": exc.retry_safe,
                    "cause_summary": summarize_cause(exc.__cause__)}
        try:
            name, data = await adapter.wait_for_video(result["task_id"], timeout=wait_timeout)
        except ComfyUiVideoError as exc:
            return {"status": exc.code, "dispatch": result}
        video = out / Path(name).name
        video.write_bytes(data)
        return {"status": "OK", "dispatch": result, "video": str(video), "bytes": len(data)}
    finally:
        real_routes.clear()
