"""H3-4：9/3/3 參考槽位分配器（導演台，每鏡一份 reference_bundle）——純函式、fail-closed、零 I/O。

規格來源（grounded）：MINIMAX_H3_FUSION_PLAN.md S-d4 與 §3。
「9/3/3」＝ 參考圖 ≤9／參考影片 ≤3／獨立音訊 ≤3（視覺混合計 12、參考素材計 15、全部輸入鍵上限 18）；
**不是**時間槽。上限常數沿用 app.services.ref2va_slot_budget（單一事實來源）。
超限降級序（先砍者在前）：風格圖 → 場景次要角度 → 道具 → 服裝 → 三視圖 → 次要角色鎖臉；
絕不砍：主角色鎖臉、首幀錨、語音／節奏音訊。砍掉的內容回傳 decision_log。

**最小假設**（計畫未逐字規定，已於報告標記）：
A1 角色集合與降級位階如下表（服裝／三視圖插在道具與次要鎖臉之間）；A2 場景錨（空場景圖）同為受保護且必備
（沿用 ref2va_slot_budget 的 scene_anchor 規則）；A3 必備 ＝ ≥1 主角色鎖臉＋1 場景錨，缺則 SLOT_REQUIRED_MISSING；
A4 影片位階 motion_demo < camera_move < tail_bridge（動作示範最貴先砍），影片無受保護項；
A5 音訊 voice／rhythm 受保護，ambient 可砍；A6 ref 為不透明的資產 ID／相對路徑，只驗形狀，不驗檔案存在；
A7 decision_log 由 bundle 決定性重算，不另行持久化；A8 影片「配套音軌」不佔獨立位，只在 limits 並記。
"""
from __future__ import annotations

import re
from typing import Any

from app.services.ref2va_slot_budget import MAX_AUDIOS, MAX_PICTURES, MAX_TOTAL, MAX_VIDEOS

MAX_ITEMS = 60
MAX_REFERENCE = MAX_TOTAL + MAX_AUDIOS  # 15
MAX_INPUT_KEYS = 18

PICTURE_ROLES = ("face_lock", "first_frame", "scene_anchor", "scene_angle", "turnaround", "costume", "prop", "style")
VIDEO_ROLES = ("motion_demo", "camera_move", "tail_bridge")
AUDIO_ROLES = ("voice", "rhythm", "ambient")
_ROLES = {"picture": PICTURE_ROLES, "video": VIDEO_ROLES, "audio": AUDIO_ROLES}
# 保留優先（愈大愈後砍）；受保護者不在表內。
_KEEP_RANK = {
    "style": 0, "scene_angle": 1, "prop": 2, "costume": 3, "turnaround": 4, "face_lock": 5,   # face_lock＝次要角色鎖臉
    "motion_demo": 0, "camera_move": 1, "tail_bridge": 2,
    "ambient": 0,
}
_ITEM_KEYS = {"kind", "role", "ref"}
_REF_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/\-]{0,199}")

# 寫入（422）與渲染重驗（409，SLOT_INVALID_STORED）。
SLOT_BUNDLE_INVALID = "SLOT_BUNDLE_INVALID"
SLOT_DUPLICATE_REF = "SLOT_DUPLICATE_REF"
SLOT_FIRST_FRAME_DUPLICATE = "SLOT_FIRST_FRAME_DUPLICATE"
SLOT_REQUIRED_MISSING = "SLOT_REQUIRED_MISSING"
SLOT_PROTECTED_OVERFLOW = "SLOT_PROTECTED_OVERFLOW"
SLOT_INVALID_STORED = "SLOT_INVALID_STORED"


class SlotError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


def _ref_ok(ref: Any) -> bool:
    if type(ref) is not str or not _REF_RE.fullmatch(ref):
        return False
    return not any(seg in ("", ".", "..") for seg in ref.split("/")) and "//" not in ref


def coerce_reference_bundle(value: Any) -> list[dict[str, Any]]:
    """驗證並正規化 bundle；`[]` 為明確清空。任一項非法或重疊 → 整組拒收。"""
    if type(value) is not list or len(value) > MAX_ITEMS:
        raise SlotError(SLOT_BUNDLE_INVALID, f"reference bundle must be a list of at most {MAX_ITEMS} items")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for i, raw in enumerate(value):
        if type(raw) is not dict or not _ITEM_KEYS <= set(raw) or not set(raw) <= _ITEM_KEYS | {"primary"}:
            raise SlotError(SLOT_BUNDLE_INVALID, f"item {i}: keys must be kind/role/ref (+ optional primary)")
        kind, role, ref = raw["kind"], raw["role"], raw["ref"]
        if type(kind) is not str or kind not in _ROLES or type(role) is not str or role not in _ROLES[kind]:
            raise SlotError(SLOT_BUNDLE_INVALID, f"item {i}: unknown kind/role")
        if not _ref_ok(ref):
            raise SlotError(SLOT_BUNDLE_INVALID, f"item {i}: ref must be a safe asset id or relative path")
        primary = raw.get("primary", False)
        if type(primary) is not bool or (primary and not (kind == "picture" and role == "face_lock")):
            raise SlotError(SLOT_BUNDLE_INVALID, f"item {i}: primary is a boolean and only valid on picture/face_lock")
        key = ref.lower()
        if key in seen:
            raise SlotError(SLOT_DUPLICATE_REF, f"item {i}: ref {ref!r} is used more than once")
        seen.add(key)
        out.append({"kind": kind, "role": role, "ref": ref, "primary": primary})
    if sum(1 for it in out if it["role"] == "first_frame") > 1:
        raise SlotError(SLOT_FIRST_FRAME_DUPLICATE, "at most one first_frame anchor per shot")
    return out


def _protected(item: dict[str, Any]) -> bool:
    return (item["kind"] == "picture" and (item["role"] in ("first_frame", "scene_anchor") or (item["role"] == "face_lock" and item["primary"]))) \
        or (item["kind"] == "audio" and item["role"] in ("voice", "rhythm"))


def _fit(items: list[dict[str, Any]], limit: int, kind: str, log: list[dict[str, Any]]) -> list[dict[str, Any]]:
    prot = [it for it in items if _protected(it)]
    if len(prot) > limit:
        raise SlotError(SLOT_PROTECTED_OVERFLOW, f"{len(prot)} protected {kind} items exceed the {limit}-slot limit")
    free = [(i, it) for i, it in enumerate(items) if not _protected(it)]
    # 保留優先：位階高者先留；同位階先出現者先留（後出現者先砍）。
    free.sort(key=lambda p: (-_KEEP_RANK[p[1]["role"]], p[0]))
    keep_n = limit - len(prot)
    dropped = free[keep_n:]
    dropped_ids = {id(it) for _, it in dropped}
    for _, it in sorted(dropped, key=lambda p: (_KEEP_RANK[p[1]["role"]], -p[0])):
        log.append({"ref": it["ref"], "kind": kind, "role": it["role"], "reason": "SLOT_DEGRADED_OVER_LIMIT"})
    return [it for it in items if id(it) not in dropped_ids]


def allocate_slots(bundle: Any) -> dict[str, Any]:
    """依 9/3/3 分配；缺必備項／受保護項超槽 → SlotError（不輸出半成品）。輸入須為 coerce 後的 bundle。"""
    items = coerce_reference_bundle(bundle)
    if not any(it["role"] == "face_lock" and it["primary"] for it in items):
        raise SlotError(SLOT_REQUIRED_MISSING, "a primary face_lock picture is required")
    if not any(it["role"] == "scene_anchor" for it in items):
        raise SlotError(SLOT_REQUIRED_MISSING, "a scene_anchor picture is required")
    log: list[dict[str, Any]] = []
    pics = _fit([it for it in items if it["kind"] == "picture"], MAX_PICTURES, "picture", log)
    vids = _fit([it for it in items if it["kind"] == "video"], MAX_VIDEOS, "video", log)
    auds = _fit([it for it in items if it["kind"] == "audio"], MAX_AUDIOS, "audio", log)
    return {
        "status": "degraded" if log else "ready",
        "pictures": pics, "videos": vids, "audios": auds,
        "counts": {"pictures": len(pics), "videos": len(vids), "audios": len(auds),
                   "visual": len(pics) + len(vids), "reference": len(pics) + len(vids) + len(auds)},
        "limits": {"pictures": MAX_PICTURES, "videos": MAX_VIDEOS, "audios": MAX_AUDIOS,
                   "visual": MAX_TOTAL, "reference": MAX_REFERENCE, "input_keys": MAX_INPUT_KEYS},
        "decision_log": log,
    }


def slot_view(shot: dict[str, Any]) -> dict[str, Any]:
    """生產檢視用：不拋例外；未建 → not_built，已存資料重驗失敗 → invalid（不假裝 ready）。"""
    raw = shot.get("reference_bundle") if isinstance(shot, dict) else None
    if raw is None:
        return {"status": "not_built", "allocation": None}
    try:
        alloc = allocate_slots(raw)
    except SlotError:
        return {"status": "invalid", "allocation": None}
    return {"status": alloc["status"], "allocation": alloc}


def revalidate_stored(shot: dict[str, Any]) -> dict[str, Any] | None:
    """渲染層重驗：未存回 None；已存但損壞／不再可分配 → SLOT_INVALID_STORED（409）。"""
    raw = shot.get("reference_bundle")
    if raw is None:
        return None
    try:
        return allocate_slots(raw)
    except SlotError:
        raise SlotError(SLOT_INVALID_STORED, "stored reference bundle is corrupted or no longer allocatable; re-save it") from None
