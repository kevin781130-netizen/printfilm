"""FP180-S4 角色定稿／重生影響／F7 slot→path 解析。

沿用既有，不重造：
- A12 ``character_contract`` 定稿包（slots[view] = {version, asset_id}，asset_id 為 sha256）
  與 ``mark_regeneration_impact`` 的影響語意（引用舊版本的下游標 needs_recheck）。
- A8/A10 safe path：``scene3d_exchange._validate_safe_path``（根檢查第一、拒 traversal/
  symlink、相對路徑以 allowed_root 解析）。

本切片不依賴 S1 程式碼；重核准語意以 service 介面表達（approve/reapprove_shot、
is_shot_dispatchable），與 S1 的「舊版核准不可續跑」一致。

fail-closed：串位（asset 屬於別的角色）、版本相同、sha 不符、根外路徑、缺檔一律拒。
"""

from __future__ import annotations

import hashlib
import re
from copy import deepcopy
from pathlib import Path
from typing import Any, Iterable, Mapping

from app.services.character_contract import OPTIONAL_CLOSEUP, REQUIRED_VIEWS
from app.services.scene3d_exchange import _validate_safe_path

_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,63}$")


class CharacterFinalizationError(ValueError):
    """FP180-S4 fail-closed 違規；``code`` 穩定拒絕碼。"""

    def __init__(self, code: str, message: str, *, details: Any = None) -> None:
        self.code = code
        self.details = details
        super().__init__(f"{code}: {message}")


def _require_version(value: Any, name: str) -> str:
    if not isinstance(value, str) or not _VERSION_RE.fullmatch(value.strip()):
        raise CharacterFinalizationError("INVALID_FIELD", f"{name} 非法版本標識：{value!r}")
    return value.strip()


def _shot_refs(shot: Mapping[str, Any]) -> list[dict[str, Any]]:
    refs = shot.get("character_refs")
    if not isinstance(refs, list):
        raise CharacterFinalizationError("INVALID_FIELD", f"shot {shot.get('shot_id')!r} 缺 character_refs list")
    return refs


def _check_no_misassignment(refs: Iterable[dict[str, Any]], asset_registry: Mapping[str, str] | None) -> None:
    """不可串位：ref.asset_id 若在登記表內，登記的角色必須與 ref.character_id 一致。"""
    if not asset_registry:
        return
    for ref in refs:
        asset_id = ref.get("asset_id")
        if not isinstance(asset_id, str) or not asset_id:
            continue
        owner = asset_registry.get(asset_id)
        if owner is not None and owner != ref.get("character_id"):
            raise CharacterFinalizationError(
                "CHARACTER_MISMATCH",
                f"asset {asset_id} 登記屬於 {owner}，不得被 {ref.get('character_id')} 引用（串位）",
                details={"asset_id": asset_id, "registered_owner": owner, "ref_owner": ref.get("character_id")},
            )


def apply_regeneration(
    shots: Iterable[Mapping[str, Any]],
    *,
    character_id: str,
    view: str,
    old_version: str,
    new_version: str,
    asset_registry: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """單項重生：引用 (character_id, view, old_version) 的鏡頭標 needs_recheck 並要求重核准。

    回傳新 shots 副本清單（不原地修改輸入）與受影響 shot_id；無引用回誠實空清單。
    """
    if view not in REQUIRED_VIEWS and view != OPTIONAL_CLOSEUP:
        raise CharacterFinalizationError("INVALID_FIELD", f"view {view!r} 非可重生視圖")
    old_v = _require_version(old_version, "old_version")
    new_v = _require_version(new_version, "new_version")
    if old_v == new_v:
        raise CharacterFinalizationError("INVALID_FIELD", "新版本不得與舊版本相同")
    updated: list[dict[str, Any]] = []
    affected: list[str] = []
    for shot in shots:
        refs = _shot_refs(shot)
        _check_no_misassignment(refs, asset_registry)
        new_shot = deepcopy(dict(shot))
        hit = any(
            ref.get("character_id") == character_id and ref.get("view") == view and ref.get("version") == old_v
            for ref in refs
        )
        if hit:
            new_shot["needs_recheck"] = True
            new_shot["reapproval_required"] = True
            affected.append(new_shot["shot_id"])
        updated.append(new_shot)
    return {"shots": updated, "affected_shot_ids": affected,
            "requires_reapproval": bool(affected)}


def _set_approved(shot: Mapping[str, Any], *, version: int) -> dict[str, Any]:
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise CharacterFinalizationError("INVALID_FIELD", f"version 須為 ≥1 整數：{version!r}")
    approval = shot.get("approval") if isinstance(shot.get("approval"), dict) else {}
    if approval.get("status") == "approved" and isinstance(approval.get("version"), int) \
            and version <= approval["version"]:
        raise CharacterFinalizationError(
            "STALE_VERSION", f"核准版本 {version} 不得低於或等於已核准版本 {approval['version']}")
    new_shot = deepcopy(dict(shot))
    new_shot["approval"] = {"status": "approved", "version": version}
    new_shot["needs_recheck"] = False
    new_shot["reapproval_required"] = False
    return new_shot


def approve_shot(shot: Mapping[str, Any], *, version: int) -> dict[str, Any]:
    """核准鏡頭（初始核准）；清 needs_recheck／reapproval_required。"""
    return _set_approved(shot, version=version)


def reapprove_shot(shot: Mapping[str, Any], *, version: int) -> dict[str, Any]:
    """重生後重核准：版本必須嚴格大於前次核准版本，否則 STALE_VERSION。"""
    return _set_approved(shot, version=version)


def is_shot_dispatchable(shot: Mapping[str, Any]) -> bool:
    """派單守衛：已核准且無 needs_recheck／待重核准才可派單。"""
    approval = shot.get("approval") if isinstance(shot.get("approval"), dict) else {}
    return (approval.get("status") == "approved"
            and not shot.get("needs_recheck")
            and not shot.get("reapproval_required"))


def resolve_character_slot(
    package: Mapping[str, Any],
    *,
    view: str,
    allowed_root: str | Path,
    manifest: Mapping[tuple[str, str, str], Mapping[str, Any]],
) -> str:
    """F7 slot→path 解析：定稿包 slot → manifest 路徑 → safe path → 實體檔 sha256 驗證。

    manifest 鍵為 (character_id, view, version)，值含 path（相對 allowed_root 或絕對）
    與可選 expected_sha256。asset_id 須與實體檔 sha256 一致，否則 F7_SHA_MISMATCH。
    """
    if view not in REQUIRED_VIEWS and view != OPTIONAL_CLOSEUP:
        raise CharacterFinalizationError("INVALID_FIELD", f"view {view!r} 非定稿視圖")
    slots = package.get("slots")
    slot = slots.get(view) if isinstance(slots, dict) else None
    if not isinstance(slot, dict) or not slot.get("version"):
        raise CharacterFinalizationError("F7_SLOT_NOT_FOUND", f"{package.get('character_id')}.{view} 無定稿 slot")
    character_id = package.get("character_id")
    entry = manifest.get((character_id, view, slot["version"]))
    if entry is None:
        raise CharacterFinalizationError(
            "F7_SLOT_NOT_FOUND", f"manifest 缺 ({character_id}, {view}, {slot['version']})")
    if entry.get("character_id") not in (None, character_id):
        raise CharacterFinalizationError(
            "CHARACTER_MISMATCH", f"manifest 條目屬於 {entry.get('character_id')}，不得解析為 {character_id}")
    raw_path = entry.get("path")
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise CharacterFinalizationError("F7_SLOT_NOT_FOUND", "manifest 條目缺 path")
    resolved = _validate_safe_path(raw_path, allowed_root)  # 根檢查第一，根外即拒
    if not resolved.is_file():
        raise CharacterFinalizationError("F7_FILE_NOT_FOUND", f"實體檔不存在：{resolved.name}")
    digest = hashlib.sha256(resolved.read_bytes()).hexdigest()
    expected = entry.get("expected_sha256") or slot.get("asset_id")
    if expected is not None and (not _HEX64_RE.match(str(expected)) or digest != str(expected).lower()):
        raise CharacterFinalizationError(
            "F7_SHA_MISMATCH", f"{resolved.name} sha256 不符（預期 {expected}，實得 {digest}）")
    return str(resolved)
