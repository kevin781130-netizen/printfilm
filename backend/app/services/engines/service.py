"""模型管理服務：Profile 管理、從 Controller 匯入、套用到 Controller／渠道／路由、運算來源切換。

套用（apply）是「模型路徑選擇真正連接後端 Runtime」的關鍵步驟：
1. 以 Runtime Driver 驗證 Profile 能組成啟動命令；
2. 送到 Engine Controller（由 Controller 在模型所在機器檢查允許目錄並更新啟動規格）；
3. 寫入既有的本機渠道（舊槽位沿用；ComfyUI 使用獨立 opt-in 槽位），共用同一 GPU Lease Manager；
4. 依運算來源設定預設模型，任務系統即會經既有路由呼叫本機引擎。
雲端 API 渠道（TokenFree 等）完全不被改動。
"""
from __future__ import annotations

import re
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.models_settings import SystemModelChannelRow
from app.services.engine_channels import (
    DEDICATED_COMFYUI_CHANNEL_IDS,
    LOCAL_ENGINE_CHANNEL_IDS,
    is_local_engine_model_id,
)

from . import store
from .controller_client import ControllerClient, ControllerError
from .manifest import EngineManifest
from .profile import ENGINE_SLOTS, EngineProfile, engine_slot_for
from .registry import EngineRegistryError, get_engine_registry
from .runtimes import RuntimeConfigError

LOCAL_CHANNEL_SORT = 90


class EngineServiceError(ValueError):
    """可直接回給管理端的錯誤（中文短句 + 代碼）。"""

    def __init__(self, code: str, message: str, *, status_code: int = 400):
        self.code = code
        self.status_code = status_code
        super().__init__(message)


def controller() -> ControllerClient | None:
    return ControllerClient.from_env()


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9_-]+", "-", value.casefold()).strip("-")[:60]
    return slug or "profile"


# ---------------------------------------------------------------- Profile CRUD

async def create_profile(db: AsyncSession, body: dict[str, Any], *, actor_id: int | None) -> EngineProfile:
    registry = get_engine_registry()
    try:
        manifest = registry.manifest(str(body.get("manifest_id") or ""), body.get("manifest_version") or None)
    except EngineRegistryError as exc:
        raise EngineServiceError(exc.code, str(exc)) from None
    profile_id = _slugify(str(body.get("id") or body.get("name") or manifest.model_id))
    base_id, n = profile_id, 2
    while await store.get_profile(db, profile_id) is not None:
        profile_id, n = f"{base_id[:56]}-{n}", n + 1
    data = {**body, "id": profile_id, "manifest_id": manifest.manifest_id, "manifest_version": manifest.manifest_version,
            "name": str(body.get("name") or manifest.model_name)}
    data.setdefault("runtime", {})
    if isinstance(data["runtime"], dict) and not data["runtime"].get("port"):
        data["runtime"]["port"] = manifest.runtime.default_port
    profile = _validate_profile(data)
    return await store.save_profile(db, profile, capability=manifest.capability, actor_id=actor_id, action="create")


def _validate_profile(data: dict[str, Any]) -> EngineProfile:
    try:
        return EngineProfile.model_validate(data)
    except ValueError as exc:
        errors = getattr(exc, "errors", lambda: [])()
        message = errors[0].get("msg") if errors else str(exc)
        raise EngineServiceError("PROFILE_INVALID", f"設定內容無效：{str(message).removeprefix('Value error, ')}") from None


async def update_profile(db: AsyncSession, profile_id: str, body: dict[str, Any], *, actor_id: int | None) -> EngineProfile:
    current = await store.get_profile(db, profile_id)
    if current is None:
        raise EngineServiceError("PROFILE_NOT_FOUND", "找不到此模型設定", status_code=404)
    expected = body.pop("expected_revision", None)
    for locked in ("id", "manifest_id", "revision"):
        body.pop(locked, None)
    merged = store.merge_profile_data(current.model_dump(mode="json"), body)
    profile = _validate_profile(merged)
    manifest = get_engine_registry().manifest(profile.manifest_id, profile.manifest_version)
    try:
        return await store.save_profile(db, profile, capability=manifest.capability, actor_id=actor_id, expected_revision=expected)
    except store.ProfileConflictError as exc:
        raise EngineServiceError(exc.code, str(exc), status_code=409) from None


async def delete_profile(db: AsyncSession, profile_id: str, *, actor_id: int | None) -> None:
    selection = await store.get_selection(db)
    if any(item["source"] == "local" and item["profile_id"] == profile_id for item in selection.values()):
        raise EngineServiceError("PROFILE_IN_USE", "此設定正被設為本機運算來源，請先切換來源再刪除", status_code=409)
    if not await store.delete_profile(db, profile_id, actor_id=actor_id):
        raise EngineServiceError("PROFILE_NOT_FOUND", "找不到此模型設定", status_code=404)


async def import_from_controller(db: AsyncSession, *, actor_id: int | None) -> list[EngineProfile]:
    """把 Controller 現有的啟動命令反向解析為 Profile（保留現有 H3 路徑，不覆蓋既有設定）。"""
    client = controller()
    if client is None:
        raise EngineServiceError("CONTROLLER_NOT_CONFIGURED", "未設定 FILMPRINT_ENGINE_HOOK_URL，無法匯入")
    try:
        engines = (await client.engines()).get("engines") or {}
    except ControllerError as exc:
        raise EngineServiceError(exc.code, str(exc)) from None
    registry = get_engine_registry()
    existing = await store.list_profiles(db)
    imported: list[EngineProfile] = []
    for slot, spec in engines.items():
        command = spec.get("command") or []
        manifest = _match_manifest(registry.manifests(), slot, command)
        if manifest is None or not command:
            continue
        profile_data = _profile_from_command(manifest, command, spec)
        if any(p.manifest_id == manifest.manifest_id and p.component_paths == profile_data["component_paths"] for p in existing):
            continue  # 已匯入過同一組路徑
        profile_data["name"] = f"{manifest.model_name}（自 Controller 匯入）"
        imported.append(await create_profile(db, profile_data, actor_id=actor_id))
    return imported


def _match_manifest(manifests: list[EngineManifest], slot: str, command: list[str]) -> EngineManifest | None:
    flags = {token for token in command if token.startswith("-")}
    best, best_score = None, 0
    for manifest in manifests:
        # Read old ComfyUI Controller entries from the legacy capability slot;
        # all newly applied ComfyUI Profiles use their dedicated slot.
        legacy_slot = ENGINE_SLOTS.get(manifest.capability)
        if slot != engine_slot_for(manifest) and slot != legacy_slot:
            continue
        bindings = {c.binding for c in manifest.components if c.binding}
        required = {c.binding for c in manifest.components if c.binding and c.required}
        if required and required <= flags and len(bindings & flags) > best_score:
            best, best_score = manifest, len(bindings & flags)
    return best


def _profile_from_command(manifest: EngineManifest, command: list[str], spec: dict[str, Any]) -> dict[str, Any]:
    by_flag = {c.binding: c.id for c in manifest.components if c.binding}
    option_flags = {o.binding: o for o in manifest.options if o.binding}
    paths: dict[str, str] = {}
    options: dict[str, Any] = {o.id: (False if o.type == "bool" else o.default) for o in manifest.options}
    runtime: dict[str, Any] = {"executable": command[0], "working_dir": spec.get("cwd") or "", "log_file": spec.get("log_file") or ""}
    extra: list[str] = []
    i = 1
    while i < len(command):
        token = command[i]
        nxt = command[i + 1] if i + 1 < len(command) else None
        if token in by_flag and nxt is not None:
            paths[by_flag[token]] = nxt
            i += 2
            continue
        if token in {"--listen-ip", "-l"} and nxt:
            runtime["host"] = nxt
            i += 2
            continue
        if token == "--listen-port" and nxt:
            runtime["port"] = int(nxt)
            i += 2
            continue
        if token == "--diffusion-fa" and "flash_attn" in options:
            options["flash_attn"] = "off,diffusion=on"  # 舊旗標的等價設定（見 sd-server --help）
            i += 1
            continue
        if token in option_flags:
            option = option_flags[token]
            if option.type == "bool":
                options[option.id] = True
                i += 1
            else:
                options[option.id] = nxt
                i += 2
            continue
        extra.append(token)
        i += 1
    if "flash_attn" in options and "--diffusion-fa" not in command and "--flash-attn" not in command:
        options["flash_attn"] = "auto"
    return {"manifest_id": manifest.manifest_id, "manifest_version": manifest.manifest_version,
            "component_paths": paths, "options": options, "runtime": {**runtime, "extra_args": extra}}


# ---------------------------------------------------------------- 套用與運算來源

async def apply_profile(db: AsyncSession, profile_id: str) -> dict[str, Any]:
    """把 Profile 送到 Controller 並寫入本機渠道；不改變預設模型（由運算來源決定）。"""
    profile = await store.get_profile(db, profile_id)
    if profile is None:
        raise EngineServiceError("PROFILE_NOT_FOUND", "找不到此模型設定", status_code=404)
    registry = get_engine_registry()
    try:
        ctx = registry.context(profile)
        spec = ctx.runtime.build_launch_spec(ctx.manifest, profile)
    except (EngineRegistryError, RuntimeConfigError, ValueError) as exc:
        raise EngineServiceError(getattr(exc, "code", "PROFILE_INVALID"), str(exc)) from None
    client = controller()
    if client is None:
        raise EngineServiceError("CONTROLLER_NOT_CONFIGURED", "未設定 FILMPRINT_ENGINE_HOOK_URL，無法套用到 Engine Controller")
    try:
        result = await client.put_engine(ctx.engine_slot, ctx.manifest.public_dict(), profile.model_dump(mode="json"))
    except ControllerError as exc:
        raise EngineServiceError(exc.code, str(exc), status_code=409 if exc.http_status == 409 else 400) from None
    await upsert_local_channel(db, ctx.engine_slot, ctx.manifest, profile, ctx.runtime.provider_base_url(ctx.manifest, profile),
                               ctx.runtime.provider_protocol, ctx.runtime.served_model_id(ctx.manifest))
    from .active import set_active_manifest
    set_active_manifest(ctx.engine_slot, ctx.manifest.manifest_id, ctx.manifest.manifest_version)
    return {"engine_slot": ctx.engine_slot, "controller": {k: result.get(k) for k in ("ok", "persisted", "changed")},
            "served_model_id": ctx.runtime.served_model_id(ctx.manifest), "argc": len(spec["command"])}


async def upsert_local_channel(db: AsyncSession, slot: str, manifest: EngineManifest, profile: EngineProfile,
                               base_url: str, protocol: str, served_model_id: str) -> None:
    """建立或更新本機渠道；新的 ComfyUI 槽位初始 OFF，既有手動開關狀態不被覆蓋。"""
    row = await db.get(SystemModelChannelRow, slot)
    created = row is None
    if created:
        row = SystemModelChannelRow(id=slot, sort_order=LOCAL_CHANNEL_SORT)
    row.name = f"本機{'影片' if manifest.capability == 'video' else '圖片'}：{profile.name}"[:128]
    row.base_url = base_url
    row.api_key_ciphertext = None
    row.protocol = protocol
    row.api_format = protocol
    row.models = [served_model_id]
    if slot in DEDICATED_COMFYUI_CHANNEL_IDS:
        if created:
            row.enabled = False
    else:
        row.enabled = True
    row.advanced_config = {"protocol": protocol if protocol in {"openai", "sdcpp", "comfyui"} else "auto",
                           "supported_capabilities": [manifest.capability],
                           "model_capabilities": {served_model_id: manifest.capability}}
    db.add(row)
    await db.flush()


def local_logical_model_id(slot: str, served_model_id: str) -> str:
    """與 model_routing_config.synchronize_logical_models_with_channels 的命名規則一致。"""
    return f"{slot}:{served_model_id}"


def cloud_model_ids(routing: Any, capability: str) -> list[str]:
    """可作為雲端預設的邏輯模型：已啟用、能力相符，且沒有綁定本機引擎渠道。"""
    return [model.id for model in routing.logical_models
            if model.capability == capability and model.enabled
            and model.bindings and not any(b.channel_id in LOCAL_ENGINE_CHANNEL_IDS for b in model.bindings)]


async def set_compute_source(db: AsyncSession, capability: str, *, source: str, profile_id: str | None = None,
                             cloud_model_id: str | None = None) -> dict[str, Any]:
    """切換影片或圖片的運算來源；本機需先套用一個相容 Profile，雲端則回到既有雲端模型。"""
    from app.schemas_routing import AdminRoutingSettingsPatch
    from app.services.model_settings import get_admin_routing_settings, patch_admin_routing_settings

    if capability not in store.CAPABILITIES:
        raise EngineServiceError("CAPABILITY_INVALID", "能力只能是 video 或 image")
    if source not in {"local", "cloud"}:
        raise EngineServiceError("SOURCE_INVALID", "運算來源只能是 local 或 cloud")
    routing = await get_admin_routing_settings(db)
    defaults = routing.default_models
    attr = "video_model" if capability == "video" else "image_model"
    current_default = getattr(defaults, attr) or ""
    selection = (await store.get_selection(db))[capability]
    remembered_cloud = selection["cloud_model_id"] or ""
    if is_local_engine_model_id(remembered_cloud):
        remembered_cloud = ""  # 任一本機槽位都不可被記成「雲端預設」
    if current_default and not is_local_engine_model_id(current_default):
        remembered_cloud = current_default  # 記住切到本機前的雲端預設，切回時還原

    if source == "local":
        profile = await store.get_profile(db, profile_id or "")
        if profile is None:
            raise EngineServiceError("PROFILE_NOT_FOUND", "請先選擇一個本機模型設定", status_code=404)
        manifest = get_engine_registry().manifest(profile.manifest_id, profile.manifest_version)
        if manifest.capability != capability:
            raise EngineServiceError("CAPABILITY_MISMATCH", "此設定的能力與所選類型不符")
        slot = engine_slot_for(manifest)
        if slot in DEDICATED_COMFYUI_CHANNEL_IDS:
            channel_row = await db.get(SystemModelChannelRow, slot)
            if channel_row is None or not bool(channel_row.enabled):
                raise EngineServiceError(
                    "COMFYUI_CHANNEL_DISABLED",
                    "ComfyUI 渠道預設關閉。請先套用設定檔建立渠道，再到「系統設定 → 模型渠道」手動啟用後重試。",
                    status_code=409,
                )
        applied = await apply_profile(db, profile.id)
        target = local_logical_model_id(slot, applied["served_model_id"])
        revision = profile.revision
    else:
        # 雲端必須解析到真正的雲端模型。預設模型留空時，既有路由規則會回退到第一個可用模型（可能是本機），
        # 所以不可用「清空預設」代表雲端；沒有雲端模型時直接拒絕，不做任何修改（路由儲存會自行 commit）。
        candidates = cloud_model_ids(routing, capability)
        explicit = (cloud_model_id or "").strip()
        if explicit and explicit not in candidates:
            raise EngineServiceError("CLOUD_MODEL_INVALID", f"{explicit} 不是可用的雲端模型")
        remembered = (remembered_cloud or "").strip()
        target = explicit or (remembered if remembered in candidates else "") or (candidates[0] if candidates else "")
        if not target:
            label = "影片" if capability == "video" else "圖片"
            raise EngineServiceError("NO_CLOUD_MODEL", f"沒有可用的雲端{label}模型，請先在「系統設定 → 模型」設定雲端 API Key 與模型；"
                                     "運算來源維持不變", status_code=409)
        profile, revision = None, None

    patch = AdminRoutingSettingsPatch(default_models=defaults.model_copy(update={attr: target}))
    try:
        saved, _ = await patch_admin_routing_settings(db, patch)
    except ValueError as exc:
        raise EngineServiceError("ROUTING_INVALID", f"路由設定失敗：{exc}") from None
    effective = getattr(saved.default_models, attr)
    if effective != target:
        where = "本機" if source == "local" else "雲端"
        raise EngineServiceError("ROUTING_NOT_APPLIED", f"預設模型未能切換到{where}（目前為 {effective or '無'}），請檢查渠道設定")
    if source == "local" and profile is not None:
        await _rename_local_logical_model(db, target, profile.name)
    await store.set_selection(db, capability, source=source, profile_id=profile.id if profile else None,
                              cloud_model_id=remembered_cloud if source == "local" else effective,
                              applied_profile_revision=revision)
    await db.commit()
    from app.services.model_settings import _routing_snapshot
    _routing_snapshot.compute_sources[capability] = source
    return {"capability": capability, "source": source, "default_model": effective,
            "profile_id": profile.id if profile else None, "cloud_model_id": remembered_cloud}


async def _rename_local_logical_model(db: AsyncSession, logical_id: str, name: str) -> None:
    from app.schemas_routing import AdminRoutingSettingsPatch
    from app.services.model_settings import get_admin_routing_settings, patch_admin_routing_settings

    routing = await get_admin_routing_settings(db)
    changed = False
    models = []
    for model in routing.logical_models:
        if model.id == logical_id and model.name != name:
            model = model.model_copy(update={"name": name})
            changed = True
        models.append(model)
    if changed:
        await patch_admin_routing_settings(db, AdminRoutingSettingsPatch(logical_models=models))
