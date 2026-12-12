"""ComfyUI 路由的模型狀態證據收集（接到 `services/model_state.py` 的證據帳本）。

只做讀取與記錄：不載入模型、不啟動 Runtime、不產生 GPU 工作。Runtime 離線時不記錄任何需要 Runtime 的證據，
評估時以「脈絡未確認」處理（見 model_state.evaluate）。LoRA 與基礎模型各是獨立主體：
    model  主體 ID = 邏輯模型 ID（`localai-image:minimax-h3-image`）
    lora   主體 ID = `{邏輯模型 ID}::{LoRA 檔名}`
"""
from __future__ import annotations

import logging
import time
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.services import model_state as ms
from app.services.engine_channels import LOCAL_ENGINE_CHANNEL_IDS

from .client import ComfyUIClient, ComfyUIError
from .contract import template_digest
from .provider import cached_object_info
from .workflow_registry import compatibility, get_workflow_registry

logger = logging.getLogger(__name__)
_LORA_FOLDER = "loras"


def lora_subject_id(logical_model_id: str, lora_name: str) -> str:
    return f"{logical_model_id}::{lora_name}"


async def runtime_identity(client: ComfyUIClient) -> str | None:
    """`comfyui@<version>`；無法連線回傳 None。"""
    try:
        stats = await client.system_stats()
    except Exception:  # noqa: BLE001
        return None
    return f"comfyui@{(stats.get('system') or {}).get('comfyui_version') or 'unknown'}"


_LISTING_TTL = 20.0
_listing_cache: dict[tuple[str, str], tuple[float, list[dict[str, Any]] | None]] = {}


async def _listing(client: ComfyUIClient, folder: str) -> list[dict[str, Any]] | None:
    key = (client.origin, folder)
    cached = _listing_cache.get(key)
    if cached and time.monotonic() - cached[0] < _LISTING_TTL:
        return cached[1]
    items = await client.list_models(folder)
    _listing_cache[key] = (time.monotonic(), items)
    return items


async def file_identity(client: ComfyUIClient, folder: str, name: str) -> dict[str, Any]:
    """單一模型檔的識別資料（模型檔案版本）：檔名 + 大小 + 修改時間（ComfyUI `/experiment/models`）。

    取不到清單時退回 safetensors 內嵌 metadata 的雜湊；兩者都沒有就只剩檔名（identity 較弱，但不會誤判成「已驗證相同」，
    因為指紋仍然隨檔名與可得資訊而定）。路徑不會出現在識別資料中。
    """
    try:
        for item in await _listing(client, folder) or []:
            if item.get("name") == name:
                return {"folder": folder, "name": name, "size": item.get("size"), "modified": item.get("modified")}
    except Exception:  # noqa: BLE001
        pass
    header = None
    try:
        raw = await client.view_metadata(folder, name)
        header = ms.fingerprint([raw]) if raw is not None else None
    except Exception:  # noqa: BLE001
        header = None
    return {"folder": folder, "name": name, "header": header}


async def artifact_fingerprint(client: ComfyUIClient, template) -> str:
    """Template 所有必要模型檔的指紋（模型檔案版本）。"""
    parts = []
    for item in template.data.get("required_models") or []:
        name = template.model_name(item)
        if name:
            parts.append(await file_identity(client, str(item.get("folder") or ""), name))
    return ms.fingerprint(parts)


async def lora_fingerprint(client: ComfyUIClient, name: str) -> str:
    return ms.fingerprint([await file_identity(client, _LORA_FOLDER, name)])


async def current_context(client: ComfyUIClient, template, *, online: bool) -> ms.StateContext:
    """基礎模型 × Workflow 的目前脈絡；離線時 artifact／runtime 為 None（未確認），Workflow 仍可確定。"""
    if not online:
        return ms.StateContext(None, None, template.key, template_digest(template.data))
    return ms.StateContext(await artifact_fingerprint(client, template), await runtime_identity(client), template.key,
                           template_digest(template.data))


async def collect(db: AsyncSession, *, actor_id: int | None = None) -> dict[str, Any]:
    """對所有 comfyui 渠道的 Template 與 LoRA 記錄目前可觀察到的證據；回傳摘要。"""
    from app.services.model_settings import get_routing_snapshot

    summary: dict[str, Any] = {"channels": [], "recorded": 0}
    try:
        snapshot = get_routing_snapshot()
    except Exception:  # noqa: BLE001
        return summary
    registry = get_workflow_registry()
    for channel in snapshot.channels:
        if channel.id not in LOCAL_ENGINE_CHANNEL_IDS or channel.protocol != "comfyui" or not channel.enabled:
            continue
        client = ComfyUIClient(channel.base_url)
        runtime = await runtime_identity(client)
        info = None
        if runtime is not None:
            try:
                info = await cached_object_info(client, refresh=True)
            except Exception:  # noqa: BLE001
                info = None
        online = runtime is not None and info is not None
        entry = {"channel": channel.id, "online": online, "subjects": 0}
        for served in channel.models or []:
            logical = f"{channel.id}:{served}"
            for template in registry.active_templates():
                if served not in template.served_model_ids:
                    continue
                wf = ms.StateContext("", "", template.key, template_digest(template.data))
                await ms.record_evidence(db, "model", logical, "REGISTERED", wf, source="workflow_registry",
                                         detail={"workflow": template.key}, actor_id=actor_id)
                summary["recorded"] += 1
                if not online:
                    continue
                ctx = await current_context(client, template, online=True)
                compat = compatibility(template, info)
                files_ok = not any(p["code"] == "MISSING_MODEL" for p in compat["problems"])
                if files_ok:
                    await ms.record_evidence(db, "model", logical, "DISCOVERED", ms.StateContext(ctx.artifact_fp, ctx.runtime_identity),
                                             source="object_info", actor_id=actor_id)
                status = compat["status"]
                level = {"COMPATIBLE": "COMPATIBLE", "MISSING_DEPENDENCY": "MISSING_DEPENDENCY", "INCOMPATIBLE": "INCOMPATIBLE"}.get(status)
                if level:
                    await ms.record_evidence(db, "model", logical, level, ctx, source="object_info",
                                             detail={"problems": [p["code"] for p in compat["problems"][:6]]}, actor_id=actor_id)
                    if level == "COMPATIBLE":  # 節點與權重都在、Runtime 可連線 = Runtime 可用
                        await ms.record_evidence(db, "model", logical, "AVAILABLE", ctx, source="object_info", actor_id=actor_id)
                summary["recorded"] += 3
                for lora in (template.data.get("lora_policy") or {}).get("compatible_loras") or []:
                    subject = lora_subject_id(logical, lora)
                    present = lora in compat["available_loras"]
                    lctx = ms.StateContext(await lora_fingerprint(client, lora) if present else "", ctx.runtime_identity,
                                           template.key, template_digest(template.data))
                    if not present:
                        await ms.record_evidence(db, "lora", subject, "MISSING_DEPENDENCY",
                                                 ms.StateContext("", ctx.runtime_identity, template.key, lctx.workflow_sha),
                                                 source="object_info", actor_id=actor_id)
                        continue
                    await ms.record_evidence(db, "lora", subject, "DISCOVERED", ms.StateContext(lctx.artifact_fp, ctx.runtime_identity),
                                             source="object_info", actor_id=actor_id)
                    await ms.record_evidence(db, "lora", subject, "REGISTERED", lctx, source="template_declaration", actor_id=actor_id)
                    if status == "COMPATIBLE":
                        await ms.record_evidence(db, "lora", subject, "COMPATIBLE", lctx, source="template_declaration", actor_id=actor_id)
                        await ms.record_evidence(db, "lora", subject, "AVAILABLE", lctx, source="object_info", actor_id=actor_id)
                    summary["recorded"] += 4
                entry["subjects"] += 1
        summary["channels"].append(entry)
    await db.commit()
    return summary


async def record_inference_verified(*, channel_id: str, served_model: str, workflow_key: str, loras: list[str],
                                    base_url: str, artifact: dict[str, Any] | None = None) -> None:
    """成功且通過 Media QC 的真實推論 → INFERENCE_VERIFIED（含基礎模型與當次實際使用的每個 LoRA）。

    盡力而為：任何失敗只寫日誌，不影響生成結果。脈絡在記錄當下重新向 ComfyUI 取得，
    所以證據對應的是「實際跑出這張圖時」的模型檔案、Runtime 與 Workflow。
    """
    try:
        from app.database import AsyncSessionLocal

        client = ComfyUIClient(base_url)
        wid, _, version = workflow_key.partition("@")
        template = get_workflow_registry().get(wid, version)
        logical = f"{channel_id}:{served_model}"
        ctx = await current_context(client, template, online=True)
        if ctx.runtime_identity is None:
            return
        async with AsyncSessionLocal() as db:
            detail = {"artifact": artifact or {}}
            await ms.record_evidence(db, "model", logical, "LOADED", ctx, source="inference", detail=detail)
            await ms.record_evidence(db, "model", logical, "INFERENCE_VERIFIED", ctx, source="inference", detail=detail)
            for lora in loras:
                lctx = ms.StateContext(await lora_fingerprint(client, lora), ctx.runtime_identity, template.key, ctx.workflow_sha)
                await ms.record_evidence(db, "lora", lora_subject_id(logical, lora), "INFERENCE_VERIFIED", lctx, source="inference",
                                         detail={**detail, "combined_with": sorted(loras)})
            await db.commit()
    except Exception:  # noqa: BLE001
        logger.warning("model state evidence skipped", exc_info=True)


async def report(db: AsyncSession) -> list[dict[str, Any]]:
    """所有 comfyui 主體（基礎模型 × Workflow、各 LoRA）的目前有效狀態與派發閘門（唯讀）。"""
    from app.services.model_settings import get_routing_snapshot

    rows: list[dict[str, Any]] = []
    try:
        snapshot = get_routing_snapshot()
    except Exception:  # noqa: BLE001
        return rows
    registry = get_workflow_registry()
    for channel in snapshot.channels:
        if channel.id not in LOCAL_ENGINE_CHANNEL_IDS or channel.protocol != "comfyui" or not channel.enabled:
            continue
        client = ComfyUIClient(channel.base_url)
        runtime = await runtime_identity(client)
        info = None
        if runtime is not None:
            try:
                info = await cached_object_info(client)
            except Exception:  # noqa: BLE001
                info = None
        online = runtime is not None and info is not None
        for served in channel.models or []:
            logical = f"{channel.id}:{served}"
            for template in registry.active_templates():
                if served not in template.served_model_ids:
                    continue
                ctx = await current_context(client, template, online=online)
                result = await ms.subject_state(db, "model", logical, ctx)
                ok, blocker, basis = ms.dispatch_gate(result, runtime_online=online)
                rows.append({"kind": "model", "subject_id": logical, "name": template.public()["name"], "workflow": template.key,
                             "runtime_online": online, **result, "dispatchable": ok, "dispatch_blocker": blocker, "dispatch_basis": basis})
                compat = compatibility(template, info) if online else {"available_loras": []}
                for lora in (template.data.get("lora_policy") or {}).get("compatible_loras") or []:
                    present = lora in compat["available_loras"]
                    lctx = ms.StateContext((await lora_fingerprint(client, lora)) if online and present else (None if not online else ""),
                                           ctx.runtime_identity, template.key, ctx.workflow_sha)
                    lres = await ms.subject_state(db, "lora", lora_subject_id(logical, lora), lctx)
                    lok, lblocker, lbasis = ms.dispatch_gate(lres, runtime_online=online)
                    rows.append({"kind": "lora", "subject_id": lora_subject_id(logical, lora), "name": lora, "workflow": template.key,
                                 "runtime_online": online, **lres, "dispatchable": lok, "dispatch_blocker": lblocker, "dispatch_basis": lbasis})
    return rows
