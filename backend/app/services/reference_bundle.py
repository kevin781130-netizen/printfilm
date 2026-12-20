"""K03-C｜h3.reference_bundle.v1 契約編譯器與驗證器（純 Python＋hashlib，零供體耦合）。

血緣註記（ADAPT-rewrite）：
- 契約語彙（`h3.reference_bundle.v1`、角色固定版本／`pack_asset_id`／`asset_set_digest`／三視圖槽位、
  確定性 canonical JSON SHA-256 `bundle_digest`、拒絕碼族）改寫移植自
  `E:\\ShuZhidaoyan\\REFERENCE_COMPILER_CONTRACT.md` 與 `K03_PLAN.md`／`CHARACTER_IDENTITY_SPEC.md`。
- 本模組完全獨立於供體 `film_ir`/`character_workshop`/`previs`/`director_api`，不複製素材、不觸碰 DB 或 GPU。
"""
from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from typing import Any, Mapping, Sequence

from app.services.media_ref_limits import MAX_REFERENCE_IMAGES

SCHEMA_VERSION = "h3.reference_bundle.v1"
REQUIRED_SLOTS: tuple[str, ...] = ("front", "side", "back")
APPROVED_PACK_STATUSES: frozenset[str] = frozenset({"APPROVED_LOCKED", "LOCKED"})
APPROVED_SLOT_STATUSES: frozenset[str] = frozenset({"APPROVED", "LOCKED"})


class ReferenceBundleError(ValueError):
    """Reference bundle 契約驗證失敗；`code` 為穩定機器可讀拒絕碼。"""

    def __init__(self, code: str, message: str, *, details: Any = None) -> None:
        self.code = code
        self.details = details
        super().__init__(f"{code}: {message}")


def canonical_json(value: Any) -> str:
    """確定性 canonical JSON 字串（鍵排序、無多餘空白）。"""
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def canonical_digest(value: Any) -> str:
    """計算物件的確定性 `sha256:<64-hex>` 摘要。"""
    return "sha256:" + hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def compute_asset_set_digest(slots: Mapping[str, Mapping[str, Any]]) -> str:
    """依排序後槽位內容（asset_id、digest、media_ref）計算角色資產集摘要。"""
    normalized = [
        {
            "slot_id": slot_id,
            "asset_id": str(entry.get("asset_id") or ""),
            "digest": str(entry.get("digest") or ""),
            "media_ref": str(entry.get("media_ref") or ""),
        }
        for slot_id, entry in sorted(slots.items())
    ]
    return canonical_digest(normalized)


def _normalize_character(raw: Mapping[str, Any]) -> tuple[dict[str, Any], list[str]]:
    if not isinstance(raw, Mapping):
        raise ReferenceBundleError("BUNDLE_SCHEMA_INVALID", "character entry must be a mapping")
    char_id = str(raw.get("id") or raw.get("character_id") or "").strip()
    if not char_id:
        raise ReferenceBundleError("BUNDLE_SCHEMA_INVALID", "character id is required")
    pack_status = str(raw.get("approval_status") or raw.get("status") or "").strip().upper()
    pack_asset_id = str(raw.get("pack_asset_id") or "").strip()
    if pack_status not in APPROVED_PACK_STATUSES or not pack_asset_id:
        raise ReferenceBundleError(
            "LOCKED_CHARACTER_PACK_REQUIRED",
            f"character {char_id!r} requires an APPROVED_LOCKED pack with pack_asset_id",
            details={"character_id": char_id, "approval_status": pack_status},
        )
    version = int(raw.get("version") or 1)
    if version < 1:
        raise ReferenceBundleError("BUNDLE_SCHEMA_INVALID", f"character {char_id!r} version must be >= 1")

    raw_slots = raw.get("slots")
    if not isinstance(raw_slots, Mapping):
        raise ReferenceBundleError("REQUIRED_SLOT_EMPTY", f"character {char_id!r} has no slots mapping")

    # 檢查必填視圖槽（front / side / back）
    for req_slot in REQUIRED_SLOTS:
        entry = raw_slots.get(req_slot)
        if not isinstance(entry, Mapping) or not str(entry.get("asset_id") or "").strip() or not str(entry.get("digest") or "").strip():
            raise ReferenceBundleError(
                "REQUIRED_SLOT_EMPTY",
                f"character {char_id!r} missing required slot {req_slot!r}",
                details={"character_id": char_id, "slot": req_slot},
            )

    normalized_slots: dict[str, dict[str, Any]] = {}
    ref_keys: list[str] = []
    for slot_id, entry in sorted(raw_slots.items()):
        if not isinstance(entry, Mapping):
            continue
        asset_id = str(entry.get("asset_id") or "").strip()
        if not asset_id:
            if slot_id in REQUIRED_SLOTS:
                raise ReferenceBundleError("REQUIRED_SLOT_EMPTY", f"required slot {slot_id!r} is empty")
            continue
        slot_status = str(entry.get("approval_status") or entry.get("status") or "").strip().upper()
        if slot_status not in APPROVED_SLOT_STATUSES:
            raise ReferenceBundleError(
                "SLOT_REVIEW_INCOMPLETE",
                f"character {char_id!r} slot {slot_id!r} is not approved ({slot_status or 'UNSET'})",
                details={"character_id": char_id, "slot": slot_id, "status": slot_status},
            )
        digest = str(entry.get("digest") or "").strip()
        if not digest:
            raise ReferenceBundleError(
                "REQUIRED_SLOT_EMPTY",
                f"character {char_id!r} slot {slot_id!r} missing digest",
                details={"character_id": char_id, "slot": slot_id},
            )
        media_ref = str(entry.get("media_ref") or "").strip()
        normalized_slots[slot_id] = {
            "asset_id": asset_id,
            "digest": digest,
            "media_ref": media_ref,
            "approval_status": slot_status,
        }
        ref_keys.append(media_ref or f"asset:{asset_id}")

    computed_set_digest = compute_asset_set_digest(normalized_slots)
    provided_set_digest = str(raw.get("asset_set_digest") or "").strip()
    if provided_set_digest and provided_set_digest != computed_set_digest:
        raise ReferenceBundleError(
            "BUNDLE_DIGEST_MISMATCH",
            f"character {char_id!r} asset_set_digest mismatch",
            details={"character_id": char_id},
        )
    identity_digest = str(raw.get("identity_digest") or "").strip() or canonical_digest({
        "id": char_id,
        "version": version,
        "asset_set_digest": computed_set_digest,
    })
    record = {
        "id": char_id,
        "version": version,
        "identity_digest": identity_digest,
        "pack_asset_id": pack_asset_id,
        "asset_set_digest": computed_set_digest,
        "approval_status": pack_status,
        "slots": normalized_slots,
        "three_views": {k: normalized_slots[k]["asset_id"] for k in REQUIRED_SLOTS},
    }
    return record, ref_keys


def compile_reference_bundle(
    *,
    project_id: int | str,
    shot_id: str,
    characters: Sequence[Mapping[str, Any]],
    scene_references: Sequence[str] = (),
    shot_references: Sequence[str] = (),
    shot_prompt: str = "",
    max_reference_images: int = MAX_REFERENCE_IMAGES,
) -> dict[str, Any]:
    """編譯模型無關之 `h3.reference_bundle.v1` 並計算確定性 `bundle_digest`。"""
    sid = str(shot_id or "").strip()
    if not sid:
        raise ReferenceBundleError("BUNDLE_SCHEMA_INVALID", "shot_id is required")
    limit = int(max_reference_images)
    if limit < 1:
        raise ReferenceBundleError("BUNDLE_SCHEMA_INVALID", "max_reference_images must be >= 1")

    compiled_chars: list[dict[str, Any]] = []
    seen_char_ids: set[str] = set()
    all_refs: list[str] = []
    for raw_char in characters:
        rec, ref_keys = _normalize_character(raw_char)
        if rec["id"] in seen_char_ids:
            raise ReferenceBundleError("BUNDLE_SCHEMA_INVALID", f"duplicate character id {rec['id']!r}")
        seen_char_ids.add(rec["id"])
        compiled_chars.append(rec)
        all_refs.extend(ref_keys)

    compiled_chars.sort(key=lambda item: item["id"])
    clean_scene = sorted({str(u).strip() for u in scene_references if str(u).strip()})
    clean_shot = sorted({str(u).strip() for u in shot_references if str(u).strip()})
    all_refs.extend(clean_scene)
    all_refs.extend(clean_shot)
    unique_refs = sorted(set(all_refs))

    if len(unique_refs) > limit:
        raise ReferenceBundleError(
            "REFERENCE_LIMIT_EXCEEDED",
            f"reference image count {len(unique_refs)} exceeds limit {limit}",
            details={"count": len(unique_refs), "limit": limit},
        )

    body: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "project_id": project_id,
        "shot_id": sid,
        "shot_prompt": str(shot_prompt or ""),
        "characters": compiled_chars,
        "scene_references": clean_scene,
        "shot_references": clean_shot,
        "reference_count": len(unique_refs),
    }
    return {**body, "bundle_digest": canonical_digest(body)}


def validate_reference_bundle(
    bundle: Mapping[str, Any],
    *,
    max_reference_images: int = MAX_REFERENCE_IMAGES,
) -> dict[str, Any]:
    """驗證既有 bundle 的 schema、角色/槽位契約、參考圖上限與 `bundle_digest` 完整性。"""
    if not isinstance(bundle, Mapping):
        raise ReferenceBundleError("BUNDLE_SCHEMA_INVALID", "bundle must be a mapping")
    if bundle.get("schema_version") != SCHEMA_VERSION:
        raise ReferenceBundleError(
            "BUNDLE_SCHEMA_INVALID",
            f"unsupported schema_version: {bundle.get('schema_version')!r}",
        )
    stored_digest = str(bundle.get("bundle_digest") or "").strip()
    if not stored_digest:
        raise ReferenceBundleError("BUNDLE_DIGEST_MISMATCH", "bundle_digest is missing")

    body = {k: deepcopy(v) for k, v in bundle.items() if k != "bundle_digest"}
    if canonical_digest(body) != stored_digest:
        raise ReferenceBundleError("BUNDLE_DIGEST_MISMATCH", "bundle_digest does not match canonical bundle content")

    recompiled = compile_reference_bundle(
        project_id=bundle.get("project_id"),
        shot_id=str(bundle.get("shot_id") or ""),
        characters=bundle.get("characters") or (),
        scene_references=bundle.get("scene_references") or (),
        shot_references=bundle.get("shot_references") or (),
        shot_prompt=str(bundle.get("shot_prompt") or ""),
        max_reference_images=max_reference_images,
    )
    if recompiled["bundle_digest"] != stored_digest:
        raise ReferenceBundleError("BUNDLE_DIGEST_MISMATCH", "recompiled bundle_digest mismatch")
    return recompiled


__all__ = [
    "APPROVED_PACK_STATUSES",
    "APPROVED_SLOT_STATUSES",
    "MAX_REFERENCE_IMAGES",
    "REQUIRED_SLOTS",
    "ReferenceBundleError",
    "SCHEMA_VERSION",
    "canonical_digest",
    "canonical_json",
    "compile_reference_bundle",
    "compute_asset_set_digest",
    "validate_reference_bundle",
]
