"""Public feature availability and credential-free local runtime readiness status."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query

from app.config import get_settings


router = APIRouter(prefix="/capabilities", tags=["capabilities"])


@router.get(
    "",
    summary="获取公开功能开关",
    description="无需登录，返回当前服务的公开功能开关，包括漫剧语音生成是否启用。",
    response_description="公开功能开关",
)
async def capabilities() -> dict[str, bool]:
    settings = get_settings()
    result = {"drama_voice_generation_enabled": settings.drama_voice_generation_enabled}
    # Preserve the legacy response shape while the new workspace is disabled.
    if settings.printfilm_studio_enabled:
        result["printfilm_studio_enabled"] = True
    return result


@router.get(
    "/runtime-status",
    summary="获取本地模型、引擎与 GPU 租约权威运行状态",
    description=(
        "由 Backend 权威汇总本地 Provider 可用性、模型就绪状态、Engine Hooks 配置与 "
        "GPU Residency/Lease 摘要（绝不泄露任何凭据或假报 READY）。"
    ),
)
async def runtime_status(
    probe: bool = Query(
        default=False,
        description="是否即时向已启用的本地 Provider 发起 /models 探针检查",
    ),
) -> dict[str, Any]:
    from app.printfilm_studio.mcp_server import MCP_TOOLS
    from app.services.engine_channels import LOCAL_ENGINE_CHANNEL_IDS, is_local_video_channel
    from app.services.engine_hooks import engine_hooks_status
    from app.services.gpu_lease import get_gpu_lease_manager
    from app.services.model_settings import get_routing_snapshot
    from app.services.provider_adapters import ProviderConnection, resolve_provider_adapter

    hooks = engine_hooks_status()
    gpu_manager = get_gpu_lease_manager()
    gpu_snap = gpu_manager.snapshot()
    recovery = gpu_manager.read_recovery_state()

    routing = get_routing_snapshot()
    local_channels = [
        ch
        for ch in routing.channels
        if ch.id in LOCAL_ENGINE_CHANNEL_IDS or ch.protocol == "sdcpp"
    ]

    providers_out: list[dict[str, Any]] = []
    for ch in local_channels:
        caps = list((ch.advanced_config.supported_capabilities if ch.advanced_config else []) or [])
        cap = caps[0] if caps else ("video" if is_local_video_channel(ch.id) or ch.protocol == "sdcpp" else "image")
        models_out: list[dict[str, Any]] = []
        for model_id in ch.models:
            item: dict[str, Any] = {
                "model_id": model_id,
                "capability": cap,
                "readiness": "NOT_PROBED" if ch.enabled else "DISABLED",
                "reachable": None,
                "error_code": "",
            }
            if probe and ch.enabled and ch.base_url:
                try:
                    conn = ProviderConnection(
                        provider_id=ch.id,
                        protocol=ch.protocol,
                        api_format=ch.api_format,
                        base_url=ch.base_url,
                        upstream_model=model_id,
                        api_key="",
                    )
                    adapter = resolve_provider_adapter(conn.protocol, conn.api_format, cap)
                    pr = await adapter.probe(conn)
                    item["readiness"] = pr.readiness_state
                    item["reachable"] = pr.reachable
                    item["error_code"] = pr.error_code
                    item["latency_ms"] = pr.latency_ms
                except Exception as exc:  # noqa: BLE001
                    item["readiness"] = "UNAVAILABLE"
                    item["reachable"] = False
                    item["error_code"] = type(exc).__name__
            models_out.append(item)

        providers_out.append(
            {
                "channel_id": ch.id,
                "name": ch.name,
                "protocol": ch.protocol,
                "enabled": ch.enabled,
                "capabilities": caps or [cap],
                "models": models_out,
            }
        )

    return {
        "engine_hooks": {
            eng: {
                "engine": info.get("engine", eng),
                "configured": bool(info.get("configured", False)),
                "mode": info.get("mode", "not_configured"),
                "error": info.get("error", ""),
            }
            for eng, info in hooks.items()
        },
        "gpu": {
            "active_lease_count": len(gpu_snap.get("active_leases") or {}),
            "manual_recovery_required_count": len(gpu_snap.get("manual_recovery_leases") or []),
            "recovery_state": (recovery or {}).get("state", "UNINITIALIZED"),
            "residency": gpu_snap.get("residency") or {},
        },
        "local_providers": providers_out,
        "mcp": {
            "default_readonly": True,
            "tool_count": len(MCP_TOOLS),
        },
    }
