"""FL2VA workflow call layer (S4-3b): a caller asks for a shot *by manifest id*; routing goes through the manifest
registry and the dispatch chain, and every decision lands in the route log.

Thin by design: it builds the job (baseline clip, ``lora_refs=[]``), makes sure the log file exists so preflight can see
it, calls ``dispatch_fl2va`` and records SUBMITTED / REFUSED. It adds no routing, no GPU grant and no fallback of its own.
Public entry has no injectable dependency; tests use ``_run_internal``.
"""
from __future__ import annotations

from typing import Any, Awaitable, Callable

import hashlib

from app.services.fl2va_dispatch import Fl2vaDispatchError, dispatch_fl2va
from app.services.fl2va_manifest import Fl2vaManifestRegistry
from app.services.fl2va_route_log import RouteLog, RouteLogError, entry_from_refusal, entry_from_result

Dispatcher = Callable[..., Awaitable[dict[str, Any]]]


def _safe_ref(manifest_id: str) -> str:
    """W3714 P3-4: an unregistered manifest id is never written raw (it may carry paths or tokens);
    the log only records its length and the first 12 hex chars of its sha256."""
    digest = hashlib.sha256(manifest_id.encode("utf-8")).hexdigest()[:12]
    return f"len{len(manifest_id)}:sha256:{digest}"


def _record_refusal(log: RouteLog, manifest_id: Any, exc: Fl2vaDispatchError) -> None:
    try:
        log.append(entry_from_refusal(manifest_id, exc.stage, exc.cause, exc.retry_safe))
    except RouteLogError:
        pass        # logging is best effort on refusal; the original refusal is what the caller must see


async def _run_internal(manifest_id: Any, shot: Any, *, registry: Any, authorization: Any, log: Any,
                        dispatcher: Dispatcher) -> dict[str, Any]:
    if not isinstance(log, RouteLog):
        raise RouteLogError("a RouteLog is required")
    if not isinstance(registry, Fl2vaManifestRegistry):
        raise Fl2vaDispatchError("request", "REGISTRY_INVALID", "a Fl2vaManifestRegistry is required")
    if not isinstance(manifest_id, str) or not manifest_id:
        raise Fl2vaDispatchError("request", "MANIFEST_ID_INVALID", "manifest_id must be a non-empty string")
    log.ensure()
    if registry.get(manifest_id) is None:
        exc = Fl2vaDispatchError("registry", "MANIFEST_NOT_REGISTERED",
                                 f"manifest {_safe_ref(manifest_id)} is not a registered manifest")
        _record_refusal(log, _safe_ref(manifest_id), exc)
        raise exc
    job = {"manifest_id": manifest_id, "lora_refs": [], "route_log": str(log.path)}
    try:
        result = await dispatcher(job, shot=shot, registry=registry, authorization=authorization)
    except Fl2vaDispatchError as exc:
        _record_refusal(log, manifest_id, exc)
        raise
    try:
        log.append(entry_from_result(result))
        logged = True
    except RouteLogError:
        logged = False          # the job IS submitted: never turn that into an error that invites a blind retry
    return {**result, "route_logged": logged}


async def run_shot_via_manifest(manifest_id: str, shot: Any, *, registry: Any, authorization: Any, log: RouteLog) -> dict[str, Any]:
    return await _run_internal(manifest_id, shot, registry=registry, authorization=authorization, log=log,
                               dispatcher=dispatch_fl2va)
