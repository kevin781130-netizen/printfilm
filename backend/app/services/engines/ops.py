"""模型管理的執行面操作：總覽、驗證、啟動／停止、健康檢查、推論測試與目錄瀏覽。

每個操作都呼叫真實的 Controller／GPU Lease／任務系統；無法完成時回報 FAIL 或 BLOCKED，
不回傳假成功。
"""
from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from . import store
from .contract import EngineReport
from .controller_client import ControllerError
from .profile import EngineProfile, engine_slot_for, required_component_issues
from .registry import EngineRegistryError, get_engine_registry
from .runtimes import KNOWN_UNIMPLEMENTED_RUNTIMES
from .service import LOCAL_ENGINE_CHANNEL_IDS, EngineServiceError, cloud_model_ids, controller, local_logical_model_id

TEST_PROMPT = "A slow cinematic camera push-in on a lighthouse at dusk, gentle waves, soft warm light"


async def _profile_or_404(db: AsyncSession, profile_id: str) -> EngineProfile:
    profile = await store.get_profile(db, profile_id)
    if profile is None:
        raise EngineServiceError("PROFILE_NOT_FOUND", "找不到此模型設定", status_code=404)
    return profile


def _context(profile: EngineProfile):
    try:
        return get_engine_registry().context(profile, controller=controller())
    except EngineRegistryError as exc:
        raise EngineServiceError(exc.code, str(exc)) from None


def _profile_summary(profile: EngineProfile, selection: dict[str, dict[str, Any]]) -> dict[str, Any]:
    registry = get_engine_registry()
    try:
        manifest = registry.manifest(profile.manifest_id, profile.manifest_version)
    except EngineRegistryError:
        return {**profile.model_dump(mode="json"), "manifest_missing": True, "config_state": "MANIFEST_MISSING",
                "compatibility": {"compatible": False, "problems": [{"code": "MANIFEST_NOT_FOUND", "message": "找不到對應的 Manifest"}]}}
    issues = required_component_issues(manifest, profile)
    blocking = [item for item in issues if item["code"] != "UNKNOWN_COMPONENT"]
    configured_any = any(v.strip() for v in profile.component_paths.values()) or bool(profile.runtime.executable)
    missing_executable = manifest.runtime.kind != "comfyui" and not profile.runtime.executable
    state = "NOT_CONFIGURED" if not configured_any else ("CONFIG_INCOMPLETE" if blocking or missing_executable else "CONFIGURED")
    active_for = [cap for cap, item in selection.items() if item["source"] == "local" and item["profile_id"] == profile.id]
    return {**profile.model_dump(mode="json"), "capability": manifest.capability, "engine_slot": engine_slot_for(manifest),
            "config_state": state, "issues": issues, "active_for": active_for,
            "compatibility": registry.compatibility(manifest)}


async def overview(db: AsyncSession) -> dict[str, Any]:
    """模型管理首頁資料：Manifest、Adapter、Runtime、Profile、運算來源、雲端 Provider 與 Controller 狀態。"""
    from app.services.engine_hooks import engine_hooks_status
    from app.services.gpu_lease import get_gpu_lease_manager
    from app.services.model_settings import get_admin_routing_settings

    registry = get_engine_registry()
    selection = await store.get_selection(db)
    profiles = await store.list_profiles(db)
    routing = await get_admin_routing_settings(db)
    local_ids = LOCAL_ENGINE_CHANNEL_IDS
    cloud_channels = [{"id": ch.id, "name": ch.name, "base_url": ch.base_url, "has_api_key": ch.has_api_key,
                       "enabled": ch.enabled, "protocol": ch.protocol, "model_count": len(ch.models)}
                      for ch in routing.system_channels if ch.id not in local_ids]
    names = {model.id: model.name or model.id for model in routing.logical_models}
    cloud_models = {cap: [{"id": mid, "name": names[mid]} for mid in cloud_model_ids(routing, cap)] for cap in ("video", "image")}

    client = controller()
    controller_info: dict[str, Any] = {"configured": client is not None, "has_token": bool(client and client.has_token),
                                       "endpoint": client.base_url if client else "", "reachable": None}
    if client is not None:
        try:
            health = await client.health()
            controller_info.update(reachable=True, gpu=health.get("gpu"), configured_engines=health.get("configured_engines"),
                                   supports_management=bool(health.get("management")))
            try:
                controller_info["status"] = await client.status()
                controller_info["authorized"] = True
            except ControllerError as exc:
                controller_info.update(authorized=False, error=str(exc))
        except ControllerError as exc:
            controller_info.update(reachable=False, error=str(exc))
    gpu_snapshot = get_gpu_lease_manager().snapshot()
    return {
        "manifests": [{**m.public_dict(), "key": m.key, "engine_slot": engine_slot_for(m),
                       "compatibility": registry.compatibility(m)} for m in registry.manifests()],
        "manifest_issues": [issue.model_dump() for issue in registry.issues()],
        "adapters": [{"adapter_id": a.adapter_id, "label": a.label, "capability": a.capability,
                      "runtime_kinds": list(a.runtime_kinds), "api_protocols": list(a.api_protocols)} for a in registry.adapters()],
        "runtimes": [{"kind": r.kind, "label": r.label, "implemented": True, "provider_protocol": r.provider_protocol} for r in registry.runtimes()]
        + [{"kind": k, "label": v, "implemented": False, "provider_protocol": ""} for k, v in KNOWN_UNIMPLEMENTED_RUNTIMES.items()],
        "profiles": [_profile_summary(p, selection) for p in profiles],
        "selection": selection,
        "default_models": routing.default_models.model_dump(),
        "cloud": {"channels": cloud_channels, "models": cloud_models},
        "controller": controller_info,
        "engine_hooks": engine_hooks_status(),
        "gpu_lease": {"active": gpu_snapshot.get("active_leases"), "residency": gpu_snapshot.get("residency")},
    }


async def validate(db: AsyncSession, profile_id: str, *, check_files: bool = True) -> dict[str, Any]:
    profile = await _profile_or_404(db, profile_id)
    ctx = _context(profile)
    report = await get_engine_registry().adapter_for(ctx.manifest).validate_configuration(ctx, check_files=check_files)
    return report.to_dict()


async def health(db: AsyncSession, profile_id: str) -> dict[str, Any]:
    profile = await _profile_or_404(db, profile_id)
    ctx = _context(profile)
    adapter = get_engine_registry().adapter_for(ctx.manifest)
    report = await adapter.health_check(ctx)
    data = report.to_dict()
    data["capabilities"] = adapter.get_capabilities(ctx)
    return data


async def _require_applied(db: AsyncSession, profile: EngineProfile, ctx) -> None:
    """載入前確認 Controller 上的啟動規格就是此 Profile（否則先套用）。"""
    from .service import apply_profile

    client = ctx.controller
    if client is None:
        raise EngineServiceError("CONTROLLER_NOT_CONFIGURED", "未設定 FILMPRINT_ENGINE_HOOK_URL")
    try:
        engines = (await client.engines()).get("engines") or {}
    except ControllerError as exc:
        raise EngineServiceError(exc.code, str(exc)) from None
    expected = ctx.runtime.build_launch_spec(ctx.manifest, profile)["command"]
    if (engines.get(ctx.engine_slot) or {}).get("command") != expected:
        await apply_profile(db, profile.id)
        await db.commit()


async def load(db: AsyncSession, profile_id: str) -> dict[str, Any]:
    profile = await _profile_or_404(db, profile_id)
    ctx = _context(profile)
    await _require_applied(db, profile, ctx)
    report = await get_engine_registry().adapter_for(ctx.manifest).load_model(ctx)
    return report.to_dict()


async def unload(db: AsyncSession, profile_id: str) -> dict[str, Any]:
    profile = await _profile_or_404(db, profile_id)
    ctx = _context(profile)
    report: EngineReport = await get_engine_registry().adapter_for(ctx.manifest).release_resources(ctx)
    return report.to_dict()


async def browse(path: str, extensions: list[str] | None) -> dict[str, Any]:
    client = controller()
    if client is None:
        raise EngineServiceError("CONTROLLER_NOT_CONFIGURED", "未設定 FILMPRINT_ENGINE_HOOK_URL，無法瀏覽本機檔案")
    try:
        return await client.fs_list(path, extensions)
    except ControllerError as exc:
        raise EngineServiceError(exc.code, str(exc), status_code=403 if exc.http_status == 403 else 400) from None


async def start_test_inference(db: AsyncSession, profile_id: str, user, *, prompt: str = "", duration: int = 2, expected_pack_id: str = "") -> dict[str, Any]:
    """建立一個真實的 Studio TaskRun，經既有路由 → GPU Lease → Controller → Runtime 執行。"""
    from app.services.studio_generation import enqueue_generation

    profile = await _profile_or_404(db, profile_id)
    ctx = _context(profile)
    if ctx.manifest.capability not in {"video", "image"}:
        raise EngineServiceError("TEST_NOT_SUPPORTED", "僅支援圖片與影片")
    await _require_applied(db, profile, ctx)
    model_id = local_logical_model_id(ctx.engine_slot, ctx.runtime.served_model_id(ctx.manifest))
    params = {"model_id": model_id, "duration": str(max(2, min(int(duration), 5))), "resolution": "480p", "ratio": "16:9",
              "video_mode": "text_to_video", "references": [], "generate_audio": False}
    try:
        tool = "t2v"
        if ctx.manifest.capability == "image":
            from app.services.auto_image import choose
            tool = "t2i"
            params = {"resolution": "2K", "ratio": "1:1", "pack": "1"}
            choice = await choose(db, tool, params, 0)
            if choice["model_id"] != model_id:
                raise ValueError("自動選模與載入設定檔不符")
            if expected_pack_id:
                from app.config import get_settings
                from app.services.auto_image import fingerprint
                if not any(b.get("pack_id") == expected_pack_id and fingerprint(b) == choice["binding"]
                           for b in get_settings().auto_image_bindings):
                    raise ValueError("自動選模綁定與驗收模型包不符")
            params.update(model_id=model_id, auto_binding=choice["binding"], workflow_id=choice["workflow_id"])
        result = await enqueue_generation(db, user, tool_id=tool, prompt=(prompt or TEST_PROMPT)[:500], params=params, files=[])
    except ValueError as exc:
        raise EngineServiceError("TEST_ENQUEUE_FAILED", f"無法建立測試任務：{exc}") from None
    await db.commit()
    return {"task_id": result["platform_task_id"], "model_id": model_id, "status": result["status"]}


async def test_task_status(db: AsyncSession, task_id: int) -> dict[str, Any]:
    from app.models_tasks import TaskRun

    task = await db.get(TaskRun, task_id)
    if task is None or task.domain != "studio" or task.task_type not in {"tool_video", "tool_image"}:
        raise EngineServiceError("TASK_NOT_FOUND", "找不到此測試任務", status_code=404)
    result = task.result_payload or {}
    return {"task_id": task.id, "status": task.status, "provider_status": task.provider_status,
            "provider_task_id": task.provider_task_id, "error_code": task.error_code, "error": (task.error_message or "")[:400],
            "progress_percent": task.progress_percent,
            "started_at": task.started_at.isoformat() if task.started_at else None,
            "finished_at": task.finished_at.isoformat() if task.finished_at else None,
            "urls": result.get("urls") or [], "model_id": (task.payload or {}).get("model_id")}
