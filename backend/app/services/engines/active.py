"""每個引擎槽位目前套用的 Manifest（行程內快取），讓主流程經 Adapter 取得模型專屬參數。

主流程（ark._local_video_submit）只呼叫 `engine_generation_parameters(slot, params)`，
不需要知道 H3 的 fps 或其他模型專屬規則。快取在套用 Profile 時更新，啟動時由資料庫還原。
"""
from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger("app.services.engines")

_ACTIVE: dict[str, tuple[str, str]] = {}  # slot -> (manifest_id, manifest_version)


def set_active_manifest(slot: str, manifest_id: str, manifest_version: str) -> None:
    _ACTIVE[slot] = (manifest_id, manifest_version)


def active_manifest_key(slot: str) -> tuple[str, str] | None:
    return _ACTIVE.get(slot)


def engine_generation_parameters(slot: str, params: dict[str, Any]) -> dict[str, Any]:
    """讓目前套用的 Adapter 調整生成參數；沒有套用中的 Manifest 時原樣返回。"""
    key = _ACTIVE.get(slot)
    if key is None:
        return params
    try:
        from .registry import get_engine_registry

        registry = get_engine_registry()
        manifest = registry.manifest(*key)
        return registry.adapter_for(manifest).prepare_generation_parameters(manifest, dict(params))
    except Exception:  # noqa: BLE001 - 參數調整失敗不可阻斷既有流程
        logger.warning("engine parameter preparation skipped for slot=%s", slot, exc_info=True)
        return params


async def restore_active_manifests(db) -> None:
    """啟動時：依運算來源為 local 的 Profile 還原快取。"""
    from . import store
    from .profile import engine_slot_for
    from .registry import EngineRegistryError, get_engine_registry

    registry = get_engine_registry()
    selection = await store.get_selection(db)
    for _capability, item in selection.items():
        if item["source"] != "local" or not item["profile_id"]:
            continue
        profile = await store.get_profile(db, item["profile_id"])
        if profile is not None:
            try:
                manifest = registry.manifest(profile.manifest_id, profile.manifest_version)
            except EngineRegistryError:
                logger.warning("active engine manifest unavailable for profile=%s", profile.id)
                continue
            set_active_manifest(engine_slot_for(manifest), profile.manifest_id, profile.manifest_version)
