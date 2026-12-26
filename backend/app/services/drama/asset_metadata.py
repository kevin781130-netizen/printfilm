"""资产当前媒体的来源与参数快照，独立于可编辑的下次生成选项。"""
from copy import deepcopy
from datetime import UTC, datetime
from typing import Any


def generated_media_metadata(*, model_id: str | None, prompt: str, options: dict, **extra: Any) -> dict:
    """在成功生成后保存调用参数，不读取之后可能改变的界面默认值。"""
    return {
        "source": "generated", "model_id": model_id or None,
        "prompt": prompt, "parameters": deepcopy(options),
        "created_at": datetime.now(UTC).isoformat(), **extra,
    }


def uploaded_media_metadata(*, filename: str | None, size: int, content_type: str) -> dict:
    """上传替换旧媒体时重新建立快照，避免保留旧模型与提示词。"""
    return {
        "source": "upload", "filename": filename or "", "file_size": size,
        "content_type": content_type, "created_at": datetime.now(UTC).isoformat(),
    }


def current_media_metadata(params: dict | None) -> dict:
    """优先使用成功媒体快照；兼容旧数据，有证据才标注生成或上传。"""
    params = params if isinstance(params, dict) else {}
    snapshot = params.get("media_metadata")
    if isinstance(snapshot, dict):
        return deepcopy(snapshot)
    gen = params.get("generation") if isinstance(params.get("generation"), dict) else {}
    if gen.get("source") == "upload":
        return {"source": "upload"}
    options = params.get("videoOptions") if isinstance(params.get("videoOptions"), dict) else {}
    model = gen.get("model_id") or params.get("model_id") or options.get("model_id")
    if not model:
        return {"source": "unknown"}
    values = {**params, **options, **gen}
    return {
        "source": "generated", "model_id": model,
        "prompt": params.get("visualPrompt") or params.get("voicePrompt") or params.get("prompt") or "",
        "parameters": {key: deepcopy(values[key]) for key in (
            "aspect_ratio", "resolution", "size", "duration_sec", "image_style_id",
            "generate_audio", "speaker", "sampleText",
        ) if values.get(key) is not None},
        "created_at": gen.get("finished_at"),
    }


# ---------------------------------------------------------------------------
# K03-D: Costume ID, Product/Brand Identity & Asset License schema helpers
# ---------------------------------------------------------------------------
import hashlib
import json
import re
from typing import Mapping, Sequence

_HEX_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
_LOCKED_STATUSES = frozenset({"APPROVED", "LOCKED", "APPROVED_LOCKED"})

COSTUME_ALLOWED_FIELDS = frozenset({
    "costume_id", "character_id", "revision", "name", "material", "colors",
    "textures", "cut", "size", "accessories", "logo", "front_ref", "back_ref",
    "asset_ids", "cross_episode", "source_episodes", "updated_at", "updated_by",
    "provenance", "approval_status",
})
PRODUCT_ALLOWED_FIELDS = frozenset({
    "product_id", "name", "reference_images", "specs", "material", "size",
    "packaging", "logo", "product_costume_id", "locked_refs", "approval_status",
    "provenance", "updated_at", "updated_by",
})
BRAND_ALLOWED_FIELDS = frozenset({
    "brand_id", "name", "colors", "logo", "language", "marks",
    "locked_refs", "approval_status", "provenance", "updated_at", "updated_by",
})
LICENSE_ALLOWED_FIELDS = frozenset({
    "license_id", "source", "terms", "terms_ref", "commercial", "redistribute",
    "modification", "share_alike", "attribution", "restrictions",
    "provenance_chain", "authorization_status", "verified_by", "verified_at", "notes",
})
LICENSE_SOURCE_TYPES = frozenset({
    "user_supplied", "generated", "donor_code", "third_party", "public_domain", "unknown",
})
LICENSE_AUTH_STATUSES = frozenset({"confirmed", "pending", "unknown", "prohibited"})


class AssetMetadataError(ValueError):
    """Costume / Product / Brand / License 契約校驗失敗。"""

    def __init__(self, code: str, message: str, *, details: Any = None) -> None:
        self.code = code
        self.details = details
        super().__init__(f"{code}: {message}")


def _canonical_digest(value: Any) -> str:
    body = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(body.encode("utf-8")).hexdigest()


def validate_license_spec(data: Mapping[str, Any], *, require_verified: bool = False) -> dict[str, Any]:
    """驗證 `ASSET_LICENSE_SCHEMA`；缺授權或衝突旗標即拒絕。"""
    if not isinstance(data, Mapping):
        raise AssetMetadataError("LICENSE_SCHEMA_INVALID", "license must be a mapping")
    extra = set(data) - LICENSE_ALLOWED_FIELDS
    if extra:
        raise AssetMetadataError("LICENSE_SCHEMA_INVALID", f"unknown license fields: {sorted(extra)}")
    for req in ("license_id", "source", "terms", "commercial", "redistribute", "modification", "authorization_status"):
        if req not in data:
            raise AssetMetadataError("LICENSE_SCHEMA_INVALID", f"missing required license field: {req}")
    if not isinstance(data["license_id"], str) or not data["license_id"].strip():
        raise AssetMetadataError("LICENSE_SCHEMA_INVALID", "license_id must be a non-empty string")
    if not isinstance(data["terms"], str) or not data["terms"].strip():
        raise AssetMetadataError("LICENSE_SCHEMA_INVALID", "terms must be a non-empty string")
    src = data["source"]
    if not isinstance(src, Mapping) or src.get("type") not in LICENSE_SOURCE_TYPES or not str(src.get("name") or "").strip():
        raise AssetMetadataError("LICENSE_SCHEMA_INVALID", "source must include valid type and non-empty name")
    for flag in ("commercial", "redistribute", "modification"):
        if not isinstance(data[flag], bool):
            raise AssetMetadataError("LICENSE_SCHEMA_INVALID", f"{flag} must be a boolean")
    status = str(data["authorization_status"])
    if status not in LICENSE_AUTH_STATUSES:
        raise AssetMetadataError("LICENSE_SCHEMA_INVALID", f"invalid authorization_status: {status!r}")
    if status == "prohibited" and (data["commercial"] or data["redistribute"] or data["modification"]):
        raise AssetMetadataError("LICENSE_CONFLICT", "prohibited license cannot grant commercial/redistribute/modification")
    if require_verified and status != "confirmed":
        raise AssetMetadataError("LICENSE_UNVERIFIED", f"license authorization_status is {status!r}; confirmed required")
    return deepcopy(dict(data))


def validate_costume_spec(data: Mapping[str, Any]) -> dict[str, Any]:
    """驗證 Costume ID schema（嚴禁未知欄位、去重排序 asset_ids）。"""
    if not isinstance(data, Mapping):
        raise AssetMetadataError("COSTUME_SCHEMA_INVALID", "costume must be a mapping")
    extra = set(data) - COSTUME_ALLOWED_FIELDS
    if extra:
        raise AssetMetadataError("COSTUME_SCHEMA_INVALID", f"unknown costume fields: {sorted(extra)}")
    for req in ("costume_id", "character_id", "revision", "cross_episode", "updated_at", "updated_by"):
        if req not in data:
            raise AssetMetadataError("COSTUME_SCHEMA_INVALID", f"missing required costume field: {req}")
    if not isinstance(data["costume_id"], str) or not data["costume_id"].strip():
        raise AssetMetadataError("COSTUME_SCHEMA_INVALID", "costume_id must be non-empty string")
    if not isinstance(data["character_id"], str) or not data["character_id"].strip():
        raise AssetMetadataError("COSTUME_SCHEMA_INVALID", "character_id must be non-empty string")
    rev = data["revision"]
    if isinstance(rev, bool) or not isinstance(rev, int) or rev < 1:
        raise AssetMetadataError("COSTUME_SCHEMA_INVALID", "revision must be an int >= 1")
    if not isinstance(data["cross_episode"], bool):
        raise AssetMetadataError("COSTUME_SCHEMA_INVALID", "cross_episode must be a boolean")
    if data["cross_episode"] and not (isinstance(data.get("source_episodes"), list) and data["source_episodes"]):
        raise AssetMetadataError("COSTUME_SCHEMA_INVALID", "cross_episode=True requires non-empty source_episodes")
    if data.get("provenance") is not None:
        validate_license_spec(data["provenance"])

    out = deepcopy(dict(data))
    if isinstance(out.get("asset_ids"), list):
        out["asset_ids"] = sorted({str(a).strip() for a in out["asset_ids"] if str(a).strip()})
    return out


def compute_costume_digest(costume: Mapping[str, Any]) -> str:
    """計算 Costume 內容摘要（排除 updated_at / updated_by，避免紀錄時間變動污染 digest）。"""
    payload = {
        "costume_id": costume.get("costume_id"),
        "revision": costume.get("revision"),
        "material": costume.get("material"),
        "colors": costume.get("colors"),
        "textures": costume.get("textures"),
        "cut": costume.get("cut"),
        "size": costume.get("size"),
        "accessories": costume.get("accessories"),
        "logo": costume.get("logo"),
        "front_ref": costume.get("front_ref"),
        "back_ref": costume.get("back_ref"),
        "asset_ids": sorted(set(costume.get("asset_ids") or [])) if costume.get("asset_ids") is not None else None,
        "cross_episode": bool(costume.get("cross_episode", False)),
    }
    return _canonical_digest(payload)


def compute_costume_set_digest(costumes: Sequence[Mapping[str, Any]]) -> str:
    """計算角色全部 active costume 的集合摘要。"""
    return _canonical_digest(sorted(compute_costume_digest(c) for c in costumes))


def assert_costume_mutable(costume: Mapping[str, Any]) -> None:
    """已 APPROVED / LOCKED 之 Costume 不得覆寫。"""
    status = str(costume.get("approval_status") or "").strip().upper()
    if status in _LOCKED_STATUSES:
        raise AssetMetadataError(
            "COSTUME_LOCKED_OVERRIDE",
            f"costume {costume.get('costume_id')!r} is {status} and cannot be overwritten",
        )


def check_cross_episode_costume(existing: Mapping[str, Any], incoming: Mapping[str, Any]) -> None:
    """跨集重用須指向相同 costume_id@revision，不得自動升降版本。"""
    if existing.get("costume_id") != incoming.get("costume_id"):
        return
    if not existing.get("cross_episode") or not incoming.get("cross_episode"):
        raise AssetMetadataError("COSTUME_CROSS_EPISODE_CONFLICT", "costume is not enabled for cross_episode reuse")
    if int(existing["revision"]) != int(incoming["revision"]):
        raise AssetMetadataError(
            "COSTUME_CROSS_EPISODE_CONFLICT",
            f"costume {existing['costume_id']!r} revision conflict: {existing['revision']} vs {incoming['revision']}",
        )


def validate_product_spec(data: Mapping[str, Any]) -> dict[str, Any]:
    """驗證 Product Identity schema。"""
    if not isinstance(data, Mapping):
        raise AssetMetadataError("PRODUCT_SCHEMA_INVALID", "product must be a mapping")
    extra = set(data) - PRODUCT_ALLOWED_FIELDS
    if extra:
        raise AssetMetadataError("PRODUCT_SCHEMA_INVALID", f"unknown product fields: {sorted(extra)}")
    if not isinstance(data.get("product_id"), str) or not data["product_id"].strip():
        raise AssetMetadataError("PRODUCT_SCHEMA_INVALID", "product_id must be a non-empty string")
    if data.get("provenance") is not None:
        validate_license_spec(data["provenance"])
    return deepcopy(dict(data))


def validate_brand_spec(data: Mapping[str, Any]) -> dict[str, Any]:
    """驗證 Brand Identity schema（固定 Hex 品牌色）。"""
    if not isinstance(data, Mapping):
        raise AssetMetadataError("BRAND_SCHEMA_INVALID", "brand must be a mapping")
    extra = set(data) - BRAND_ALLOWED_FIELDS
    if extra:
        raise AssetMetadataError("BRAND_SCHEMA_INVALID", f"unknown brand fields: {sorted(extra)}")
    if not isinstance(data.get("brand_id"), str) or not data["brand_id"].strip():
        raise AssetMetadataError("BRAND_SCHEMA_INVALID", "brand_id must be a non-empty string")
    colors = data.get("colors")
    if colors is not None:
        if not isinstance(colors, list) or not all(isinstance(c, str) and _HEX_COLOR_RE.fullmatch(c) for c in colors):
            raise AssetMetadataError("BRAND_SCHEMA_INVALID", "brand colors must be a list of #RRGGBB hex strings")
    if data.get("provenance") is not None:
        validate_license_spec(data["provenance"])
    return deepcopy(dict(data))


def assert_brand_or_product_mutable(record: Mapping[str, Any], *, changes: Mapping[str, Any] | None = None) -> None:
    """Product / Brand 鎖定後不得覆寫 locked_refs 或品牌色。"""
    status = str(record.get("approval_status") or "").strip().upper()
    if status in {"LOCKED", "APPROVED_LOCKED"}:
        raise AssetMetadataError(
            "BRAND_LOCKED_OVERRIDE",
            f"brand/product {record.get('brand_id') or record.get('product_id')!r} is locked",
        )
    if changes and ("locked_refs" in changes or "colors" in changes) and record.get("locked_refs"):
        raise AssetMetadataError("BRAND_LOCKED_OVERRIDE", "locked_refs or brand colors cannot be overwritten")
