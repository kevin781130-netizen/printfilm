"""KNIFE-08 MCP Resources: single converged constants source + real data builders.

This module is the one authority for the ``qc/policy`` and ``errors/catalog``
resources: QC thresholds are imported (not copied) from ``continuity_qc`` and
failure categories are derived by probing ``production_lifecycle.classify_failure``
at import time, so the published catalog can never silently drift from the
executing code. Static resources are built from live registries/snapshots and
carry ``generated_at`` / ``evidence_as_of`` freshness fields.
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from app.printfilm_studio.continuity_qc import (
    MAX_TARGETED_RETAKES,
    NINE_SLOT_ROLES,
    QC_STATUS_EXTERNAL_BLOCKED,
    QC_STATUS_FAIL,
    QC_STATUS_NOT_RUN,
    QC_STATUS_PASS,
)
from app.printfilm_studio.production_lifecycle import (
    RETRYABLE_SHOT_STATUSES,
    TASK_TERMINAL,
    classify_failure,
)
from app.services.model_settings import get_routing_snapshot

RESOURCE_URI_PREFIX = "filmprint://"


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _fresh(payload: dict[str, Any]) -> dict[str, Any]:
    now = _now_iso()
    return {"generated_at": now, "evidence_as_of": now, **payload}


# ---------------------------------------------------------------------------
# Failure categories: probed from classify_failure so the catalog is derived,
# not restated. Import fails loudly if the classifier taxonomy changes.
# ---------------------------------------------------------------------------

def _probe_failure_categories() -> list[dict[str, Any]]:
    probes: list[tuple[str, dict[str, Any]]] = [
        ("qc_failed", {"error_type": None, "error_message": None, "shot_status": "qc_failed"}),
        ("cancelled", {"error_type": None, "error_message": None, "shot_status": "cancelled"}),
        ("rate_limited", {"error_type": None, "error_message": "HTTP 429 too many requests"}),
        ("provider_5xx", {"error_type": "HTTPStatusError", "error_message": "HTTP 503 server error"}),
        ("billing", {"error_type": None, "error_message": "余额不足"}),
        ("upstream_timeout", {"error_type": "ReadTimeout", "error_message": None}),
        ("worker_lost", {"error_type": "WorkerLost", "error_message": None}),
        ("gpu_lease", {"error_type": "GpuLeaseError", "error_message": None}),
        ("transient", {"error_type": "ConnectionError", "error_message": None}),
        ("permanent", {"error_type": "ValueError", "error_message": None}),
        ("unknown", {"error_type": "SomethingUnclassified", "error_message": None}),
    ]
    categories: list[dict[str, Any]] = []
    for expected, kwargs in probes:
        result = classify_failure(kwargs.pop("error_type"), kwargs.pop("error_message"), **kwargs)
        if result["category"] != expected:
            raise RuntimeError(
                f"classify_failure probe drifted: expected {expected!r}, got {result['category']!r}"
            )
        categories.append(
            {
                "category": result["category"],
                "retryable": bool(result["retryable"]),
                "auto_retry": bool(result["auto_retry"]),
            }
        )
    return categories


FAILURE_CATEGORIES: tuple[dict[str, Any], ...] = tuple(_probe_failure_categories())

# ---------------------------------------------------------------------------
# qc/policy — converged from continuity_qc (imported constants are the source).
# ---------------------------------------------------------------------------

QC_POLICY: dict[str, Any] = {
    "statuses": [QC_STATUS_PASS, QC_STATUS_FAIL, QC_STATUS_NOT_RUN, QC_STATUS_EXTERNAL_BLOCKED],
    "not_run_is_pass": False,
    "media_probe_required": True,
    "max_targeted_retakes": MAX_TARGETED_RETAKES,
    "nine_slot_roles": list(NINE_SLOT_ROLES),
    "visual_qc": "NOT_IMPLEMENTED",
    "visual_qc_note": "Contract/media QC only; visual identity verdict pending KNIFE-05. NOT_RUN is never PASS.",
    "rules": [
        {"id": "character_revision_lock", "check": "shot asset_revisions must equal locked character revision", "source": "printfilm_studio/continuity_qc.py:audit_project_continuity"},
        {"id": "stale_asset_drift", "check": "bound asset revision drift marks shot stale (STALE_ASSET)", "source": "printfilm_studio/continuity_qc.py:audit_project_continuity"},
        {"id": "media_probe", "check": "ffprobe container/signature/decode probe required for PASS", "source": "printfilm_studio/continuity_qc.py:evaluate_shot_qc"},
        {"id": "targeted_retake_bound", "check": f"targeted retake attempts capped at {MAX_TARGETED_RETAKES} per shot", "source": "printfilm_studio/continuity_qc.py:MAX_TARGETED_RETAKES"},
    ],
}


def qc_policy() -> dict[str, Any]:
    return _fresh({"policy": QC_POLICY})


# ---------------------------------------------------------------------------
# errors/catalog — structured directory over the real error surfaces.
# ---------------------------------------------------------------------------

def _catalog_entry(code: str, category: str, meaning: str, *, retryable: str | None = None) -> dict[str, Any]:
    entry: dict[str, Any] = {"code": code, "category": category, "meaning": meaning}
    if retryable is not None:
        entry["retryable"] = retryable
    return entry


ERROR_CATALOG: dict[str, Any] = {
    "jsonrpc_errors": [
        {"code": -32700, "name": "Parse error", "meaning": "request body is not a JSON-RPC object"},
        {"code": -32600, "name": "Invalid Request", "meaning": "jsonrpc field is not \"2.0\" or envelope malformed"},
        {"code": -32601, "name": "Method not found", "meaning": "unknown JSON-RPC method (e.g. prompts/get)"},
        {"code": -32602, "name": "Invalid params", "meaning": "validation failure: missing/invalid arguments, unknown tool"},
        {"code": -32603, "name": "Internal error", "meaning": "unhandled server error; no stack or connection detail is exposed"},
        {"code": -32001, "name": "Agent authentication failed", "meaning": "missing, unknown, revoked or expired agent token (single indistinguishable message)"},
        {"code": -32002, "name": "Resource not found", "meaning": "resources/read URI does not exist"},
        {"code": -32003, "name": "Permission denied", "meaning": "write/generate scope, project scope, or agent scope denial"},
        {"code": -32029, "name": "Rate limited", "meaning": "per-token rate limit exceeded"},
    ],
    "permission_codes": [
        _catalog_entry("MCP_WRITE_FORBIDDEN", "permission", "mutating tool called without write scope"),
        _catalog_entry("MCP_GENERATE_FORBIDDEN", "permission", "generation tool called with explicit allow_generate=False"),
        _catalog_entry("MCP_PROJECT_FORBIDDEN", "permission", "project is outside the token's allowed project set"),
        _catalog_entry("AGENT_TOKEN_INVALID", "permission", "agent token missing, unknown, revoked or expired"),
        _catalog_entry("AGENT_SCOPE_REQUIRED", "permission", "agent token carries no recognized scope"),
        _catalog_entry("AGENT_SCOPE_DENIED", "permission", "agent token scope is malformed or requested project is outside its set"),
        _catalog_entry("RATE_LIMITED", "permission", "per-token rate limit exceeded"),
        _catalog_entry("PERMISSION_DENIED", "permission", "operator has no access to the project (production dispatch)"),
    ],
    "production_codes": [
        _catalog_entry("STALE_VIDEO_TASK", "conflict", "previs/storyboard binding changed or task is no longer the shot's current task", retryable="no"),
        _catalog_entry("STALE_VIDEO_OUTPUT", "conflict", "late/superseded output rejected; never overwrites the selected version", retryable="no"),
        _catalog_entry("STALE_PREVIS", "conflict", "previs artifact changed after binding", retryable="no"),
        _catalog_entry("STALE_UPSTREAM_ASSET", "conflict", "upstream asset revision changed; shot is stale", retryable="no"),
        _catalog_entry("SHOT_TASK_IN_FLIGHT", "conflict", "shot already has an active video task", retryable="no"),
        _catalog_entry("ASSET_REVISION_MISMATCH", "conflict", "bound asset revision no longer matches the locked revision", retryable="no"),
        _catalog_entry("INCOMPLETE_BINDING", "validation", "required previs SHA-256 / storyboard revision / task binding missing", retryable="no"),
        _catalog_entry("CANVAS_VERSION_CONFLICT", "conflict", "canvas document changed concurrently; re-read and retry", retryable="yes"),
        _catalog_entry("REQUEST_ID_CONFLICT", "conflict", "client_request_id already used for another shot", retryable="no"),
        _catalog_entry("BILLING_OWNER_UNRESOLVED", "billing", "project owner cannot be confirmed; dispatch rejected fail-closed", retryable="no"),
        _catalog_entry("PREVIS_REQUIRED", "validation", "shot requires a current previs before video generation", retryable="no"),
        _catalog_entry("PREVIS_ARTIFACT_MISMATCH", "validation", "previs artifact missing, altered, or outside the publishable root", retryable="no"),
        _catalog_entry("SHOT_NOT_FOUND", "not_found", "shot does not exist in the project canvas", retryable="no"),
        _catalog_entry("ASSET_NOT_FOUND", "not_found", "asset does not exist", retryable="no"),
        _catalog_entry("CHARACTER_NOT_FOUND", "not_found", "character asset does not exist", retryable="no"),
        _catalog_entry("PROJECT_NOT_FOUND", "not_found", "project does not exist", retryable="no"),
        _catalog_entry("CANVAS_NOT_FOUND", "not_found", "project has no production canvas", retryable="no"),
        _catalog_entry("NO_ACTIVE_TASK", "conflict", "shot has no active video task to cancel", retryable="no"),
        _catalog_entry("NO_PREVIOUS_TASK", "conflict", "no previous video task; use dispatch instead of retry", retryable="no"),
        _catalog_entry("CANCEL_REJECTED", "conflict", "upstream cancellation rejected", retryable="yes"),
        _catalog_entry("ASSET_NOT_CONFIRMED", "validation", "asset must be confirmed before storyboard/regeneration", retryable="no"),
        _catalog_entry("ASSET_REQUIRED", "validation", "storyboard shot must reference at least one confirmed asset", retryable="no"),
        _catalog_entry("MISSING_REFERENCE", "validation", "bound asset does not exist at generation time", retryable="no"),
        _catalog_entry("INVALID_VIDEO_MODEL", "validation", "model is not a registered video strategy", retryable="no"),
        _catalog_entry("CAPABILITY_VALIDATION_FAILED", "validation", "model capability validation failed for the request", retryable="no"),
        _catalog_entry("PROJECT_MISMATCH", "conflict", "document belongs to a different project", retryable="no"),
        _catalog_entry("PRODUCTION_SERVICE_UNAVAILABLE", "unavailable", "endpoint has no production service configured", retryable="no"),
        _catalog_entry("UNKNOWN_TOOL", "validation", "tool name is not in the registry", retryable="no"),
        _catalog_entry("RESOURCE_NOT_FOUND", "not_found", "MCP resource URI does not exist", retryable="no"),
    ],
    "failure_categories": list(FAILURE_CATEGORIES),
    "failure_taxonomy_note": "Derived at import by probing production_lifecycle.classify_failure; auto_retry is always False by policy.",
}


def errors_catalog() -> dict[str, Any]:
    return _fresh({"catalog": ERROR_CATALOG})


# ---------------------------------------------------------------------------
# execution/policy + artifacts/contract — documented from the real dispatch
# and record paths (production_dispatch / production_lifecycle / pipeline).
# ---------------------------------------------------------------------------

EXECUTION_POLICY: dict[str, Any] = {
    "billing_owner": "project_owner",
    "billing_attribution": "generation cost is always attributed to the Project Owner, never the operator or an admin",
    "auto_retry": False,
    "auto_retry_note": "classify_failure always returns auto_retry=False; retry is a new, separately billed task requiring an eligible terminal failure",
    "binding_required_for_dispatch": ["expected_previs_sha256", "expected_storyboard_revision"],
    # 靜態清單只列「無條件」欄位；首幀綁定為條件性（shot.first_frame 存在才要求），
    # 以 production_prepare_video 回傳的 binding.first_frame_required / expected_first_frame_sha256 為準。
    "conditional_binding": {
        "expected_first_frame_sha256": "required only when the shot has a first_frame (see production_prepare_video.binding)"
    },
    "writeback": "terminal tasks are auto-QC'd and written back to the canvas by the runtime scheduler",
    "late_output_policy": "superseded or stale outputs are rejected and preserved in history; they never overwrite the selected version",
    "scopes": {
        "read": "read-only tools and all MCP resources",
        "write": "mutating canvas tools (upsert/confirm/create_shot/record)",
        "generate": "generation tools (dispatch/retry/render_previs/targeted_retake) in addition to write",
    },
    "source": "printfilm_studio/production_dispatch.py + production_lifecycle.py:classify_failure",
}


def execution_policy() -> dict[str, Any]:
    return _fresh({"policy": EXECUTION_POLICY})


ARTIFACT_CONTRACT: dict[str, Any] = {
    "previs": {
        "fields": ["shot_id", "project_id", "storyboard_revision", "asset_revisions", "sha256", "artifact_path", "artifact_url", "size_bytes", "rendered_at"],
        "binding": "sha256 + storyboard_revision + asset_revisions are pinned at render time and re-verified before dispatch",
    },
    "video": {
        "fields": ["task_id", "model_id", "media_path", "media_url", "previs_sha256", "storyboard_revision", "qc_report"],
        "binding": "output recorded only when task is current, previs/revision match, and media QC passes",
    },
    "identity_reference": {
        "payload_key": "identity_references",
        "schema": 1,
        "placeholder_format": "identity-sheet:{sheet_asset_id}:{sha256}",
        "note": "task payload carries the fixed manifest; short-lived signed URLs are minted only at send time and are never persisted",
        "source": "services/drama/reference_resolver.py",
    },
    "selection": "generated artifacts are immutable; selecting a version never overwrites generated history (video_history retained)",
}


def artifacts_contract() -> dict[str, Any]:
    return _fresh({"contract": ARTIFACT_CONTRACT})


# ---------------------------------------------------------------------------
# Live builders over existing registries/snapshots (credential-free fields only,
# mirroring the discover_models redaction contract).
# ---------------------------------------------------------------------------

def _enum_text(value: Any) -> str:
    return str(getattr(value, "value", value))


def system_overview() -> dict[str, Any]:
    from app.printfilm_studio.mcp_server import MCP_TOOLS

    return _fresh(
        {
            "server": "printfilm-universal-director",
            "tool_count": len(MCP_TOOLS),
            "resource_count": len(STATIC_RESOURCE_METADATA),
            "resource_template_count": len(RESOURCE_TEMPLATES),
            "source_seal_authority": "repository_and_source_invariants_only",
            "production_ready": False,
        }
    )


def capabilities_summary() -> dict[str, Any]:
    from app.printfilm_studio.mcp_server import MCP_TOOLS

    return _fresh(
        {
            "tools": [
                {
                    "name": spec.name,
                    "mutating": spec.mutating,
                    "project_scoped": spec.project_scoped,
                    "risk_level": spec.risk_level,
                    "read_only": not spec.mutating,
                }
                for spec in MCP_TOOLS
            ]
        }
    )


def models_catalog() -> dict[str, Any]:
    snapshot = get_routing_snapshot()
    return _fresh(
        {
            "logical_models": [
                {
                    "id": m.id,
                    "name": m.name,
                    "capability": m.capability,
                    "enabled": m.enabled,
                    "strategy_id": m.strategy_id,
                }
                for m in snapshot.logical_models
            ]
        }
    )


def engines_routes() -> dict[str, Any]:
    snapshot = get_routing_snapshot()
    return _fresh(
        {
            "defaults": snapshot.default_models.model_dump(),
            "channels": [
                {
                    "id": ch.id,
                    "name": ch.name,
                    "protocol": ch.protocol,
                    "enabled": ch.enabled,
                    "model_count": len(ch.models),
                }
                for ch in snapshot.channels
            ],
        }
    )


def engines_registry_list() -> dict[str, Any]:
    from app.services.engines import get_engine_registry

    registry = get_engine_registry()
    entries: list[dict[str, Any]] = []
    for manifest in registry.manifests():
        try:
            compatibility = registry.compatibility(manifest)
        except Exception as exc:  # noqa: BLE001 — one bad manifest must not fail the catalog
            compatibility = {"status": "ERROR", "detail": type(exc).__name__}
        runtime = getattr(manifest, "runtime", None)
        # Track3 P2：VRAM 規格位於 manifest.hardware（ManifestHardware），非頂層；
        # 優先讀 hardware，缺值才回退頂層舊欄位（向下相容）。
        hardware = getattr(manifest, "hardware", None)

        def _hardware_value(field_name: str) -> Any:
            if isinstance(hardware, dict):
                return hardware.get(field_name)
            return getattr(hardware, field_name, None)

        min_vram = _hardware_value("min_vram_gb")
        if min_vram is None:
            min_vram = getattr(manifest, "min_vram_gb", None)
        recommended_vram = _hardware_value("recommended_vram_gb")
        if recommended_vram is None:
            recommended_vram = getattr(manifest, "recommended_vram_gb", None)
        entries.append(
            {
                "key": manifest.key,
                "manifest_id": manifest.manifest_id,
                "model_name": manifest.model_name,
                "capability": _enum_text(manifest.capability),
                "adapter_id": manifest.adapter_id,
                "runtime_kind": _enum_text(getattr(runtime, "kind", "")),
                "min_vram_gb": min_vram,
                "recommended_vram_gb": recommended_vram,
                "compatibility": compatibility,
            }
        )
    return _fresh({"engines": entries})


def workflows_catalog() -> dict[str, Any]:
    from app.services.comfyui.workflow_registry import get_workflow_registry

    registry = get_workflow_registry()
    return _fresh(
        {
            "workflows": [
                {
                    "key": template.key,
                    "workflow_id": template.workflow_id,
                    "version": template.version,
                    "task_category": template.task_category,
                    "output_type": template.output_type,
                    "served_model_ids": template.served_model_ids,
                    "enabled": template.enabled,
                    "status": template.status,
                    "source": template.source,
                }
                for template in registry.templates()
            ]
        }
    )


def tasks_lifecycle() -> dict[str, Any]:
    return _fresh(
        {
            "terminal_statuses": list(TASK_TERMINAL),
            "retryable_shot_statuses": sorted(RETRYABLE_SHOT_STATUSES),
            "failure_categories": list(FAILURE_CATEGORIES),
            "auto_retry": False,
            "retry_policy": "retry creates a new billed task only for eligible terminal failures (failed/qc_failed/cancelled) after upstream termination is confirmed",
        }
    )


# ---------------------------------------------------------------------------
# Registry metadata: 11 concrete resources + 2 templates = the KNIFE-08 set.
# ---------------------------------------------------------------------------

STATIC_RESOURCE_BUILDERS = {
    "filmprint://system/overview": system_overview,
    "filmprint://capabilities": capabilities_summary,
    "filmprint://models/catalog": models_catalog,
    "filmprint://engines/registry": engines_registry_list,
    "filmprint://engines/routes": engines_routes,
    "filmprint://workflows/catalog": workflows_catalog,
    "filmprint://tasks/lifecycle": tasks_lifecycle,
    "filmprint://qc/policy": qc_policy,
    "filmprint://execution/policy": execution_policy,
    "filmprint://errors/catalog": errors_catalog,
    "filmprint://artifacts/contract": artifacts_contract,
}

STATIC_RESOURCE_METADATA: tuple[dict[str, Any], ...] = (
    {"uri": "filmprint://system/overview", "name": "System overview", "description": "Server identity, tool/resource counts and seal scope.", "mimeType": "application/json"},
    {"uri": "filmprint://capabilities", "name": "Tool capabilities", "description": "Unified registry summary: name, mutating, project-scoped and risk level per tool.", "mimeType": "application/json"},
    {"uri": "filmprint://models/catalog", "name": "Model catalog", "description": "Configured logical models from the routing snapshot (credential-free).", "mimeType": "application/json"},
    {"uri": "filmprint://engines/registry", "name": "Engine registry", "description": "Engine manifests with adapter/runtime kinds, VRAM requirements and compatibility.", "mimeType": "application/json"},
    {"uri": "filmprint://engines/routes", "name": "Engine routes", "description": "Routing snapshot channels and defaults (credential-free).", "mimeType": "application/json"},
    {"uri": "filmprint://workflows/catalog", "name": "Workflow catalog", "description": "Registered ComfyUI workflow templates with served models, enabled flag and status.", "mimeType": "application/json"},
    {"uri": "filmprint://tasks/lifecycle", "name": "Task lifecycle", "description": "Terminal statuses, retryable shot statuses and the failure taxonomy (auto_retry always false).", "mimeType": "application/json"},
    {"uri": "filmprint://qc/policy", "name": "QC policy", "description": "Converged QC statuses, rules and bounds imported from continuity_qc.", "mimeType": "application/json"},
    {"uri": "filmprint://execution/policy", "name": "Execution policy", "description": "Billing ownership, dispatch binding, writeback and scope rules.", "mimeType": "application/json"},
    {"uri": "filmprint://errors/catalog", "name": "Error catalog", "description": "Structured JSON-RPC, permission and production error codes with failure categories.", "mimeType": "application/json"},
    {"uri": "filmprint://artifacts/contract", "name": "Artifact contract", "description": "Previs/video artifact fields, bindings and selection rules.", "mimeType": "application/json"},
)

RESOURCE_TEMPLATES: tuple[dict[str, Any], ...] = (
    {"uriTemplate": "filmprint://projects/{project_id}/snapshot", "name": "Project snapshot", "description": "Four-stage production status snapshot for one project (project-scoped).", "mimeType": "application/json"},
    {"uriTemplate": "filmprint://runs/{run_id}/snapshot", "name": "Run snapshot", "description": "TaskRun snapshot for one production run (project-scoped).", "mimeType": "application/json"},
)


def list_resources() -> list[dict[str, Any]]:
    return [dict(row) for row in STATIC_RESOURCE_METADATA]


def list_resource_templates() -> list[dict[str, Any]]:
    return [dict(row) for row in RESOURCE_TEMPLATES]


def read_static_resource(uri: str) -> dict[str, Any] | None:
    builder = STATIC_RESOURCE_BUILDERS.get(uri)
    return builder() if builder is not None else None
