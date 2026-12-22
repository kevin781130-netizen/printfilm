"""FP180-A12｜角色定稿包契約＋重生影響範圍＋H3 ref 槽位分配（純 stdlib 薄模組）。

沿用既有，不重造：
- K03 槽位（character_slot_model.SLOT_SPECS）：front/side/back 必填、face_closeup
  可選（role=identity）；本契約的「特寫可選槽語意」與其一致。
- 三視圖 spec/lock（character_turnaround_service.TurnaroundSpec/LockRecord）：
  views、costume_version、approved_images＋sha、compute_lock_hash。
- reference_bundle（compute_asset_set_digest）的 canonical digest 慣例。
- H3 上限（adapters.py 9 圖/3 音/3 視頻/混合 12）與槽位算式
  （FP180_A9_VACE_DESIGN_v3.md §6.2）：每人 front 1 張預設、升級 +2/人；
  1 人 3+tail+drive=5、3 人 9+tail+drive=11；加參考視頻即觸頂。
- A3 契約缺口對應：④（resolve 單圖→本契約以 K03 槽位表達完整視圖集）、
  ③（refs→dispatch 槽位分配契約）、②（relay 設定驗證模型，僅驗證不改 API）。

fail-closed：缺件（列角色名＋缺項）、重複版本引用、NaN/inf/bool/字串數字、
零寬/控制字元、超長字串、數量上限，一律 CharacterContractError。
"""
from __future__ import annotations

import math
import re
from typing import Any, Iterable

REQUIRED_VIEWS = ("front", "side", "back")
OPTIONAL_CLOSEUP = "face_closeup"
MAX_CHARACTERS = 64
MAX_PROPS_PER_CHARACTER = 32
MAX_STRING_LEN = 200
MAX_REF_VIDEOS = 3
H3_MAX_IMAGES = 9
H3_MAX_TOTAL_MEDIA = 12
H3_MAX_REFERENCE_AUDIOS = 3
H3_MAX_REFERENCE_VIDEOS = 3

_ZERO_WIDTH_RE = re.compile(
    r"[\u00ad\u200b-\u200f\u2028\u2029\u202a-\u202e\u2060-\u206f\ufeff\ufff9-\ufffb]")
_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,63}$")


class CharacterContractError(ValueError):
    """FP180-A12 fail-closed 違規；``code`` 穩定拒絕碼，``details`` 帶角色名／缺項。"""

    def __init__(self, code: str, message: str, *, details: Any = None) -> None:
        self.code = code
        self.details = details
        super().__init__(f"{code}: {message}")


def _clean_text(value: Any, name: str, *, allow_empty: bool = False) -> str:
    if value is None and allow_empty:
        return ""
    if isinstance(value, bool) or not isinstance(value, str):
        raise CharacterContractError("INVALID_FIELD", f"{name} 必為字串",
                                     details={"field": name})
    if _ZERO_WIDTH_RE.search(value) or any(0x7f <= ord(ch) <= 0x9f for ch in value):
        raise CharacterContractError("INVALID_FIELD", f"{name} 含零寬／控制字元",
                                     details={"field": name})
    stripped = value.strip()
    if not stripped and not allow_empty:
        raise CharacterContractError("INVALID_FIELD", f"{name} 不可為空白",
                                     details={"field": name})
    if len(stripped) > MAX_STRING_LEN:
        raise CharacterContractError("LIMIT_EXCEEDED", f"{name} 長度超過 {MAX_STRING_LEN}",
                                     details={"field": name, "len": len(stripped)})
    return stripped


def _version_value(value: Any, name: str) -> str:
    text = _clean_text(value, name)
    if not _VERSION_RE.fullmatch(text):
        raise CharacterContractError("INVALID_FIELD", f"{name} 非法版本標識：{text!r}",
                                     details={"field": name})
    return text


def _field(shot: Any, key: str) -> Any:
    """相容既有真實物件（TurnaroundSpec 等屬性物件）與 dict。"""
    if isinstance(shot, dict):
        return shot.get(key)
    return getattr(shot, key, None)


def build_character_finalization_package(character: Any) -> dict[str, Any]:
    """角色定稿包：正/側/背三視圖（必填）＋特寫（可選槽）＋聲線＋服裝＋道具版本。

    缺件 → CHARACTER_INCOMPLETE，details 逐項列角色名＋缺項；face_closeup 缺時
    不拒（K03 可選槽），以 face_closeup_available=False 誠實標記。
    """
    name = _clean_text(_field(character, "name"), "character.name")
    character_id = _clean_text(_field(character, "character_id"), "character.character_id")
    slots_raw = _field(character, "slots")
    if not isinstance(slots_raw, dict):
        raise CharacterContractError("CHARACTER_INCOMPLETE", f"{name}：slots 必為 dict",
                                     details={"character": name, "missing": ["slots"]})
    missing: list[str] = []
    slots: dict[str, Any] = {}
    for view in REQUIRED_VIEWS:
        entry = _field(slots_raw, view)
        version = _field(entry, "version") if isinstance(entry, dict) else entry
        try:
            version_text = _version_value(version, f"slots.{view}.version")
        except CharacterContractError:
            missing.append(f"slots.{view}（三視圖必填）")
            continue
        asset_id = _field(entry, "asset_id") if isinstance(entry, dict) else None
        asset_text = _clean_text(asset_id, f"slots.{view}.asset_id", allow_empty=True) or ""
        slots[view] = {"version": version_text, "asset_id": asset_text or None}
    closeup_entry = _field(slots_raw, OPTIONAL_CLOSEUP)
    closeup_version = _field(closeup_entry, "version") if isinstance(closeup_entry, dict) else closeup_entry
    closeup_available = False
    if closeup_version not in (None, ""):
        closeup_asset = _field(closeup_entry, "asset_id") if isinstance(closeup_entry, dict) else None
        slots[OPTIONAL_CLOSEUP] = {
            "version": _version_value(closeup_version, f"slots.{OPTIONAL_CLOSEUP}.version"),
            "asset_id": _clean_text(closeup_asset, f"slots.{OPTIONAL_CLOSEUP}.asset_id", allow_empty=True) or None,
        }
        closeup_available = True
    else:
        slots[OPTIONAL_CLOSEUP] = None  # 可選槽語意：缺＝明確標記，不視為錯誤

    props_raw = _field(character, "prop_versions") or []
    if not isinstance(props_raw, (list, tuple)):
        raise CharacterContractError("INVALID_FIELD", f"{name}：prop_versions 必為 list",
                                     details={"character": name})
    if len(props_raw) > MAX_PROPS_PER_CHARACTER:
        raise CharacterContractError("LIMIT_EXCEEDED",
                                     f"{name}：道具 {len(props_raw)} 超過上限 {MAX_PROPS_PER_CHARACTER}",
                                     details={"character": name})
    props: dict[str, str] = {}
    for prop in props_raw:
        prop_name = _clean_text(_field(prop, "name"), "prop.name")
        props[prop_name] = _version_value(_field(prop, "version"), f"prop[{prop_name}].version")

    # 聲線／服裝為必填定稿項：缺件一併列入 missing（角色名＋缺項），不提前拋型別錯
    for field_name in ("voice_version", "costume_version"):
        try:
            _version_value(_field(character, field_name), f"character.{field_name}")
        except CharacterContractError:
            missing.append(field_name)

    if missing:
        raise CharacterContractError("CHARACTER_INCOMPLETE",
                                     f"{name}：定稿包缺件（fail-closed）",
                                     details={"character": name, "missing": missing})
    return {
        "character_id": character_id,
        "name": name,
        "slots": slots,
        "face_closeup_available": closeup_available,
        "voice_version": _version_value(_field(character, "voice_version"), "voice_version"),
        "costume_version": _version_value(_field(character, "costume_version"), "costume_version"),
        "prop_versions": props,
    }


def build_finalization_packages(characters: Iterable[Any]) -> list[dict[str, Any]]:
    """多名角色定稿包；角色數上限與 id 重複拒絕。"""
    if not isinstance(characters, (list, tuple)):
        raise CharacterContractError("INVALID_FIELD", "characters 必為序列")
    if len(characters) > MAX_CHARACTERS:
        raise CharacterContractError("LIMIT_EXCEEDED",
                                     f"characters {len(characters)} 超過上限 {MAX_CHARACTERS}")
    packages = [build_character_finalization_package(ch) for ch in characters]
    ids = [p["character_id"] for p in packages]
    if len(ids) != len(set(ids)):
        raise CharacterContractError("DUPLICATE_CHARACTER", "character_id 重複",
                                     details={"duplicates": sorted({i for i in ids if ids.count(i) > 1})})
    return packages


def mark_regeneration_impact(package: dict[str, Any], *, character_id: str, view: str,
                             new_version: str, downstream_refs: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """核准／單項重生影響範圍：重生某視圖 → 引用舊版本的下游全部標 needs_recheck。

    ``downstream_refs``：既有下游引用清單（每項含 character_id/view/version 與
    ref_key，如鏡頭或 ref bundle digest key）。規則：
    - 引用 (character_id, view, 舊版本) → needs_recheck=True（舊版本不得被悄悄引用）；
    - 同一 ref_key 同時引用新舊版本 → AMBIGUOUS_VERSION 拒（fail-closed）；
    - 無下游引用 → affected=[]（誠實回空，不虛構影響）。
    """
    if package.get("character_id") != character_id:
        raise CharacterContractError("CHARACTER_MISMATCH",
                                     f"package.character_id {package.get('character_id')!r} ≠ {character_id!r}")
    new_text = _version_value(new_version, "new_version")
    if view not in REQUIRED_VIEWS and view != OPTIONAL_CLOSEUP:
        raise CharacterContractError("INVALID_FIELD", f"view {view!r} 非可重生視圖")
    current = package["slots"].get(view)
    old_version = current["version"] if isinstance(current, dict) else None
    if old_version is None:
        raise CharacterContractError("INVALID_FIELD", f"{character_id}.{view} 尚無版本可重生")
    if new_text == old_version:
        raise CharacterContractError("INVALID_FIELD", f"{character_id}.{view} 新版本不得與舊版本相同")
    affected: list[dict[str, Any]] = []
    seen_keys: dict[str, set[str]] = {}
    refs = list(downstream_refs or [])
    for ref in refs:
        ref_key = _clean_text(_field(ref, "ref_key"), "ref_key")
        ref_cid = _clean_text(_field(ref, "character_id"), "ref.character_id")
        ref_view = _clean_text(_field(ref, "view"), "ref.view")
        ref_version = _clean_text(_field(ref, "version"), "ref.version")
        if ref_cid != character_id or ref_view != view:
            continue
        seen_keys.setdefault(ref_key, set()).add(ref_version)
        if ref_version == old_version:
            affected.append({"ref_key": ref_key, "old_version": old_version,
                             "new_version": new_text, "needs_recheck": True})
    for ref_key, versions in seen_keys.items():
        if old_version in versions and new_text in versions:
            raise CharacterContractError("AMBIGUOUS_VERSION",
                                         f"{ref_key} 同時引用新舊版本（{old_version}/{new_text}），拒絕標記",
                                         details={"ref_key": ref_key})
    return {"character_id": character_id, "view": view, "old_version": old_version,
            "new_version": new_text, "affected": affected}


def allocate_h3_ref_slots(packages: list[dict[str, Any]], *, mode: str = "ref2va",
                          upgrade_characters: Iterable[str] = (),
                          tail_frame: bool = False, drive_audio: bool = False,
                          ref_videos: int = 0) -> dict[str, Any]:
    """角色參考 → H3 ref 槽位分配（v3 §6.2 算式；Ref2VA 語意，last_frame 不適用）。

    每人 front 1 張預設；upgrade_characters 內的角色 +2（需其 side/back 已在定稿包）；
    計入 tail_frame／drive_audio／ref_videos；總媒體 >12 或分項超限 →
    SLOT_BUDGET_EXCEEDED 列缺口。
    """
    if mode != "ref2va":
        raise CharacterContractError("INVALID_FIELD", f"mode {mode!r} 僅支援 ref2va（FL2VA 另行）")
    if not isinstance(packages, list) or not packages:
        raise CharacterContractError("INVALID_FIELD", "packages 必為非空 list")
    if len(packages) > 3:
        raise CharacterContractError("SLOT_BUDGET_EXCEEDED",
                                     f"H3 ref2va 最多 3 人（實得 {len(packages)}）",
                                     details={"over": len(packages) - 3})
    videos = ref_videos if isinstance(ref_videos, int) and not isinstance(ref_videos, bool) else -1
    if videos < 0 or videos > MAX_REF_VIDEOS:
        raise CharacterContractError("INVALID_FIELD", f"ref_videos 須為 0..{MAX_REF_VIDEOS} 整數")
    upgrades = set(upgrade_characters or ())
    per_character: list[dict[str, Any]] = []
    images = 0
    for package in packages:
        cid = package["character_id"]
        entry = {"character_id": cid, "slots": ["front"], "images": 1}
        if cid in upgrades:
            side = package["slots"].get("side")
            back = package["slots"].get("back")
            if not (isinstance(side, dict) and isinstance(back, dict)):
                raise CharacterContractError("CHARACTER_INCOMPLETE",
                                             f"{cid}：升級需 side/back 已在定稿包",
                                             details={"character": cid})
            entry["slots"] = ["front", "side", "back"]
            entry["images"] = 3
        images += entry["images"]
        per_character.append(entry)
    audios = 1 if drive_audio else 0
    total = images + audios + videos + (1 if tail_frame else 0)
    over: dict[str, Any] = {}
    if images > H3_MAX_IMAGES:
        over["images"] = {"used": images, "cap": H3_MAX_IMAGES}
    if audios > H3_MAX_REFERENCE_AUDIOS:
        over["reference_audios"] = {"used": audios, "cap": H3_MAX_REFERENCE_AUDIOS}
    if videos > H3_MAX_REFERENCE_VIDEOS:
        over["reference_videos"] = {"used": videos, "cap": H3_MAX_REFERENCE_VIDEOS}
    if total > H3_MAX_TOTAL_MEDIA:
        over["total"] = {"used": total, "cap": H3_MAX_TOTAL_MEDIA,
                         "gap": total - H3_MAX_TOTAL_MEDIA}
    if over:
        raise CharacterContractError("SLOT_BUDGET_EXCEEDED", "H3 槽位預算超限（fail-closed）",
                                     details={"over": over})
    return {"mode": mode, "per_character": per_character, "images": images,
            "reference_audios": audios, "reference_videos": videos,
            "tail_frame": bool(tail_frame), "total_media": total,
            "caps": {"images": H3_MAX_IMAGES, "reference_audios": H3_MAX_REFERENCE_AUDIOS,
                     "reference_videos": H3_MAX_REFERENCE_VIDEOS, "total": H3_MAX_TOTAL_MEDIA}}


def validate_relay_settings(relay: Any) -> dict[str, Any]:
    """G4：dispatch 的 relay 設定驗證模型（只驗證；不改既有 API 成功路徑）。

    契約：{enabled:bool, segment_sec:4..15 有限數值, tail_first:bool}；
    對應前端 RelayControls（A3 報告缺口②）與 longstory_studio.DispatchIn 待擴欄位。
    """
    if not isinstance(relay, dict):
        raise CharacterContractError("INVALID_FIELD", "relay 必為 dict")
    enabled = relay.get("enabled")
    tail_first = relay.get("tail_first")
    segment = relay.get("segment_sec")
    if not isinstance(enabled, bool) or not isinstance(tail_first, bool):
        raise CharacterContractError("INVALID_FIELD", "relay.enabled／tail_first 必為 bool")
    number = segment
    if isinstance(number, bool) or not isinstance(number, (int, float)):
        raise CharacterContractError("INVALID_FIELD", "relay.segment_sec 必為數值（拒 bool／字串）")
    try:
        value = float(number)
    except (OverflowError, ValueError):
        raise CharacterContractError("INVALID_FIELD", "relay.segment_sec 非有限數值") from None
    if not math.isfinite(value) or not 4.0 <= value <= 15.0:
        raise CharacterContractError("INVALID_FIELD", "relay.segment_sec 須為 4..15 有限數值")
    return {"enabled": enabled, "segment_sec": value, "tail_first": tail_first}


__all__ = ["CharacterContractError", "REQUIRED_VIEWS", "OPTIONAL_CLOSEUP",
           "MAX_CHARACTERS", "MAX_PROPS_PER_CHARACTER", "H3_MAX_TOTAL_MEDIA",
           "build_character_finalization_package", "build_finalization_packages",
           "mark_regeneration_impact", "allocate_h3_ref_slots", "validate_relay_settings"]
