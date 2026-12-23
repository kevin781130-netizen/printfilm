"""FP180-A12｜角色定稿包契約＋重生影響範圍＋H3 ref 槽位分配（純 stdlib 薄模組）。

沿用既有，不重造：
- K03 槽位（character_slot_model.SLOT_SPECS）：front/side/back 必填、face_closeup
  可選（role=identity）；本契約的「特寫可選槽語意」與其一致。
- 三視圖 spec/lock（character_turnaround_service.TurnaroundSpec/LockRecord）：
  views、costume_version、approved_images＋sha、compute_lock_hash。
- reference_bundle（compute_asset_set_digest）的 canonical digest 慣例。
- H3 上限 9 圖/3 音/3 視頻/混合 12 **僅存在 A1 分支 1e820bd（base 的 adapters.py
  只有節點名常數）**；槽位算式（FP180_A9_VACE_DESIGN_v3.md §6.2）：每人 front 1 張
  預設、升級 +2/人；1 人 3+tail+drive=5、3 人 9+tail+drive=11；加參考視頻即觸頂。
- A3 契約缺口對應：④（resolve 單圖→本契約以 K03 槽位表達完整視圖集）、
  ③（refs→dispatch 槽位分配契約）、②（relay 設定驗證模型，僅驗證不改 API）。

fail-closed：缺件（列角色名＋缺項）、重複版本引用、NaN/inf/bool/字串數字、
零寬/控制字元、超長字串、數量上限，一律 CharacterContractError。

FP180-A12-FIX1（REQA1 F1–F7）：
- **F1 真實物件轉接（正式函式，本模組內）**：``package_from_turnaround(spec, lock, …)``
  （真實 TurnaroundSpec＋LockRecord；approved_images[i] ↔ spec.views[i] 映射，
  asset_id＝sha256、版本＝costume_version）與
  ``package_from_reference_bundle_character(record, …)``（bundle 角色記錄
  slots{asset_id,digest,approval_status}；approval_status 須 approved/locked、
  digest 須 64 hex）。輸出皆再走 build_character_finalization_package 全量驗證。
- **F3**：C0（\x00、\n 等 ord<0x20）與 C1（0x7f–0x9f）控制字元全拒。
- **F4**：allocate 的 package 非 dict／缺 slots → CHARACTER_INVALID（不裸 TypeError）。
- **F5**：upgrade_characters 須為 str 集合；未知 id → UNKNOWN_CHARACTER。
- **F6**：畸形版本報 INVALID_FIELD（含角色名＋欄位），不誤報「缺件」。
  **caps 來源更正**：base fa8ec33 的 adapters.py:368-371 只有 H3 節點名常數；
  9 圖/3 音/3 視頻/混合 12 上限**只存在 A1 分支（wt-fp180-a1-h3 @1e820bd）**，
  本模組常數與 A1 FIX1 對齊——A1 接線時應改 import 單一事實來源。
  **本模組僅支援 ref2va**（FL2VA first+last 算術延後，見
  FP180_A9_VACE_DESIGN_v3.md §6.2）；A1 的 ``tail_first`` 實為 **I2VA 語意**
  （ref2va+tail＝I2VA 起鏡），本契約的 tail_frame 對應該語意。
- **F7（文件）slot→asset_id→路徑解析層最小規格**：本模組止於 asset_id/版本；
  A1 ``normalize_h3_ref2va_media`` 吃**路徑**。最小解析層＝
  (a) slot 視圖 → K03 candidate/LockRecord approved_images 取 media_ref/檔名；
  (b) asset_id/sha256 比對（scene3d_exchange.validate_3d_asset_file 同級驗證）；
  (c) 輸出絕對路徑清單（allowed_root 內）→ 餵 A1；缺檔/sha 不符 fail-closed。
  另注意 A1 對 drive/reference audio 去重，實際音訊數可能少於本模組預估
  （不變量：A12 預估 total ≥ A1 實際 total，接線時做差分測試）。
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
_HEX64_RE = re.compile(r"[0-9a-f]{64}")
_DIGEST_RE = re.compile(r"(?:sha256:)?[0-9a-f]{64}")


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
    if _ZERO_WIDTH_RE.search(value) or any(ord(ch) < 0x20 or 0x7f <= ord(ch) <= 0x9f for ch in value):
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
        if entry is None or version is None or (isinstance(version, str) and not version.strip()):
            missing.append(f"slots.{view}（三視圖必填）")
            continue
        # F6：畸形版本（非空但格式錯）＝INVALID_FIELD（含角色名＋欄位），不得誤報成「缺件」
        version_text = _version_value(version, f"slots.{view}.version")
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

    # 聲線／服裝為必填定稿項：**缺**（None/空）列入 missing；**畸形**（格式錯）→ INVALID_FIELD（F6）
    for field_name in ("voice_version", "costume_version"):
        value = _field(character, field_name)
        if value is None or (isinstance(value, str) and not value.strip()):
            missing.append(field_name)
        else:
            _version_value(value, f"character.{field_name}")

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
    for index, package in enumerate(packages):
        # F4：package 須為含 slots dict 的物件，否則契約例外（不得裸 TypeError／靜默 front-only）
        slots_map = _field(package, "slots")
        if not isinstance(package, dict) and not hasattr(package, "slots"):
            raise CharacterContractError("CHARACTER_INVALID",
                                         f"packages[{index}] 須為 package dict（實得 {type(package).__name__}）")
        if not isinstance(slots_map, dict) or not isinstance(_field(package, "character_id"), str):
            raise CharacterContractError("CHARACTER_INVALID",
                                         f"packages[{index}] 缺 slots dict 或 character_id")
    if len(packages) > 3:
        raise CharacterContractError("SLOT_BUDGET_EXCEEDED",
                                     f"H3 ref2va 最多 3 人（實得 {len(packages)}）",
                                     details={"over": len(packages) - 3})
    videos = ref_videos if isinstance(ref_videos, int) and not isinstance(ref_videos, bool) else -1
    if videos < 0 or videos > MAX_REF_VIDEOS:
        raise CharacterContractError("INVALID_FIELD", f"ref_videos 須為 0..{MAX_REF_VIDEOS} 整數")
    # F5：upgrade_characters 須為字串集合；未知 id fail-closed（不得靜默忽略／誤當字元集合）
    if upgrade_characters is None:
        upgrades: set[str] = set()
    elif isinstance(upgrade_characters, str) or not isinstance(upgrade_characters, (list, tuple, set, frozenset)):
        raise CharacterContractError("INVALID_FIELD",
                                     "upgrade_characters 須為字串集合（不得傳單一字串）")
    else:
        upgrades = set()
        for cid in upgrade_characters:
            if not isinstance(cid, str) or not cid.strip():
                raise CharacterContractError("INVALID_FIELD", f"upgrade_characters 元素須為非空字串：{cid!r}")
            upgrades.add(cid)
        known = {_field(p, "character_id") for p in packages}
        unknown = upgrades - known
        if unknown:
            raise CharacterContractError("UNKNOWN_CHARACTER",
                                         f"upgrade_characters 含未知 character_id：{sorted(unknown)}",
                                         details={"unknown": sorted(unknown)})
    per_character: list[dict[str, Any]] = []
    images = 0
    for package in packages:
        cid = _field(package, "character_id")  # F4：屬性物件亦安全（不裸 subscript TypeError）
        entry = {"character_id": cid, "slots": ["front"], "images": 1}
        if cid in upgrades:
            slots_map = _field(package, "slots")
            missing_views = [v for v in ("side", "back") if not isinstance(_field(slots_map, v), dict)]
            if missing_views:
                raise CharacterContractError("CHARACTER_INCOMPLETE",
                                             f"{cid}：升級需 side/back 已在定稿包（缺 {missing_views}）",
                                             details={"character": cid, "missing_views": missing_views})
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


def package_from_turnaround(spec: Any, lock: Any = None, *, name: Any = None,
                            voice_version: Any, prop_versions: Any = (),
                            closeup_version: Any = None) -> dict[str, Any]:
    """F1／FIX3：真實 TurnaroundSpec（＋LockRecord）→ 合約輸入 dict，並驗證核准與完整性。

    映射規則：LockRecord.approved_images[i] ↔ spec.views[i]；asset_id＝approved_images[i].sha256；
    視圖版本＝spec.costume_version。FIX3 起 fail-closed（CHARACTER_INVALID）：
    - spec.status 須為 ``locked``（與 character_turnaround_service 自身的 :483 gate 一致）；
    - spec.views 須為不重複的 K03 視圖鍵；
    - lock 與 spec 的 project_id／character_id／costume_version 須一致；
    - lock.lock_hash 須非空且等於 ``lock.compute_lock_hash()``（重算比對）；
    - approved_images 須為 list，數量不得多於 views（不靜默忽略多餘項）；每項 sha256 須為
      64 小寫 hex。少於 views → 缺視圖進 missing（CHARACTER_INCOMPLETE）。
    刻意不驗：approved_images 的 filename 與視圖名的對應（上游僅有位置關係）、檔案實體 sha
    （屬 §F7 解析層）。特寫非 turnaround 產物，由 closeup_version 另行提供（可選槽）。
    """
    from app.services.character_slot_model import SLOT_BY_KEY
    from app.services.character_turnaround_service import LockRecord, TurnaroundSpec
    if not isinstance(spec, TurnaroundSpec):
        raise CharacterContractError("CHARACTER_INVALID",
                                     f"spec 須為 TurnaroundSpec（實得 {type(spec).__name__}）")
    if lock is not None and not isinstance(lock, LockRecord):
        raise CharacterContractError("CHARACTER_INVALID",
                                     f"lock 須為 LockRecord 或 None（實得 {type(lock).__name__}）")
    if spec.status != "locked":
        raise CharacterContractError("CHARACTER_INVALID",
                                     f"spec.status 須為 'locked'（實得 {spec.status!r}）",
                                     details={"status": spec.status})
    views = spec.views
    if (not isinstance(views, list) or len(set(views)) != len(views)
            or any(not isinstance(v, str) or v not in SLOT_BY_KEY for v in views)):
        raise CharacterContractError("CHARACTER_INVALID", "spec.views 須為不重複的 K03 視圖鍵 list")
    images: list[Any] = []
    if lock is not None:
        for attr in ("project_id", "character_id", "costume_version"):
            if getattr(lock, attr) != getattr(spec, attr):
                raise CharacterContractError(
                    "CHARACTER_INVALID", f"lock.{attr} 與 spec 不一致",
                    details={"field": attr, "lock": getattr(lock, attr), "spec": getattr(spec, attr)})
        if not isinstance(lock.approved_images, list):
            raise CharacterContractError("CHARACTER_INVALID", "lock.approved_images 須為 list")
        try:
            expected_hash = lock.compute_lock_hash()
        except (TypeError, ValueError):
            raise CharacterContractError("CHARACTER_INVALID", "lock 無法計算 lock_hash") from None
        if not lock.lock_hash or lock.lock_hash != expected_hash:
            raise CharacterContractError("CHARACTER_INVALID", "lock.lock_hash 缺失或與重算值不符",
                                         details={"character": str(spec.character_id)})
        images = list(lock.approved_images)
        if len(images) > len(views):
            raise CharacterContractError(
                "CHARACTER_INVALID", f"approved_images（{len(images)}）多於 views（{len(views)}）")
    cid = str(spec.character_id)
    slots: dict[str, Any] = {}
    for index, view in enumerate(views):
        entry = images[index] if index < len(images) else None
        if entry is None:
            slots[view] = None  # 進 missing（三視圖必填）
            continue
        sha = _field(entry, "sha256")
        if not isinstance(sha, str) or not _HEX64_RE.fullmatch(sha):
            raise CharacterContractError("CHARACTER_INVALID",
                                         f"approved_images[{index}].sha256 須為 64 小寫 hex",
                                         details={"character": cid, "view": view})
        slots[view] = {"version": spec.costume_version, "asset_id": sha}
    display_name = _clean_text(name, "name", allow_empty=True) or f"character-{cid}"
    if closeup_version not in (None, ""):
        slots[OPTIONAL_CLOSEUP] = {"version": _version_value(closeup_version, "closeup_version"),
                                   "asset_id": None}
    return {"character_id": cid, "name": display_name, "slots": slots,
            "voice_version": voice_version, "costume_version": spec.costume_version,
            "prop_versions": list(prop_versions or ())}


def package_from_reference_bundle_character(record: Any, *, name: Any = None,
                                            voice_version: Any,
                                            prop_versions: Any = ()) -> dict[str, Any]:
    """F1＋FIX3：``reference_bundle.compile_reference_bundle()`` 的角色記錄 → 合約輸入。

    相容真實輸出：``version`` 可為 int（≥1）或版本字串；slot ``digest`` 可為 64 小寫 hex
    或 ``sha256:<64hex>``（上游 canonical_digest 慣例）。逐槽：approval_status 須 APPROVED／LOCKED、
    槽鍵須屬 K03、asset_id 非空。pack 層（FIX3，fail-closed CHARACTER_INVALID）：
    approval_status 須屬 ``APPROVED_PACK_STATUSES``、pack_asset_id 非空、asset_set_digest 須存在且
    等於上游 ``compute_asset_set_digest`` 對各槽 {asset_id,digest,media_ref} 的重算值（竄改必拒）。
    輸出 asset_id＝記錄的 asset_id（digest 僅供驗證，不另存）；檔案實體 sha 驗證屬 §F7 解析層。
    """
    from app.services.character_slot_model import SLOT_BY_KEY
    from app.services.reference_bundle import APPROVED_PACK_STATUSES, compute_asset_set_digest
    if not isinstance(record, dict):
        raise CharacterContractError("CHARACTER_INVALID",
                                     f"record 須為 bundle 角色記錄 dict（實得 {type(record).__name__}）")
    cid = str(_clean_text(_field(record, "id"), "record.id"))
    raw_version = _field(record, "version")
    if isinstance(raw_version, int) and not isinstance(raw_version, bool):
        if not 1 <= raw_version < 10 ** 12:
            raise CharacterContractError("INVALID_FIELD", f"{cid}：record.version（int）須為 1..10**12")
        raw_version = str(raw_version)
    record_version = _version_value(raw_version, "record.version")
    slots_raw = _field(record, "slots")
    if not isinstance(slots_raw, dict):
        raise CharacterContractError("CHARACTER_INVALID", f"{cid}：slots 必為 dict",
                                     details={"character": cid})
    slots: dict[str, Any] = {}
    set_input: dict[str, dict[str, str]] = {}
    for key, entry in slots_raw.items():
        key_text = _clean_text(key, "slot key")
        if key_text not in SLOT_BY_KEY:
            raise CharacterContractError("INVALID_FIELD", f"{cid}：slot {key_text!r} 非 K03 視圖")
        if not isinstance(entry, dict):
            raise CharacterContractError("CHARACTER_INVALID", f"{cid}.slots.{key_text} 須為 dict")
        status = str(_field(entry, "approval_status") or "").strip().upper()
        if status not in ("APPROVED", "LOCKED"):
            raise CharacterContractError("CHARACTER_INVALID",
                                         f"{cid}.slots.{key_text}：approval_status={status!r} 須為 APPROVED/LOCKED",
                                         details={"character": cid, "slot": key_text, "approval_status": status})
        digest = _field(entry, "digest")
        if not isinstance(digest, str) or not _DIGEST_RE.fullmatch(digest):
            raise CharacterContractError("CHARACTER_INVALID",
                                         f"{cid}.slots.{key_text}.digest 須為 64 小寫 hex（可含 sha256: 前綴；拒長度不對／非 hex／大寫／空／None）",
                                         details={"character": cid, "slot": key_text, "digest": digest})
        asset_id = _clean_text(_field(entry, "asset_id"), f"{cid}.slots.{key_text}.asset_id")
        media_ref = _clean_text(_field(entry, "media_ref"), f"{cid}.slots.{key_text}.media_ref", allow_empty=True)
        slots[key_text] = {"version": record_version, "asset_id": asset_id}
        set_input[key_text] = {"asset_id": asset_id, "digest": digest, "media_ref": media_ref}
    pack_status = str(_field(record, "approval_status") or "").strip().upper()
    if pack_status not in APPROVED_PACK_STATUSES:
        raise CharacterContractError("CHARACTER_INVALID",
                                     f"{cid}：pack approval_status={pack_status!r} 須屬 {sorted(APPROVED_PACK_STATUSES)}",
                                     details={"character": cid, "approval_status": pack_status})
    _clean_text(_field(record, "pack_asset_id"), f"{cid}.pack_asset_id")
    provided = _field(record, "asset_set_digest")
    if not isinstance(provided, str) or provided != compute_asset_set_digest(set_input):
        raise CharacterContractError("CHARACTER_INVALID",
                                     f"{cid}：asset_set_digest 缺失或與重算值不符",
                                     details={"character": cid})
    display_name = _clean_text(name, "name", allow_empty=True) or f"character-{cid}"
    return {"character_id": cid, "name": display_name, "slots": slots,
            "voice_version": voice_version, "costume_version": record_version,
            "prop_versions": list(prop_versions or ())}


__all__ = ["CharacterContractError", "REQUIRED_VIEWS", "OPTIONAL_CLOSEUP",
           "MAX_CHARACTERS", "MAX_PROPS_PER_CHARACTER", "H3_MAX_TOTAL_MEDIA",
           "build_character_finalization_package", "build_finalization_packages",
           "package_from_turnaround", "package_from_reference_bundle_character",
           "mark_regeneration_impact", "allocate_h3_ref_slots", "validate_relay_settings"]
