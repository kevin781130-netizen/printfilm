"""Profile 與運算來源的資料庫存取（版本化、保留未知欄位、樂觀鎖）。"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models_engines import EngineComputeSelectionRow, EngineModelProfileHistoryRow, EngineModelProfileRow

from .profile import EngineProfile

CAPABILITIES = ("video", "image")


class ProfileConflictError(ValueError):
    code = "PROFILE_REVISION_CONFLICT"


def _row_to_profile(row: EngineModelProfileRow) -> EngineProfile:
    data = dict(row.data or {})
    data.update(id=row.id, revision=int(row.revision or 1), enabled=bool(row.enabled))
    return EngineProfile.model_validate(data)


async def list_profiles(db: AsyncSession) -> list[EngineProfile]:
    rows = (await db.execute(select(EngineModelProfileRow).order_by(EngineModelProfileRow.created_at, EngineModelProfileRow.id))).scalars().all()
    result = []
    for row in rows:
        try:
            result.append(_row_to_profile(row))
        except ValueError:
            continue  # 壞資料不影響其他 Profile；原始資料保留在表中
    return result


async def get_profile(db: AsyncSession, profile_id: str) -> EngineProfile | None:
    row = await db.get(EngineModelProfileRow, profile_id)
    return _row_to_profile(row) if row else None


def merge_profile_data(stored: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    """合併更新：只覆寫有提交的鍵；巢狀 runtime／component_paths／options 逐鍵合併，未知欄位保留。"""
    merged = dict(stored)
    for key, value in incoming.items():
        if key in {"runtime", "component_paths", "options"} and isinstance(value, dict) and isinstance(stored.get(key), dict):
            merged[key] = {**stored[key], **value}
        else:
            merged[key] = value
    return merged


async def save_profile(
    db: AsyncSession, profile: EngineProfile, *, capability: str, actor_id: int | None,
    expected_revision: int | None = None, action: str = "update",
) -> EngineProfile:
    """寫入 Profile（revision +1）並追加歷史快照；expected_revision 不符時拒絕覆蓋。"""
    row = await db.get(EngineModelProfileRow, profile.id, with_for_update=True)
    if row is None:
        revision = 1
        row = EngineModelProfileRow(id=profile.id)
    else:
        if expected_revision is not None and int(row.revision or 1) != int(expected_revision):
            raise ProfileConflictError("設定已被其他人修改，請重新載入後再儲存")
        revision = int(row.revision or 1) + 1
    data = profile.model_dump(mode="json")
    data["revision"] = revision
    row.name = profile.name
    row.manifest_id = profile.manifest_id
    row.manifest_version = profile.manifest_version
    row.capability = capability
    row.data = data
    row.revision = revision
    row.enabled = profile.enabled
    db.add(row)
    db.add(EngineModelProfileHistoryRow(profile_id=profile.id, revision=revision, action=action, data=data, actor_id=actor_id))
    await db.flush()
    return _row_to_profile(row)


async def delete_profile(db: AsyncSession, profile_id: str, *, actor_id: int | None) -> bool:
    row = await db.get(EngineModelProfileRow, profile_id)
    if row is None:
        return False
    db.add(EngineModelProfileHistoryRow(profile_id=profile_id, revision=int(row.revision or 1), action="delete",
                                        data=dict(row.data or {}), actor_id=actor_id))
    await db.delete(row)
    await db.flush()
    return True


async def profile_history(db: AsyncSession, profile_id: str, limit: int = 20) -> list[dict[str, Any]]:
    rows = (await db.execute(select(EngineModelProfileHistoryRow).where(EngineModelProfileHistoryRow.profile_id == profile_id)
                             .order_by(EngineModelProfileHistoryRow.id.desc()).limit(limit))).scalars().all()
    return [{"revision": r.revision, "action": r.action, "actor_id": r.actor_id,
             "created_at": r.created_at.isoformat() if r.created_at else None} for r in rows]


async def get_selection(db: AsyncSession) -> dict[str, dict[str, Any]]:
    rows = {row.capability: row for row in (await db.execute(select(EngineComputeSelectionRow))).scalars().all()}
    result: dict[str, dict[str, Any]] = {}
    for capability in CAPABILITIES:
        row = rows.get(capability)
        result[capability] = {
            "capability": capability,
            "source": row.source if row else "cloud",
            "profile_id": row.profile_id if row else None,
            "cloud_model_id": row.cloud_model_id if row else "",
            "applied_profile_revision": row.applied_profile_revision if row else None,
            "updated_at": row.updated_at.isoformat() if row and row.updated_at else None,
        }
    return result


async def set_selection(db: AsyncSession, capability: str, *, source: str, profile_id: str | None,
                        cloud_model_id: str, applied_profile_revision: int | None) -> None:
    row = await db.get(EngineComputeSelectionRow, capability, with_for_update=True)
    if row is None:
        row = EngineComputeSelectionRow(capability=capability)
    row.source = source
    row.profile_id = profile_id
    row.cloud_model_id = cloud_model_id
    row.applied_profile_revision = applied_profile_revision
    db.add(row)
    await db.flush()
