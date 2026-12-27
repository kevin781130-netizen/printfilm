"""Safe public read model for the local model library UI.

This module deliberately omits all absolute and relative filesystem paths. A
pack being discovered does not mean its runtime or LoRA support is verified.
"""
from __future__ import annotations

import re
from typing import Any


def _h3_gate_for_sha(sha: Any) -> str | None:
    """H3 S2：元件 sha256 屬 H3 S1 清單的 LoRA 時回 "PASS" 或阻擋碼；不屬 H3 回 None（restricted 一律不放行）。"""
    from app.printfilm_studio import h3_model_inventory as inventory
    from app.services.h3_lora_adapter import LoraAdapterError, resolve_h3_lora

    if not isinstance(sha, str):
        return None
    try:
        entries = inventory.load_h3_inventory()["entries"]
    except inventory.InventoryError:
        return "LORA_INVENTORY_INVALID"
    entry = next((e for e in entries if e["kind"] == "loras" and e["sha256"] == sha), None)
    if entry is None:
        return None
    try:
        resolve_h3_lora({"id": entry["id"], "sha256": sha})
    except LoraAdapterError as exc:
        return exc.code
    return "PASS"


_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def _valid_sha(value: Any) -> bool:
    return isinstance(value, str) and _SHA256_RE.match(value) is not None


def h3_lora_sha_binding(lora_refs: Any, loaded_file_sha256: Any) -> dict[str, Any]:
    """H3 S2 P3-1：派發時把「實際載入檔 sha256」綁到 S1 清單的 sha256（fail-closed、整批拒）。

    lora_refs: [{"id", "sha256"}, ...]；loaded_file_sha256: {id: 載入檔實際 sha256}。
    回傳 {"blocker": None|LORA_SHA_MISMATCH|LORA_SHA_UNKNOWN, "lora_refs": [{id, sha256, loaded_file_sha256, sha_match}]}。
    任一項 sha 與清單不符 → MISMATCH（優先）；缺 sha／不在清單／格式不合／清單載入失敗 → UNKNOWN。
    """
    from app.printfilm_studio import h3_model_inventory as inventory

    unknown = {"blocker": "LORA_SHA_UNKNOWN", "lora_refs": []}
    if not isinstance(lora_refs, list) or not lora_refs or not isinstance(loaded_file_sha256, dict):
        return unknown
    try:
        by_id = {e["id"]: e["sha256"] for e in inventory.load_h3_inventory()["entries"] if e["kind"] == "loras"}
    except inventory.InventoryError:
        return unknown
    rows: list[dict[str, Any]] = []
    mismatch = missing = False
    for ref in lora_refs:
        ref_id = ref.get("id") if isinstance(ref, dict) else None
        claimed = ref.get("sha256") if isinstance(ref, dict) else None
        loaded = loaded_file_sha256.get(ref_id) if isinstance(ref_id, str) else None
        expected = by_id.get(ref_id) if isinstance(ref_id, str) else None
        row = {"id": ref_id, "sha256": claimed, "loaded_file_sha256": loaded, "sha_match": False}
        rows.append(row)
        if expected is None or not _valid_sha(claimed) or not _valid_sha(loaded):
            missing = True
        elif claimed != expected or loaded != expected:
            mismatch = True
        else:
            row["sha_match"] = True
    blocker = "LORA_SHA_MISMATCH" if mismatch else ("LORA_SHA_UNKNOWN" if missing else None)
    return {"blocker": blocker, "lora_refs": rows}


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
                h3_gate = _h3_gate_for_sha(component.get("sha256"))
                file_sha = component.get("sha256")
                sha_match = h3_gate is not None and _valid_sha(file_sha)
                lora_ok = h3_gate == "PASS" and dispatchable and status == "PRESENT"
                if not _valid_sha(file_sha):
                    lora_blocker = "LORA_SHA_UNKNOWN"
                elif h3_gate is None:
                    lora_blocker = "LORA_ENGINE_NO_INJECTION"
                elif h3_gate != "PASS":
                    lora_blocker = h3_gate
                elif not lora_ok:
                    lora_blocker = dispatch_blocker or (status if status != "PRESENT" else "RUNTIME_NOT_VERIFIED")
                else:
                    lora_blocker = None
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
                    "dispatchable": lora_ok,
                    "dispatch_blocker": lora_blocker,
                    "loaded_file_sha256": file_sha,
                    "sha_match": sha_match,
                    **({"h3_gate": h3_gate} if h3_gate is not None else {}),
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
