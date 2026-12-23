"""FP180-S4 角色定稿／重生影響／F7 slot→path 解析。

沿用既有，不重造：
- A12 ``character_contract``：定稿包（slots[view] = {version, asset_id}，asset_id
  為 sha256）與 ``mark_regeneration_impact`` 的影響語意——本模組直接呼叫它
  （old_version 由包推得、package.character_id 校驗、AMBIGUOUS_VERSION），
  不重寫影響判定。
- A8/A10 safe path：``scene3d_exchange._validate_safe_path``（根檢查第一、拒
  traversal／symlink、相對路徑以 allowed_root 解析）。其例外在此統一轉成本模組
  ``CharacterFinalizationError``。

與 S1 的銜接契約（本切片仍不接線，接線另案）：
- S1 的 ``ApprovalRecord.version`` 是「核准申請的整數版本」，以
  (project_id, artifact_id, version) 為唯一鍵，狀態 pending/approved/
  rejected/withdrawn；它核准的是 artifact 內容快照。
- S4 的 shot 內 ``approval.version`` 是鏡頭層整數版本；角色版本
  （character_refs[].version，字串如 ``v1``）是 A12 定稿包 slot 的版本。
  兩者不是同一種版本：S1 的版本不遞增就不會讓角色重生失效（S1 以 shot
  版本判定），S4 的 needs_recheck／reapproval_required 是角色版本變動的
  派單守衛。接線時重生應先讓 S1 舊紀錄失效（撤回）再對新 refs 開新版本
  申請，本切片只在 service 介面表達語意，不呼叫 S1 程式碼。
- 呼叫順序：A12 ``allocate_h3_ref_slots``（槽位分配）→ S4
  ``resolve_character_slot``（slot→實體檔 sha 驗證）→ A10 FL2VA/ref2va
  送件。allowed_root 由伺服器固定，不接受呼叫端任意指定。

fail-closed：串位（asset 屬於別的角色）、版本相同／不前進、sha 缺失或不符、
空檔／超大檔、根外路徑、缺檔、refs 未更新到新角色版本一律拒。
sha 預期值一律要求小寫 64 hex（大寫即拒，嚴格政策）。
"""

from __future__ import annotations

import hashlib
import re
from copy import deepcopy
from pathlib import Path
from typing import Any, Iterable, Mapping

from app.services.character_contract import (
    OPTIONAL_CLOSEUP,
    REQUIRED_VIEWS,
    CharacterContractError,
    mark_regeneration_impact,
)
from app.services.scene3d_exchange import _validate_safe_path, Scene3DExchangeError

_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
MAX_ASSET_BYTES = 64 * 1024 * 1024  # 角色參考圖大小上限（讀取前先 stat）
_HASH_CHUNK_BYTES = 1024 * 1024


class CharacterFinalizationError(ValueError):
    """FP180-S4 fail-closed 違規；``code`` 穩定拒絕碼。"""

    def __init__(self, code: str, message: str, *, details: Any = None) -> None:
        self.code = code
        self.details = details
        super().__init__(f"{code}: {message}")


def _require_view(view: Any) -> str:
    if not isinstance(view, str) or (view not in REQUIRED_VIEWS and view != OPTIONAL_CLOSEUP):
        raise CharacterFinalizationError("INVALID_FIELD", f"view {view!r} 非可重生視圖")
    return view


def _shot_id(shot: Mapping[str, Any]) -> str:
    shot_id = shot.get("shot_id")
    if not isinstance(shot_id, str) or not shot_id.strip():
        raise CharacterFinalizationError("INVALID_FIELD", f"shot 缺 shot_id：{shot_id!r}")
    return shot_id.strip()


def _shot_refs(shot: Mapping[str, Any]) -> list[dict[str, Any]]:
    refs = shot.get("character_refs")
    if not isinstance(refs, list):
        raise CharacterFinalizationError(
            "INVALID_FIELD", f"shot {_shot_id(shot)!r} 缺 character_refs list")
    return refs


def _check_no_misassignment(refs: Iterable[dict[str, Any]], asset_registry: Mapping[str, Any] | None) -> None:
    """不可串位：ref.asset_id 若在登記表內，登記的角色必須與 ref.character_id 一致。

    登記值非字串（例如 list 型 owner）一律 fail-closed 拒絕。
    """
    if not asset_registry:
        return
    for ref in refs:
        asset_id = ref.get("asset_id")
        if not isinstance(asset_id, str) or not asset_id:
            continue
        owner = asset_registry.get(asset_id)
        if owner is None:
            continue
        if not isinstance(owner, str) or owner != ref.get("character_id"):
            raise CharacterFinalizationError(
                "CHARACTER_MISMATCH",
                f"asset {asset_id} 登記屬於 {owner!r}，不得被 {ref.get('character_id')!r} 引用（串位）",
                details={"asset_id": asset_id, "registered_owner": owner,
                         "ref_owner": ref.get("character_id")},
            )


def apply_regeneration(
    package: Mapping[str, Any],
    shots: Iterable[Mapping[str, Any]],
    *,
    character_id: str,
    view: str,
    new_version: str,
    asset_registry: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """單項重生：引用舊版本的鏡頭標 needs_recheck 並要求重核准。

    影響判定完全委託 A12 ``mark_regeneration_impact``：old_version 由定稿包
    ``package["slots"][view]["version"]`` 推得（呼叫者不得自報）、
    package.character_id 與 character_id 不符拒、同一 shot 同時引用新舊版本
    回 AMBIGUOUS_VERSION。A12 的 CharacterContractError 統一轉成本模組
    錯誤型別（保留 code／details）。

    回傳新 shots 副本清單（不原地修改輸入）與受影響 shot_id；無引用回
    誠實空清單。缺 shot_id 回 INVALID_FIELD（非裸 KeyError）。
    """
    view = _require_view(view)
    shot_list = list(shots)
    downstream: list[dict[str, Any]] = []
    for shot in shot_list:
        sid = _shot_id(shot)
        for ref in _shot_refs(shot):
            downstream.append({"ref_key": sid, "character_id": ref.get("character_id"),
                               "view": ref.get("view"), "version": ref.get("version")})
    try:
        impact = mark_regeneration_impact(dict(package), character_id=character_id,
                                          view=view, new_version=new_version,
                                          downstream_refs=downstream)
    except CharacterContractError as exc:
        raise CharacterFinalizationError(exc.code, str(exc), details=exc.details) from exc
    affected_ids = {entry["ref_key"] for entry in impact["affected"]}
    updated: list[dict[str, Any]] = []
    for shot in shot_list:
        refs = _shot_refs(shot)
        _check_no_misassignment(refs, asset_registry)
        new_shot = deepcopy(dict(shot))
        if _shot_id(shot) in affected_ids:
            new_shot["needs_recheck"] = True
            new_shot["reapproval_required"] = True
        updated.append(new_shot)
    return {"shots": updated,
            "affected_shot_ids": [s["shot_id"] for s in updated if s["shot_id"] in affected_ids],
            "requires_reapproval": bool(affected_ids),
            "old_version": impact["old_version"],
            "new_version": impact["new_version"]}


def _require_int_version(version: Any) -> int:
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise CharacterFinalizationError("INVALID_FIELD", f"version 須為 ≥1 整數：{version!r}")
    return version


def _guard_not_stale(approval: Mapping[str, Any], version: int) -> None:
    """任何既有決策（approved／rejected／withdrawn）的版本皆須嚴格前進。"""
    prev = approval.get("version")
    if isinstance(prev, bool) or not isinstance(prev, int):
        return
    if version <= prev:
        raise CharacterFinalizationError(
            "STALE_VERSION",
            f"核准版本 {version} 不得低於或等於既有決策版本 {prev}（狀態 {approval.get('status')!r}）")


def _set_approved(shot: Mapping[str, Any], *, version: int) -> dict[str, Any]:
    version = _require_int_version(version)
    approval = shot.get("approval") if isinstance(shot.get("approval"), dict) else {}
    _guard_not_stale(approval, version)
    new_shot = deepcopy(dict(shot))
    new_shot["approval"] = {"status": "approved", "version": version}
    new_shot["needs_recheck"] = False
    new_shot["reapproval_required"] = False
    return new_shot


def approve_shot(shot: Mapping[str, Any], *, version: int) -> dict[str, Any]:
    """核准鏡頭（僅初始核准）。

    有重生旗標（``needs_recheck``／``reapproval_required`` 任一為真）時拒絕：
    初次核准路徑不驗證新版角色引用，清旗標會繞過重生綁定——此類鏡頭必須走
    ``reapprove_shot``（綁定新角色版本後才可清旗標）。
    """
    if shot.get("needs_recheck") or shot.get("reapproval_required"):
        raise CharacterFinalizationError(
            "REAPPROVAL_REQUIRED",
            f"shot {_shot_id(shot)!r} 有重生旗標，approve_shot 不得清旗標；"
            "須更新 character_refs 到新角色版本後走 reapprove_shot")
    return _set_approved(shot, version=version)


def reapprove_shot(shot: Mapping[str, Any], *, version: int,
                   expected_ref_versions: Mapping[tuple[str, str], str]) -> dict[str, Any]:
    """重生後重核准：綁定新角色版本才可清旗標。

    檢查（缺一不可）：
    1. ``expected_ref_versions`` 以 (character_id, view) 為鍵給出重生後應指向
       的新版本；shot 的每一個 character_ref 必須已更新到對應新版本——
       仍指向舊版本（或未列入預期）一律 REFS_NOT_UPDATED。
    2. 整數版本須嚴格大於任何既有決策版本（approved／rejected／withdrawn），
       否則 STALE_VERSION——任意較大整數無法繞過第 1 項。
    """
    version = _require_int_version(version)
    for ref in _shot_refs(shot):
        key = (ref.get("character_id"), ref.get("view"))
        expected = expected_ref_versions.get(key) if isinstance(expected_ref_versions, Mapping) else None
        if not isinstance(expected, str) or ref.get("version") != expected:
            raise CharacterFinalizationError(
                "REFS_NOT_UPDATED",
                f"shot {_shot_id(shot)!r} 的 ref {key} 仍為 {ref.get('version')!r}，"
                f"須先更新到新版本 {expected!r} 才能重核准",
                details={"ref_key": key, "current": ref.get("version"), "expected": expected})
    return _set_approved(shot, version=version)


def is_shot_dispatchable(shot: Mapping[str, Any]) -> bool:
    """派單守衛：已核准且無 needs_recheck／待重核准才可派單（任一旗標即擋）。"""
    approval = shot.get("approval") if isinstance(shot.get("approval"), dict) else {}
    return (approval.get("status") == "approved"
            and not shot.get("needs_recheck")
            and not shot.get("reapproval_required"))


def _require_hex64(value: Any, *, what: str) -> str:
    if not isinstance(value, str) or not _HEX64_RE.fullmatch(value):
        raise CharacterFinalizationError(
            "F7_SHA_MISMATCH", f"{what} 須為小寫 64 hex sha256：{value!r}")
    return value


def _sha256_streaming(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_HASH_CHUNK_BYTES):
            hasher.update(chunk)
    return hasher.hexdigest()


def resolve_character_slot(
    package: Mapping[str, Any],
    *,
    view: str,
    allowed_root: str | Path,
    manifest: Mapping[tuple[str, str, str], Mapping[str, Any]],
    asset_registry: Mapping[str, Any] | None = None,
) -> str:
    """F7 slot→path 解析：定稿包 slot → manifest 路徑 → safe path → 實體檔 sha256 驗證。

    manifest 鍵為 (character_id, view, version)，值含 path（相對 allowed_root
    或絕對）與可選 expected_sha256。驗證規則（fail-closed）：
    - slot.asset_id 必存在且為小寫 64 hex，且必須等於實算 sha；
      manifest 的 expected_sha256 只能附加驗證，不能取代 slot.asset_id；
    - 拒空檔與超過 MAX_ASSET_BYTES 的檔（讀取前先 stat，分塊計 sha）；
    - asset_registry 提供時，同 asset 掛不同角色一律拒（解析層檢查）；
    - safe path 例外統一轉本模組 CharacterFinalizationError（UNSAFE_ASSET_PATH）。
    """
    view = _require_view(view)
    slots = package.get("slots")
    slot = slots.get(view) if isinstance(slots, dict) else None
    if not isinstance(slot, dict) or not slot.get("version"):
        raise CharacterFinalizationError("F7_SLOT_NOT_FOUND", f"{package.get('character_id')}.{view} 無定稿 slot")
    character_id = package.get("character_id")
    if not isinstance(character_id, str) or not character_id:
        raise CharacterFinalizationError("INVALID_FIELD", "定稿包缺 character_id")
    slot_asset_id = _require_hex64(slot.get("asset_id"), what="slot.asset_id")
    entry = manifest.get((character_id, view, slot["version"]))
    if entry is None:
        raise CharacterFinalizationError(
            "F7_SLOT_NOT_FOUND", f"manifest 缺 ({character_id}, {view}, {slot['version']})")
    if entry.get("character_id") not in (None, character_id):
        raise CharacterFinalizationError(
            "CHARACTER_MISMATCH", f"manifest 條目屬於 {entry.get('character_id')}，不得解析為 {character_id}")
    if asset_registry:
        owner = asset_registry.get(slot_asset_id)
        if owner is not None and (not isinstance(owner, str) or owner != character_id):
            raise CharacterFinalizationError(
                "CHARACTER_MISMATCH",
                f"asset {slot_asset_id} 登記屬於 {owner!r}，不得解析為 {character_id}（同 asset 掛不同角色）",
                details={"asset_id": slot_asset_id, "registered_owner": owner})
    raw_path = entry.get("path")
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise CharacterFinalizationError("F7_SLOT_NOT_FOUND", "manifest 條目缺 path")
    try:
        resolved = _validate_safe_path(raw_path, allowed_root)  # 根檢查第一，根外即拒
    except Scene3DExchangeError as exc:
        raise CharacterFinalizationError("UNSAFE_ASSET_PATH", str(exc)) from exc
    if not resolved.is_file():
        raise CharacterFinalizationError("F7_FILE_NOT_FOUND", f"實體檔不存在：{resolved.name}")
    size = resolved.stat().st_size
    if size == 0:
        raise CharacterFinalizationError("F7_EMPTY_FILE", f"實體檔為空：{resolved.name}")
    if size > MAX_ASSET_BYTES:
        raise CharacterFinalizationError(
            "F7_FILE_TOO_LARGE", f"實體檔 {size} bytes 超過上限 {MAX_ASSET_BYTES}：{resolved.name}")
    digest = _sha256_streaming(resolved)
    if digest != slot_asset_id:
        raise CharacterFinalizationError(
            "F7_SHA_MISMATCH", f"{resolved.name} sha256 不符 slot.asset_id（實得 {digest}）")
    expected = entry.get("expected_sha256")
    if expected is not None:
        expected = _require_hex64(expected, what="manifest expected_sha256")
        if digest != expected:
            raise CharacterFinalizationError(
                "F7_SHA_MISMATCH", f"{resolved.name} sha256 不符 manifest expected_sha256（實得 {digest}）")
    return str(resolved)
