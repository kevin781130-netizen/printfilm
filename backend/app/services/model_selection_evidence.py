"""Read-only model observations for MODEL-02.

The existing library catalog, model-pack scanner and provider registry remain
authorities. Observation is not admission or inference acceptance. No HTTP
endpoint calls this module yet; callers must authorize the inspection.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Mapping

from app.config import get_settings
from app.schemas_routing import LogicalModelCapability
from app.services.engine_controller import query_nvidia_smi
from app.services.local_text import loopback_request
from app.services.logical_model_router import configured_recommendation_routes
from app.services.model_pack_discovery import scan_configured_model_packs
from app.services.model_selection_policy import ModelEvidence, RouteKey
from app.services.provider_adapters import (
    ProviderConnection, ProviderAdapterRequiredError, resolve_provider_adapter,
)

_MAX_CATALOG_BYTES = 1_048_576
_MAX_FILES = 10_000
_MAX_PROBES = 32
_LOCAL_CHANNELS = frozenset({"universal-local-text", "localai-image", "local-video"})
_CATALOG_STATUSES = frozenset({
    "ADAPTER_REQUIRED", "DETECTED", "INVALID_FORMAT",
    "COMPANION_OR_SHARD_REQUIRES_EXPLICIT_IMPORT",
    "WAITING_FOR_STABLE_FILE", "IMPORTED_RUNTIME_UNVERIFIED",
    "IMPORT_FAILED", "IMPORT_PENDING",
})


def _safe_relative_path(value: object) -> bool:
    return (
        isinstance(value, str) and 0 < len(value) <= 2048
        and "\\" not in value and "\x00" not in value
        and not PurePosixPath(value).is_absolute()
        and not PureWindowsPath(value).drive
        and all(part not in {"", ".", ".."} for part in value.split("/"))
    )


def read_library_inventory(path: Path | None) -> dict:
    """Read the configured watcher snapshot, never load weights or run the CLI.

    Inventory is a host-side snapshot, not proof a weight still exists or can
    execute. Opaque IDs are display identities only, not executable model IDs.
    Do not expose raw paths or watcher error strings to clients.
    """
    empty = {"status": "CATALOG_NOT_CONFIGURED", "items": []}
    if path is None:
        return empty
    try:
        with path.open("rb") as stream:
            raw = stream.read(_MAX_CATALOG_BYTES + 1)
        if len(raw) > _MAX_CATALOG_BYTES:
            raise ValueError("catalog too large")
        payload = json.loads(raw)
        if not isinstance(payload, dict) or payload.get("schema_version") != 1:
            raise ValueError("catalog schema")
        files = payload.get("files")
        if not isinstance(files, list) or len(files) > _MAX_FILES:
            raise ValueError("catalog files")
        items = []
        seen: set[str] = set()
        for entry in files:
            if not isinstance(entry, dict):
                raise ValueError("catalog entry")
            relative = entry.get("path")
            category = entry.get("category")
            size = entry.get("size_bytes")
            if (not _safe_relative_path(relative) or not _safe_relative_path(category)
                    or not relative.startswith(category + "/")
                    or type(size) is not int or size < 0
                    or relative.casefold() in seen):
                raise ValueError("invalid catalog entry")
            seen.add(relative.casefold())
            status = entry.get("status")
            if not isinstance(status, str) or status not in _CATALOG_STATUSES:
                status = "NOT_VERIFIED"
            items.append({
                "id": "inventory:" + hashlib.sha256(relative.encode("utf-8")).hexdigest(),
                "name": PurePosixPath(relative).name,
                "category": category,
                "size_bytes": size,
                "status": status,
                "runtime_compatibility": "NOT_VERIFIED",
                "selectable": False,
            })
        return {"status": "SNAPSHOT_AVAILABLE", "items": items}
    except FileNotFoundError:
        return {"status": "CATALOG_MISSING", "items": []}
    except (OSError, ValueError, RecursionError):
        return {"status": "CATALOG_INVALID_OR_UNREADABLE", "items": []}


async def inspect_configured_library(*, scan_packs: bool = False) -> dict:
    """Explicit internal inspection. Pack scans hash weights and are opt-in.

    Pack reports may contain host paths; they are internal only. No binding
    between a discovered manifest and a provider model is inferred from names.
    """
    settings = get_settings()
    inventory = await asyncio.to_thread(read_library_inventory, settings.local_text_catalog_file)
    packs = await asyncio.to_thread(scan_configured_model_packs) if scan_packs else None
    gpu = await asyncio.to_thread(query_nvidia_smi)
    return {
        "inventory": inventory,
        "pack_discovery": packs,
        "gpu_observation": {
            "source": "backend_host_nvidia_smi",
            "telemetry": gpu,
            "usable_workload_budget_mib": None,
        },
    }


@dataclass(frozen=True)
class RouteObservation:
    adapter_registered: bool = False
    model_listed: bool = False
    readiness: str = "NOT_PROBED"
    reason: str = ""


async def observe_local_routes(
    capability: LogicalModelCapability,
    *,
    authorized_routes: frozenset[RouteKey],
) -> dict[RouteKey, RouteObservation]:
    """Probe only exact authorized local routes; never probe cloud endpoints.

    No inference calls or engine start/stop. Probe latency is not generation
    latency. Bound the number of probes and run them with limited concurrency.
    """
    routes = configured_recommendation_routes(capability)
    local = []
    for key, route in sorted(routes.items()):
        if key not in authorized_routes:
            continue
        try:
            is_local = loopback_request(route.base_url)
        except ValueError:
            is_local = False
        if is_local and (route.channel_id in _LOCAL_CHANNELS or route.protocol == "sdcpp"):
            local.append((key, route))
    out: dict[RouteKey, RouteObservation] = {
        key: RouteObservation(reason="PROBE_LIMIT") for key, _ in local[_MAX_PROBES:]
    }
    limit = asyncio.Semaphore(4)

    async def observe(key, route):
        async with limit:
            registered = False
            try:
                connection = ProviderConnection.from_route(route)
                adapter = resolve_provider_adapter(connection.protocol, connection.api_format, capability)
                registered = capability in adapter.capabilities(
                    connection, connection.upstream_model).supported_capabilities
                if not registered:
                    return key, RouteObservation(reason="CAPABILITY_UNSUPPORTED")
                result = await asyncio.wait_for(adapter.probe(connection), timeout=16)
                found = (
                    result.reachable is True and result.authenticated is True
                    and result.model_found is True
                    and connection.upstream_model in result.available_models
                    and result.readiness_state in {"AVAILABLE", "READY"}
                )
                return key, RouteObservation(
                    adapter_registered=True, model_listed=found,
                    readiness=result.readiness_state,
                    reason="" if found else "EXACT_MODEL_NOT_AVAILABLE",
                )
            except ProviderAdapterRequiredError:
                return key, RouteObservation(reason="ADAPTER_REQUIRED")
            except Exception:
                # Never include endpoint, credential, or raw provider errors.
                return key, RouteObservation(adapter_registered=registered, reason="PROBE_FAILED")

    out.update(await asyncio.gather(*(observe(key, route) for key, route in local[:_MAX_PROBES])))
    return out


def narrow_workload_evidence(
    observations: Mapping[RouteKey, RouteObservation],
    accepted: Mapping[RouteKey, ModelEvidence],
    *,
    workload_key: str,
) -> dict[RouteKey, ModelEvidence]:
    """Intersect live observations with separately accepted workload facts.

    The accepted mapping is an internal trusted input, not a request schema.
    It must be bound to the current runtime/artifact identity and fresh at
    admission. No such acceptance collector exists yet. Without it every
    observed route remains ineligible; a /models listing cannot create facts.
    LoRA, components, VRAM and benchmarks are never inferred by this function.
    """
    evidence = {}
    for key, observed in observations.items():
        prior = accepted.get(key)
        if prior is None or prior.workload_key != workload_key:
            evidence[key] = ModelEvidence(
                local=True, workload_key=workload_key,
                adapter_verified=False, ready=False,
            )
            continue
        evidence[key] = replace(
            prior, local=True, remote=False,
            adapter_verified=prior.adapter_verified is True and observed.adapter_registered is True,
            ready=prior.ready is True and observed.model_listed is True,
        )
    return evidence


async def recommend_observed_local(capability: LogicalModelCapability, accepted: Mapping[RouteKey, ModelEvidence],
                                   *, mode: str, workload_key: str, preference="balanced", required_loras=()):
    """Internal only. No inference or fallback to a remote provider."""
    from app.services.logical_model_router import recommend_logical_model

    authorized = frozenset(key for key, item in accepted.items()
                           if item.authorized is True and item.local is True and item.remote is False
                           and item.workload_key == workload_key and mode in item.modes)
    live = await observe_local_routes(capability, authorized_routes=authorized)
    facts = narrow_workload_evidence({k: v for k, v in live.items() if k in authorized},
                                    accepted, workload_key=workload_key)
    return recommend_logical_model(capability, facts, mode=mode, workload_key=workload_key,
                                   preference=preference, required_loras=required_loras)
