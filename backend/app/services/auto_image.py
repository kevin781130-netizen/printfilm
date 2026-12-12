"""Opt-in, operator-approved ComfyUI image routes. No cloud fallback."""
import asyncio
import hashlib
import json

from app.services.model_selection_policy import ModelEvidence, select_model


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def pack_digest(pack):
    return fingerprint([pack["model"], pack["adapter_id"], pack["components"]])


def bound_pack(packs, binding):
    matches = [p for p in packs if (p.get("model") or {}).get("id") == binding.get("pack_id")]
    if len(matches) != 1:
        return False
    pack = matches[0]
    return (pack.get("status") == "DISCOVERED" and pack.get("adapter_status") == "REGISTERED"
            and "image" in pack["model"]["capabilities"] and bool(pack.get("components"))
            and all(c.get("status") == "PRESENT" and c.get("sha256") for c in pack["components"] if c.get("required", True))
            and pack_digest(pack) == binding.get("pack_sha256"))


def budget(stats, binding):
    devices = stats.get("devices") or []
    if len(devices) != 1 or devices[0].get("type") != "cuda":
        return 0
    free = devices[0].get("vram_free")
    cap = binding.get("budget_mib")
    if type(free) is not int or type(cap) is not int or cap <= 0:
        return 0
    return min(cap, free // (1024 * 1024))


def workload(tool, params, count):
    if (tool, count) not in {("t2i", 0), ("i2i", 1)} or params.get("lora_selections") or params.get("steps") is not None:
        raise ValueError("自動選模目前支援無 LoRA 的文生圖或單張參考圖，其他模式請手動選模")
    return json.dumps([tool, params.get("resolution") or "2K", params.get("ratio") or "1:1",
                       str(params.get("pack") or "1")], separators=(",", ":"))


async def choose(db, tool, params, count):
    from app.config import get_settings
    from app.services import model_state
    from app.services.comfyui.client import ComfyUIClient, ComfyUIError
    from app.services.comfyui.model_evidence import current_context
    from app.services.comfyui.workflow_registry import get_workflow_registry, compatibility, WorkflowRegistryError
    from app.services.engine_channels import LOCAL_IMAGE_CHANNEL_IDS
    from app.services.logical_model_router import configured_recommendation_routes, resolve_logical_model_candidates
    from app.services.model_pack_discovery import scan_configured_model_packs

    key = workload(tool, params, count)
    bindings = [b for b in get_settings().auto_image_bindings if b.get("workload") == json.loads(key)]
    if not bindings:
        raise ValueError("此規格尚未設定已驗收的本機模型，請手動選模")
    packs = (await asyncio.to_thread(scan_configured_model_packs))["packs"]
    facts, choices = {}, {}
    for route_key, route in configured_recommendation_routes("image").items():
        logical, channel, upstream = route_key
        if channel not in LOCAL_IMAGE_CHANNEL_IDS or route.protocol != "comfyui" or logical != f"{channel}:{upstream}":
            continue
        if len(resolve_logical_model_candidates("image", logical)) != 1:
            continue
        matches = [b for b in bindings if b.get("model_id") == logical and bound_pack(packs, b)]
        if len(matches) != 1:
            continue
        binding = matches[0]
        try:
            template = get_workflow_registry().select(upstream, output_type="image", has_reference=bool(count))
            client = ComfyUIClient(route.base_url)
            if template.key != binding.get("workflow") or client.origin != binding.get("origin"):
                continue
            if compatibility(template, await client.object_info())["status"] != "COMPATIBLE":
                continue
            ctx = await current_context(client, template, online=True)
            if not ctx.runtime_identity or ctx.runtime_identity.endswith("@unknown") or ctx.as_row_values() != binding.get("context"):
                continue
            result = await model_state.subject_state(db, "model", logical, ctx)
            if result["state"] != "INFERENCE_VERIFIED":
                continue
            available = budget(await client.system_stats(), binding)
        except (ComfyUIError, WorkflowRegistryError, TimeoutError):
            continue
        facts[route_key] = ModelEvidence(modes=frozenset({tool}), authorized=True, local=True,
            adapter_verified=True, components_complete=True, ready=True, workload_key=key,
            required_vram_mib=binding.get("required_mib"), usable_vram_mib=available,
            benchmark_key=binding.get("benchmark") or "", quality_score=binding.get("quality"),
            latency_ms=binding.get("latency_ms"))
        choices[route_key] = {"model_id": logical, "workflow_id": template.key, "binding": fingerprint(binding)}
    selected = select_model(tuple(facts), facts, mode=tool, workload_key=key).selected
    if selected is None:
        raise ValueError("找不到符合模型包、工作流、推論驗證及顯存需求的本機模型")
    return choices[selected]


async def recheck(db, tool, params, count):
    if not params.get("auto_binding"):
        return
    chosen = await choose(db, tool, params, count)
    if (chosen["model_id"] != params.get("model_id") or chosen["binding"] != params["auto_binding"]
            or params.get("workflow_id") not in (None, chosen["workflow_id"])):
        raise ValueError("模型或執行條件已改變，請重新選模")
    params["workflow_id"] = chosen["workflow_id"]
