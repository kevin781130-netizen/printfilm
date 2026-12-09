"""LoRA 派發閘門：依實際路由的 Engine 能力與 Workflow 支援程度決定能否派發，而不是全域拒絕。

- 沒有選 LoRA（或全部停用）→ 不檢查。
- 路由不是本機 ComfyUI（雲端、H3 sd.cpp 等）→ 仍維持 LORA_RUNTIME_ADAPTER_NOT_IMPLEMENTED；
  H3 sd.cpp 的 LoRA 行為保持原樣，不套用 ComfyUI 的 Graph 注入。
- 本機 ComfyUI：Workflow 必須宣告 LoRA 錨點，且 LoRA 在 Template 的相容清單中。
"""
from __future__ import annotations

from typing import Any

from .graph import WorkflowError, parse_lora_selections
from .workflow_registry import WorkflowRegistryError, get_workflow_registry

NOT_IMPLEMENTED = "LORA_RUNTIME_ADAPTER_NOT_IMPLEMENTED"


def resolve_media_route(kind: str, model_id: str | None):
    """取得本次會使用的路由（不發出網路請求）；找不到時回傳 None。"""
    from app.services.logical_model_router import resolve_logical_model, resolve_logical_model_id

    logical = resolve_logical_model_id(kind, model_id)  # type: ignore[arg-type]
    return resolve_logical_model(kind, logical) if logical else None  # type: ignore[arg-type]


def lora_dispatch_blocker(kind: str, model_id: str | None, raw_selections: Any, *, has_reference: bool = False,
                          workflow_id: str | None = None, route: Any = None) -> str | None:
    """回傳阻擋原因（錯誤碼: 說明），可派發時回傳 None。"""
    if not raw_selections or (isinstance(raw_selections, list)
                              and all(isinstance(i, dict) and i.get("enabled") is False for i in raw_selections)):
        return None
    if kind not in {"image", "video"}:
        return f"{NOT_IMPLEMENTED}: 此類型不支援 LoRA"
    if route is None:
        try:
            route = resolve_media_route(kind, model_id)
        except (ValueError, LookupError):
            route = None
    if route is None or getattr(route, "protocol", "") != "comfyui":
        return f"{NOT_IMPLEMENTED}: 目前選用的推論引擎沒有可驗證的 LoRA 注入（只有本機 ComfyUI Workflow 支援）"
    try:
        selections = [item for item in parse_lora_selections(raw_selections) if item.enabled]
    except WorkflowError as exc:
        return f"{exc.code}: {exc}"
    if not selections:
        return None
    try:
        template = get_workflow_registry().select(route.upstream_model, output_type=kind, has_reference=has_reference,
                                                  workflow_id=workflow_id)
    except WorkflowRegistryError as exc:
        return f"{exc.code}: {exc}"
    if not template.data.get("lora_anchors"):
        return f"LORA_NOT_SUPPORTED_BY_WORKFLOW: Workflow {template.key} 沒有宣告 LoRA 注入錨點"
    policy = template.data.get("lora_policy") or {}
    if policy.get("mode", "declared") == "declared":
        allowed = set(policy.get("compatible_loras") or [])
        unknown = [item.name for item in selections if item.name not in allowed]
        if unknown:
            return "LORA_COMPATIBILITY_UNVERIFIED: " + "、".join(unknown) + f" 未列入 {template.key} 的相容清單"
    return None


async def comfyui_lora_catalog() -> dict[str, Any]:
    """本機 ComfyUI 路由可用的 LoRA（不含任何路徑）。

    以實際設定的 `localai-image`／`local-video` 渠道（protocol=comfyui）為準；model_id 用邏輯模型 ID，
    讓前端依目前選擇的模型過濾。ComfyUI 正在執行時以 /object_info 確認 LoRA 檔案存在；
    受管模式尚未啟動時只列出 Template 宣告的相容 LoRA（status=DECLARED），派發時仍會再以 object_info 驗證。
    """
    from app.services.model_settings import get_routing_snapshot

    from .client import ComfyUIClient
    from .provider import cached_object_info
    from .workflow_registry import compatibility

    loras: list[dict[str, Any]] = []
    workflows: list[dict[str, Any]] = []
    try:
        snapshot = get_routing_snapshot()
    except Exception:  # noqa: BLE001 - 沒有路由設定時不提供本機 LoRA
        return {"loras": loras, "workflows": workflows}
    registry = get_workflow_registry()
    for channel in snapshot.channels:
        if channel.id not in {"localai-image", "local-video"} or channel.protocol != "comfyui" or not channel.enabled:
            continue
        info: dict[str, Any] | None = None
        try:
            info = await cached_object_info(ComfyUIClient(channel.base_url))
        except Exception:  # noqa: BLE001 - Runtime 未啟動
            info = None
        for served in channel.models or []:
            logical_id = f"{channel.id}:{served}"
            for template in registry.templates():
                if served not in template.served_model_ids:
                    continue
                compat = compatibility(template, info)
                workflows.append({**template.public(), "model_id": logical_id, "compatibility": compat["status"],
                                  "problems": compat["problems"][:5]})
                if not template.data.get("lora_anchors"):
                    continue
                present = set(compat["available_loras"]) if info is not None else None
                for name in (template.data.get("lora_policy") or {}).get("compatible_loras") or []:
                    entry_id = f"comfyui-lora:{name}"
                    if any(item["id"] == entry_id and item["model_id"] == logical_id for item in loras):
                        continue
                    status = "DECLARED" if present is None else ("PRESENT" if name in present else "MISSING")
                    ok = status != "MISSING"
                    loras.append({"id": entry_id, "model_id": logical_id, "component_id": name, "name": name,
                                  "status": status, "compatible_capabilities": [template.output_type],
                                  "selectable": ok, "configurable": ok, "selection_blocker": None if ok else "MISSING_DEPENDENCY",
                                  "dispatchable": ok, "dispatch_blocker": None if ok else "MISSING_DEPENDENCY",
                                  "engine": "comfyui", "anchor": "model_only"})
    return {"loras": loras, "workflows": workflows}
