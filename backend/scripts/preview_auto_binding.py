"""Read-only draft for an operator who verified pack-to-engine correspondence."""
import argparse
import asyncio
import json


async def preview(args):
    from app.database import AsyncSessionLocal
    from app.services import model_state
    from app.services.auto_image import bound_pack, pack_digest
    from app.services.comfyui.client import ComfyUIClient
    from app.services.comfyui.model_evidence import current_context
    from app.services.comfyui.workflow_registry import get_workflow_registry
    from app.services.engine_channels import LOCAL_IMAGE_CHANNEL_IDS
    from app.services.logical_model_router import resolve_logical_model_candidates
    from app.services.model_pack_discovery import scan_configured_model_packs

    routes = resolve_logical_model_candidates("image", args.model)
    if len(routes) != 1:
        raise SystemExit("Require one enabled image route")
    route = routes[0]
    if (route.protocol != "comfyui" or route.channel_id not in LOCAL_IMAGE_CHANNEL_IDS
            or args.model != f"{route.channel_id}:{route.upstream_model}"):
        raise SystemExit("Require an exact local ComfyUI model ID")
    packs = scan_configured_model_packs()["packs"]
    matches = [p for p in packs if (p.get("model") or {}).get("id") == args.pack]
    if len(matches) != 1 or matches[0].get("status") != "DISCOVERED":
        raise SystemExit("Require a unique registered image pack")
    binding = dict(pack_id=args.pack, pack_sha256=pack_digest(matches[0]))
    if not bound_pack(packs, binding):
        raise SystemExit("Incomplete image pack")
    template = get_workflow_registry().select(route.upstream_model, output_type="image", has_reference=args.tool == "i2i")
    client = ComfyUIClient(route.base_url)
    ctx = await current_context(client, template, online=True)
    async with AsyncSessionLocal() as db:
        state = await model_state.subject_state(db, "model", args.model, ctx)
    if state["state"] != "INFERENCE_VERIFIED" or not ctx.runtime_identity or ctx.runtime_identity.endswith("@unknown"):
        raise SystemExit("Require current verified inference on this workflow")
    binding.update(model_id=args.model, workflow=template.key, context=ctx.as_row_values(), origin=client.origin,
                   workload=[args.tool, args.resolution, args.ratio, str(args.count)],
                   required_mib=args.required_mib, budget_mib=args.budget_mib)
    print(json.dumps([binding], separators=(",", ":")))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("model", "pack", "ratio", "resolution"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--tool", choices=("t2i", "i2i"), required=True)
    for name in ("count", "required-mib", "budget-mib"):
        parser.add_argument("--" + name, type=int, required=True)
    asyncio.run(preview(parser.parse_args()))
