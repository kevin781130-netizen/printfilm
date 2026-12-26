"""KNIFE 03 切片 B：角色多視圖槽位模型＋身份/造型 digest＋槽位審批流（純 stdlib，無 I/O、無 GPU）。

血緣註記（K03_PLAN §1b/§3；供體為用戶自有 ShuZhidaoyan）：
- 槽位規格、候選審批流（PENDING/APPROVED/REJECTED）與 `REQUIRED_SLOT_EMPTY`／
  `SLOT_REVIEW_INCOMPLETE` 拒止語彙、以及「固定槽序＋規範化 JSON→sha256」的 asset_set
  digest 演算法，**設計adapted自** `E:\\ShuZhidaoyan\\app\\backend\\character_workshop.py`
  的 SLOT_SPECS／empty_slot_state／compute_asset_set_digest／evaluate_publish_gate（唯讀參考，
  未整檔複製；FILMPRINT 重寫為純函式＋自有錯誤型別＋工單指定槽組）。
- 與供體差異（如實）：槽組為工單指定（front/side/back 必填＝相容既有 3 視圖 turnaround；
  three_quarter/full_body/half_body/face_closeup/expression/pose 可選）；身份/造型欄位分離為
  KNIFE 03 新需求（供體無）；digest 為裸 64-hex（对齐 FILMPRINT 惯例：ref_images／LockRecord
  lock_hash），非供體 ``sha256:`` 前綴；槽狀態機為工單指定 PENDING→APPROVED→LOCKED（槽層級），
  候選審批沿用 PENDING/APPROVED/REJECTED。

身份不变量（KNIFE 03 §2／工單要求）：**換裝（替換 Costume/Accessories 等造型欄位）不得改變
`identity_digest`，但必須改變 `costume_digest`／`asset_set_digest`**——identity digest 只吃
核心身份欄位（CORE_IDENTITY_FIELDS），造型欄位一律不進 identity。
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List, Optional, Tuple

# ---------------------------------------------------------------------------
# 槽位規格（必填＝相容既有 3 視圖 turnaround；可選＝KNIFE 03 多視圖延伸）
# ---------------------------------------------------------------------------

SLOT_SPECS: Tuple[Dict[str, Any], ...] = (
    {"key": "front", "index": 1, "label": "正面", "required": True, "role": "identity"},
    {"key": "side", "index": 2, "label": "側面", "required": True, "role": "identity"},
    {"key": "back", "index": 3, "label": "背面", "required": True, "role": "identity"},
    {"key": "three_quarter", "index": 4, "label": "45°", "required": False, "role": "identity"},
    {"key": "full_body", "index": 5, "label": "全身", "required": False, "role": "reference"},
    {"key": "half_body", "index": 6, "label": "半身", "required": False, "role": "reference"},
    {"key": "face_closeup", "index": 7, "label": "臉部特寫", "required": False, "role": "identity"},
    {"key": "expression", "index": 8, "label": "表情", "required": False, "role": "reference"},
    {"key": "pose", "index": 9, "label": "姿勢", "required": False, "role": "reference"},
)
SLOT_BY_KEY: Dict[str, Dict[str, Any]] = {s["key"]: s for s in SLOT_SPECS}
SLOT_KEYS: Tuple[str, ...] = tuple(s["key"] for s in SLOT_SPECS)
REQUIRED_SLOTS: Tuple[str, ...] = tuple(s["key"] for s in SLOT_SPECS if s["required"])
OPTIONAL_SLOTS: Tuple[str, ...] = tuple(s["key"] for s in SLOT_SPECS if not s["required"])

# ---------------------------------------------------------------------------
# 欄位分離：核心身份（不可因換裝改變）vs 可變造型
# ---------------------------------------------------------------------------

CORE_IDENTITY_FIELDS: Tuple[str, ...] = ("face", "hair", "body", "skin", "age", "voice")
STYLING_FIELDS: Tuple[str, ...] = ("costume", "accessories", "makeup", "expression", "pose")

# 槽位／候選審批狀態（工單指定；候選層沿用供體語彙）
SLOT_STATUSES: Tuple[str, ...] = ("PENDING", "APPROVED", "LOCKED")
REVIEW_STATES: Tuple[str, ...] = ("PENDING", "APPROVED", "REJECTED")

MAX_CANDIDATES_PER_SLOT = 32


class SlotModelError(ValueError):
    """槽位模型操作失敗；`code` 為穩定拒止碼（工單指定族＋必要擴充）。"""

    def __init__(self, code: str, message: str, *, slot: Optional[str] = None):
        self.code = code
        self.slot = slot
        super().__init__(f"{code}: {message}")


# ---------------------------------------------------------------------------
# 規範化與 digest（確定性：同內容同 digest；字典鍵序／多餘空白不影響）
# ---------------------------------------------------------------------------


def canonical_bytes(obj: Any) -> bytes:
    """規範化 JSON：鍵排序、緊湊分隔、ASCII 安全、禁 NaN（供體 canonical_bytes 之 FILMPRINT 適配）。"""
    return json.dumps(obj, sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _digest_of(obj: Any) -> str:
    return hashlib.sha256(canonical_bytes(obj)).hexdigest()


def _normalize_fields(raw: Optional[Dict[str, Any]], allowed: Tuple[str, ...], field_label: str) -> Dict[str, str]:
    """欄位規範化：只收 allowed 欄位；未知欄位拒絕；None→略過；字串 strip（大小寫保留＝語意）；
    缺欄＝空字串（故「缺」與「空」同 digest＝確定性）。"""
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise SlotModelError("INVALID_FIELDS", f"{field_label} must be an object")
    unknown = sorted(set(str(k) for k in raw) - set(allowed))
    if unknown:
        raise SlotModelError("UNKNOWN_FIELD", f"{field_label} unknown fields: {', '.join(unknown)}")
    out: Dict[str, str] = {}
    for key in allowed:
        val = raw.get(key)
        if val is None:
            out[key] = ""
        elif isinstance(val, str):
            out[key] = val.strip()
        else:
            out[key] = str(val).strip()
    return out


def normalize_identity_fields(raw: Optional[Dict[str, Any]]) -> Dict[str, str]:
    """核心身份欄位規範化（face/hair/body/skin/age/voice）。"""
    return _normalize_fields(raw, CORE_IDENTITY_FIELDS, "identity")


def normalize_styling_fields(raw: Optional[Dict[str, Any]]) -> Dict[str, str]:
    """可變造型欄位規範化（costume/accessories/makeup/expression/pose）。"""
    return _normalize_fields(raw, STYLING_FIELDS, "styling")


def compute_identity_digest(identity_fields: Optional[Dict[str, Any]] = None) -> str:
    """核心身份 digest：**只**吃 CORE_IDENTITY_FIELDS。換裝（造型欄位）不進入此計算→换装身份不变。"""
    fields = normalize_identity_fields(identity_fields)
    return _digest_of({"schema": "filmptr.character_identity.v1", "fields": fields})


def compute_costume_digest(styling_fields: Optional[Dict[str, Any]] = None) -> str:
    """造型 digest：只吃 STYLING_FIELDS（costume/accessories/makeup/expression/pose）。"""
    fields = normalize_styling_fields(styling_fields)
    return _digest_of({"schema": "filmptr.character_costume.v1", "fields": fields})


def _slot_entry_pairs(slot_entries: Dict[str, Any]) -> Dict[str, Dict[str, str]]:
    """固定槽序輸出完整 entries（須同時有 asset_id 與 digest/sha256；不完整者略過＝供體语义）。"""
    ordered: Dict[str, Dict[str, str]] = {}
    for key in SLOT_KEYS:
        entry = slot_entries.get(key) if isinstance(slot_entries, dict) else None
        if not isinstance(entry, dict):
            continue
        asset_id = entry.get("asset_id")
        digest = entry.get("digest") or entry.get("sha256")
        if asset_id and digest:
            ordered[key] = {"asset_id": str(asset_id), "digest": str(digest)}
    return ordered


def compute_asset_set_digest(
    slot_entries: Optional[Dict[str, Any]],
    *,
    identity_digest: Optional[str] = None,
    costume_digest: Optional[str] = None,
) -> str:
    """asset_set digest：固定槽序的槽位資產＋（可選）身份/造型 digest 的規範化 sha256。

    换装不变量：costume_digest 變→本 digest 必變（造型欄位不進 identity_digest，但進本 digest）。
    """
    payload: Dict[str, Any] = {
        "schema": "filmptr.character_asset_set.v1",
        "slots": _slot_entry_pairs(slot_entries or {}),
    }
    if identity_digest is not None:
        payload["identity_digest"] = str(identity_digest)
    if costume_digest is not None:
        payload["costume_digest"] = str(costume_digest)
    return _digest_of(payload)


# ---------------------------------------------------------------------------
# 槽位狀態機（PENDING → APPROVED → LOCKED；候選審批 PENDING/APPROVED/REJECTED）
# ---------------------------------------------------------------------------


def empty_slot_state() -> Dict[str, Any]:
    """空槽（PENDING、無候選、未選定）。"""
    return {"status": "PENDING", "candidates": [], "selected_candidate_id": None}


def new_slot_set() -> Dict[str, Dict[str, Any]]:
    """全槽空狀態（固定槽序）。"""
    return {key: empty_slot_state() for key in SLOT_KEYS}


def _validate_slot_key(slot_set: Dict[str, Any], key: str) -> str:
    k = str(key or "").strip()
    if k not in SLOT_BY_KEY:
        raise SlotModelError("SLOT_UNKNOWN", f"unknown slot {key!r}", slot=key)
    slot = slot_set.get(k)
    if not isinstance(slot, dict):
        slot_set[k] = empty_slot_state()
        slot = slot_set[k]
    return k


def _require_unlocked(key: str, slot: Dict[str, Any]) -> None:
    if slot.get("status") == "LOCKED":
        raise SlotModelError("LOCKED_SLOT_IMMUTABLE", f"slot {key!r} is locked; immutable", slot=key)


def add_candidate(slot_set: Dict[str, Any], key: str, candidate: Dict[str, Any],
                  *, candidate_id: Optional[str] = None) -> Dict[str, Any]:
    """新增候選（PENDING）。LOCKED 槽→LOCKED_SLOT_IMMUTABLE；重複 id→SLOT_DUPLICATE_CANDIDATE。"""
    k = _validate_slot_key(slot_set, key)
    _require_unlocked(k, slot_set[k])
    slot = slot_set[k]
    if not isinstance(candidate, dict):
        raise SlotModelError("INVALID_CANDIDATE", "candidate must be an object", slot=k)
    cid = str(candidate_id or candidate.get("candidate_id") or "").strip()
    if not cid:
        raise SlotModelError("INVALID_CANDIDATE", "candidate requires a candidate_id", slot=k)
    cands = slot.setdefault("candidates", [])
    if len(cands) >= MAX_CANDIDATES_PER_SLOT:
        raise SlotModelError("SLOT_FULL", f"slot {k!r} has {len(cands)} candidates (max {MAX_CANDIDATES_PER_SLOT})", slot=k)
    if any(c.get("candidate_id") == cid for c in cands):
        raise SlotModelError("SLOT_DUPLICATE_CANDIDATE", f"candidate {cid!r} already exists in {k!r}", slot=k)
    rec = dict(candidate)
    rec["candidate_id"] = cid
    rec["review_status"] = "PENDING"
    cands.append(rec)
    return rec


def review_candidate(slot_set: Dict[str, Any], key: str, candidate_id: str, status: str) -> Dict[str, Any]:
    """候選審批：僅 PENDING 候選可審（→APPROVED/REJECTED）。LOCKED 槽→LOCKED_SLOT_IMMUTABLE。"""
    k = _validate_slot_key(slot_set, key)
    _require_unlocked(k, slot_set[k])
    st = str(status or "").strip().upper()
    if st not in ("APPROVED", "REJECTED"):
        raise SlotModelError("INVALID_REVIEW_STATUS", f"review status must be APPROVED or REJECTED, got {status!r}", slot=k)
    slot = slot_set[k]
    for cand in slot.get("candidates", []):
        if cand.get("candidate_id") == candidate_id:
            if cand.get("review_status") != "PENDING":
                raise SlotModelError("SLOT_REVIEW_INCOMPLETE",
                                     f"candidate {candidate_id!r} in {k!r} is already {cand.get('review_status')}", slot=k)
            cand["review_status"] = st
            return cand
    raise SlotModelError("CANDIDATE_NOT_FOUND", f"candidate {candidate_id!r} not in {k!r}", slot=k)


def select_final(slot_set: Dict[str, Any], key: str, candidate_id: str) -> Dict[str, Any]:
    """選定槽終選：候選必為 APPROVED（否則 SLOT_REVIEW_INCOMPLETE）。LOCKED 槽→LOCKED_SLOT_IMMUTABLE。"""
    k = _validate_slot_key(slot_set, key)
    _require_unlocked(k, slot_set[k])
    slot = slot_set[k]
    for cand in slot.get("candidates", []):
        if cand.get("candidate_id") == candidate_id:
            if cand.get("review_status") != "APPROVED":
                raise SlotModelError("SLOT_REVIEW_INCOMPLETE",
                                     f"candidate {candidate_id!r} in {k!r} is not APPROVED (final selection requires approval)",
                                     slot=k)
            slot["selected_candidate_id"] = candidate_id
            return cand
    raise SlotModelError("CANDIDATE_NOT_FOUND", f"candidate {candidate_id!r} not in {k!r}", slot=k)


def approve_slot(slot_set: Dict[str, Any], key: str) -> Dict[str, Any]:
    """槽審批：已選定 APPROVED 終選→槽 APPROVED。LOCKED 槽→LOCKED_SLOT_IMMUTABLE。"""
    k = _validate_slot_key(slot_set, key)
    _require_unlocked(k, slot_set[k])
    slot = slot_set[k]
    sel = slot.get("selected_candidate_id")
    selected = next((c for c in slot.get("candidates", []) if c.get("candidate_id") == sel), None) if sel else None
    if selected is None or selected.get("review_status") != "APPROVED":
        raise SlotModelError("SLOT_REVIEW_INCOMPLETE",
                             f"slot {k!r} has no APPROVED selected final candidate", slot=k)
    slot["status"] = "APPROVED"
    return slot


def lock_slot(slot_set: Dict[str, Any], key: str) -> Dict[str, Any]:
    """槽鎖定：APPROVED→LOCKED（此後任何修改→LOCKED_SLOT_IMMUTABLE，防覆寫）。"""
    k = _validate_slot_key(slot_set, key)
    slot = slot_set[k]
    if slot.get("status") == "LOCKED":
        raise SlotModelError("LOCKED_SLOT_IMMUTABLE", f"slot {k!r} is already locked", slot=k)
    if slot.get("status") != "APPROVED":
        raise SlotModelError("SLOT_REVIEW_INCOMPLETE",
                             f"slot {k!r} must be APPROVED before locking (status={slot.get('status')})", slot=k)
    slot["status"] = "LOCKED"
    return slot


def evaluate_slot_set(slot_set: Dict[str, Any]) -> Dict[str, Any]:
    """唯讀評估（不改任何狀態）：回傳 issues／ready／slot_statuses。

    拒止碼（工單指定族）：REQUIRED_SLOT_EMPTY（必填槽無候選）、
    SLOT_REVIEW_INCOMPLETE（有 PENDING 候選、或已填槽缺 APPROVED 終選）。
    ready＝issues 為空。
    """
    issues: List[Dict[str, Any]] = []
    slot_statuses: Dict[str, Any] = {}
    raw = slot_set if isinstance(slot_set, dict) else {}
    for spec in SLOT_SPECS:
        key = spec["key"]
        slot = raw.get(key) if isinstance(raw.get(key), dict) else empty_slot_state()
        cands = list(slot.get("candidates") or [])
        pending = [c for c in cands if c.get("review_status") == "PENDING"]
        approved = [c for c in cands if c.get("review_status") == "APPROVED"]
        rejected = [c for c in cands if c.get("review_status") == "REJECTED"]
        sel_id = slot.get("selected_candidate_id")
        selected = next((c for c in cands if c.get("candidate_id") == sel_id), None) if sel_id else None
        label = spec["label"]
        if spec["required"]:
            if not cands:
                issues.append({"code": "REQUIRED_SLOT_EMPTY", "slot": key,
                               "message": f"必填槽『{label}』尚無候選。"})
            elif pending:
                issues.append({"code": "SLOT_REVIEW_INCOMPLETE", "slot": key,
                               "message": f"必填槽『{label}』仍有 {len(pending)} 個 PENDING 候選。"})
            elif selected is None or selected.get("review_status") != "APPROVED":
                issues.append({"code": "SLOT_REVIEW_INCOMPLETE", "slot": key,
                               "message": f"必填槽『{label}』缺 APPROVED 終選。"})
        else:
            if cands and pending:
                issues.append({"code": "SLOT_REVIEW_INCOMPLETE", "slot": key,
                               "message": f"已填可選槽『{label}』仍有 {len(pending)} 個 PENDING 候選。"})
        slot_statuses[key] = {
            "required": bool(spec["required"]),
            "label": label,
            "status": slot.get("status", "PENDING"),
            "total": len(cands),
            "pending": len(pending),
            "approved": len(approved),
            "rejected": len(rejected),
            "selected_candidate_id": sel_id if selected and selected.get("review_status") == "APPROVED" else None,
            "ready": (not pending) and bool(selected) and selected.get("review_status") == "APPROVED",
        }
    return {"ready": not issues, "issues": issues, "slot_statuses": slot_statuses,
            "required_slots": list(REQUIRED_SLOTS), "optional_slots": list(OPTIONAL_SLOTS)}
