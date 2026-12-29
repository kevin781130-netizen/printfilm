"""Pass workflow shots through the existing FL2VA dispatcher and record outcomes."""

import sqlite3
from collections.abc import Mapping
from typing import Any

from app.services.fl2va_dispatch import (
    Fl2vaDispatchError,
    _authorized,
    _check_shot,
    dispatch_fl2va,
)
from app.services.fl2va_manifest import Fl2vaManifestRegistry
from app.services.fl2va_route_day_log import RouteDayLog

_SHOT_FIELDS = ("prompt", "duration", "resolution", "aspect_ratio", "model_id")


async def dispatch_shot(
    job: dict[str, Any],
    *,
    shot: Mapping[str, Any],
    registry: Fl2vaManifestRegistry,
    authorization: Any,
    route_log: RouteDayLog,
) -> dict[str, Any]:
    job_id = job.get("job_id") if isinstance(job, dict) else None
    if not isinstance(job_id, str) or not job_id.strip():
        raise Fl2vaDispatchError("request", "JOB_ID_INVALID", "job_id must be a non-empty string")

    manifest_id = job.get("manifest_id")
    entry = registry.get(manifest_id) if isinstance(manifest_id, str) else None
    event = {
        "engine_id": None,
        "route_id": None,
        "manifest_id": manifest_id if isinstance(manifest_id, str) else None,
        "manifest_registered": entry is not None,
        "requires_restricted_ack": entry["requires_restricted_ack"] if entry is not None else None,
        "lora_sha256": [ref["sha256"] for ref in entry["lora_refs"]] if entry is not None else [],
        "gpu_grant_present": _authorized(authorization),
    }

    try:
        payload = {key: shot[key] for key in _SHOT_FIELDS if key in shot} if isinstance(shot, Mapping) else {}
        _check_shot(payload)
        route_log.append(job_id, {**event, "result": "started"})
        result = await dispatch_fl2va(job, shot=payload, registry=registry, authorization=authorization)
    except Fl2vaDispatchError as exc:
        try:
            route_log.append(
                job_id,
                {**event, "result": "refused" if exc.retry_safe else "unconfirmed",
                 "stage": exc.stage, "cause": exc.cause, "retry_safe": exc.retry_safe},
            )
        except sqlite3.Error as log_error:
            exc.add_note(f"Route event could not be recorded ({type(log_error).__name__})")
        raise
    except sqlite3.Error as exc:
        raise Fl2vaDispatchError("audit", "ROUTE_LOG_UNAVAILABLE", "route log write failed",
                                 retry_safe=False) from exc

    try:
        route_log.append(
            job_id,
            {**event, "result": "submitted", "engine_id": result["engine"],
             "route_id": result["route_id"], "task_id": result["task_id"]},
        )
    except sqlite3.Error as exc:
        error = Fl2vaDispatchError("audit", "ROUTE_LOG_UNAVAILABLE",
                                   f"route log write failed after submission of {result['task_id']}",
                                   retry_safe=False)
        raise error from exc
    return result
