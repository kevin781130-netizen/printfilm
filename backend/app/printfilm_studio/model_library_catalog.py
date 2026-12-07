"""Safe public read model for the local model library UI.

This module deliberately omits all absolute and relative filesystem paths. A
pack being discovered does not mean its runtime or LoRA support is verified.
"""
from __future__ import annotations

from typing import Any


def public_model_library_catalog(scan: dict[str, Any], *, discovery_enabled: bool) -> dict[str, Any]:
    """Project a model-pack scan into a path-free API contract for the frontend."""
    models: list[dict[str, Any]] = []
    loras: list[dict[str, Any]] = []

    for pack in scan.get("packs", []):
        if not isinstance(pack, dict) or not isinstance(pack.get("model"), dict):
            continue
        model = pack["model"]
        model_id = str(model.get("id") or "")
        if not model_id:
            continue
        components: list[dict[str, Any]] = []
        capabilities = list(model.get("capabilities") or [])
        runtime = str(pack.get("runtime_compatibility") or "NOT_VERIFIED")
        model_status = str(pack.get("status") or "INVALID_MANIFEST")
        adapter_status = str(pack.get("adapter_status") or "NOT_EVALUATED")
        configurable = model_status == "DISCOVERED" and adapter_status == "REGISTERED"
        dispatchable = configurable and runtime == "VERIFIED"
        selection_blocker = None if configurable else (
            "ADAPTER_REQUIRED" if adapter_status != "REGISTERED" else model_status
        )
        dispatch_blocker = None if dispatchable else (
            selection_blocker or "RUNTIME_NOT_VERIFIED"
        )

        for component in pack.get("components", []):
            if not isinstance(component, dict):
                continue
            component_id = str(component.get("id") or "")
            kind = str(component.get("kind") or "")
            status = str(component.get("status") or "UNKNOWN")
            public_component = {
                "id": component_id,
                "kind": kind,
                "required": bool(component.get("required", True)),
                "depends_on": list(component.get("depends_on") or []),
                "missing_dependencies": list(component.get("missing_dependencies") or []),
                "status": status,
                "size_bytes": component.get("size_bytes"),
                "sha256": component.get("sha256"),
            }
            components.append(public_component)
            if kind == "lora" and component_id:
                loras.append({
                    "id": f"{model_id}:{component_id}",
                    "model_id": model_id,
                    "component_id": component_id,
                    "name": f"{model.get('name') or model_id} · {component_id}",
                    "status": status,
                    "size_bytes": component.get("size_bytes"),
                    "sha256": component.get("sha256"),
                    "compatible_capabilities": capabilities,
                    # The UI may save a planned selection; dispatch remains locked
                    # until an engine adapter declares and verifies LoRA support.
                    "selectable": False,
                    "configurable": configurable and status == "PRESENT",
                    "selection_blocker": None if configurable and status == "PRESENT" else (
                        status if status != "PRESENT" else selection_blocker
                    ),
                    "dispatchable": False,
                    "dispatch_blocker": "LORA_RUNTIME_ADAPTER_NOT_IMPLEMENTED",
                })

        models.append({
            "id": model_id,
            "name": str(model.get("name") or model_id),
            "version": str(model.get("version") or ""),
            "family": str(model.get("family") or ""),
            "architecture": str(model.get("architecture") or ""),
            "capabilities": capabilities,
            "status": model_status,
            "discovery_status": str(pack.get("discovery_status") or model_status),
            "adapter_status": adapter_status,
            "adapter_id": pack.get("adapter_id"),
            "runtime_compatibility": runtime,
            # Configuration is allowed once the manifest, required files and trusted
            # architecture adapter are present. Dispatch additionally requires a
            # separate runtime/hardware verification gate.
            "selectable": dispatchable,
            "configurable": configurable,
            "dispatchable": dispatchable,
            "selection_blocker": selection_blocker,
            "dispatch_blocker": dispatch_blocker,
            "components": components,
            "component_load_order": list(pack.get("component_load_order") or []),
            # Scanner exceptions can include absolute paths from the host OS. Keep
            # diagnostics path-free; status and component checks remain explicit.
            "errors": (["One or more model-pack checks failed; filesystem details are hidden."]
                       if pack.get("errors") else []),
        })

    models.sort(key=lambda item: (item["name"].casefold(), item["id"]))
    loras.sort(key=lambda item: (item["name"].casefold(), item["id"]))
    root_error_messages = {
        "TOO_MANY_ROOTS": "Too many model-pack roots are configured",
        "UNSAFE_ROOT": "A configured model-pack root is unsafe and was skipped",
        "ROOT_UNAVAILABLE": "A configured model-pack root is unavailable",
        "UNSAFE_PACK_DIRECTORY": "An unsafe model-pack directory was skipped",
        "ROOT_UNREADABLE": "A configured model-pack root could not be listed",
    }
    root_errors = [
        {
            "code": str(item.get("code") or "ROOT_ERROR"),
            "message": root_error_messages.get(str(item.get("code") or ""), "A model-pack root could not be scanned"),
        }
        for item in scan.get("root_errors", [])
        if isinstance(item, dict)
    ]
    return {
        "schema_version": 1,
        "discovery_enabled": bool(discovery_enabled),
        "models": models,
        "loras": loras,
        "root_errors": root_errors,
        "runtime_note": "DISCOVERED does not prove runtime compatibility; local inference remains disabled until hardware validation.",
    }
