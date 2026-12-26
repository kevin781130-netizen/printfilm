"""K03-D｜統一 13 類資產收斂層（AssetRegistry）：register / verify / resolve / pin / release_pin / list / snapshot。

設計原則：
- 收斂層（不改既有 DB／檔案存儲），純 Python＋hashlib，零第三方依賴。
- 強制「引用資產不得被新生成覆寫」：不同 digest 覆寫 pinned (asset_id, version) → `ASSET_PINNED_OVERRIDE`；
  新增不同版本不破壞既有 pin。
- 整合 `ASSET_LICENSE_SCHEMA` 校驗：未確認授權 → `LICENSE_UNVERIFIED`、衝突旗標 → `LICENSE_CONFLICT`。
"""
from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Mapping

from app.services.drama.asset_metadata import AssetMetadataError, validate_license_spec

ASSET_TYPES: tuple[str, ...] = (
    "character_ref",
    "costume_ref",
    "product_ref",
    "previs",
    "storyboard",
    "frame_first",
    "frame_video",
    "audio",
    "voice",
    "texture",
    "logo_brand",
    "reference_style",
    "doc_metadata",
)
_ASSET_TYPE_SET = frozenset(ASSET_TYPES)


class AssetRegistryError(ValueError):
    """統一資產登錄／驗證／Pin 錯誤；`code` 為穩定拒絕碼。"""

    def __init__(self, code: str, message: str, *, details: Any = None) -> None:
        self.code = code
        self.details = details
        super().__init__(f"{code}: {message}")


def _canonical_digest(value: Any) -> str:
    body = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(body.encode("utf-8")).hexdigest()


def _stream_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


class AssetRegistry:
    """13 類資產統一收斂層（記憶體索引；不含圖片 bytes）。"""

    def __init__(self) -> None:
        self._assets: dict[tuple[str, int], dict[str, Any]] = {}
        self._pins: dict[tuple[str, int], dict[str, Any]] = {}

    def register(self, record: Mapping[str, Any], *, require_verified_license: bool = False) -> dict[str, Any]:
        if not isinstance(record, Mapping):
            raise AssetRegistryError("ASSET_INVALID", "asset record must be a mapping")
        asset_type = str(record.get("type") or "").strip()
        if asset_type not in _ASSET_TYPE_SET:
            raise AssetRegistryError("ASSET_TYPE_UNKNOWN", f"unknown asset type: {asset_type!r}")
        asset_id = str(record.get("asset_id") or "").strip()
        if not asset_id:
            raise AssetRegistryError("ASSET_INVALID", "asset_id is required")
        project_id = record.get("project_id")
        if project_id is None or (isinstance(project_id, str) and not project_id.strip()):
            raise AssetRegistryError("ASSET_INVALID", "project_id is required")
        version = record.get("version", 1)
        if isinstance(version, bool) or not isinstance(version, int) or version < 1:
            raise AssetRegistryError("ASSET_INVALID", "version must be an int >= 1")
        digest = str(record.get("digest") or "").strip().lower()
        if not digest:
            raise AssetRegistryError("ASSET_INVALID", "digest is required")
        media_ref = str(record.get("media_ref") or "").strip()
        if not media_ref:
            raise AssetRegistryError("ASSET_INVALID", "media_ref is required")

        provenance = record.get("provenance")
        if provenance is not None:
            try:
                provenance = validate_license_spec(provenance, require_verified=require_verified_license)
            except AssetMetadataError as exc:
                raise AssetRegistryError(exc.code, str(exc), details=exc.details) from exc
        elif require_verified_license:
            raise AssetRegistryError("LICENSE_UNVERIFIED", f"asset {asset_id!r} missing verified provenance/license")

        key = (asset_id, version)
        existing = self._assets.get(key)
        pin = self._pins.get(key)
        if pin is not None:
            if pin["digest"] == digest:
                return deepcopy(existing) if existing is not None else deepcopy(pin)
            raise AssetRegistryError(
                "ASSET_PINNED_OVERRIDE",
                f"pinned asset {asset_id}@{version} cannot be overwritten with different digest",
                details={"asset_id": asset_id, "version": version, "holder": pin["holder"]},
            )
        if existing is not None:
            if existing["digest"] == digest:
                return deepcopy(existing)
            raise AssetRegistryError(
                "ASSET_CONFLICT",
                f"asset {asset_id}@{version} already registered with different digest",
                details={"asset_id": asset_id, "version": version},
            )

        stored = {
            "asset_id": asset_id,
            "project_id": project_id,
            "type": asset_type,
            "version": version,
            "digest": digest,
            "media_ref": media_ref,
            "kind": str(record.get("kind") or "file"),
            "source": str(record.get("source") or ""),
            "provenance": provenance,
            "created_at": str(record.get("created_at") or datetime.now(UTC).isoformat()),
        }
        self._assets[key] = stored
        return deepcopy(stored)

    def verify(
        self,
        asset_id: str,
        version: int,
        *,
        data_bytes: bytes | None = None,
        file_path: str | Path | None = None,
    ) -> dict[str, Any]:
        rec = self._assets.get((asset_id, int(version)))
        if rec is None:
            raise AssetRegistryError("ASSET_MISSING", f"asset {asset_id}@{version} not found")
        if data_bytes is not None:
            actual = hashlib.sha256(data_bytes).hexdigest()
        else:
            p = Path(file_path if file_path is not None else rec["media_ref"])
            if not p.is_file():
                raise AssetRegistryError("ASSET_MISSING", f"asset file missing: {p}")
            actual = _stream_sha256(p)
        expected = rec["digest"].removeprefix("sha256:")
        if actual != expected:
            raise AssetRegistryError(
                "ASSET_DIGEST_MISMATCH",
                f"asset {asset_id}@{version} digest mismatch",
                details={"expected": expected, "actual": actual},
            )
        return deepcopy(rec)

    def resolve(self, asset_id: str, version: int) -> dict[str, Any]:
        rec = self._assets.get((asset_id, int(version)))
        if rec is None:
            raise AssetRegistryError("REFERENCE_ASSET_INVALID", f"asset {asset_id}@{version} not registered")
        return {
            "asset_id": rec["asset_id"],
            "version": rec["version"],
            "digest": rec["digest"],
            "media_ref": rec["media_ref"],
            "type": rec["type"],
            "pinned": (asset_id, int(version)) in self._pins,
        }

    def pin(self, asset_id: str, version: int, *, holder: str, scope: str = "shot") -> dict[str, Any]:
        key = (asset_id, int(version))
        rec = self._assets.get(key)
        if rec is None:
            raise AssetRegistryError("ASSET_MISSING", f"cannot pin unregistered asset {asset_id}@{version}")
        clean_holder = str(holder or "").strip()
        if not clean_holder:
            raise AssetRegistryError("ASSET_INVALID", "pin holder is required")
        existing = self._pins.get(key)
        if existing is not None:
            if existing["holder"] == clean_holder and existing["digest"] == rec["digest"]:
                return deepcopy(existing)
            raise AssetRegistryError(
                "ASSET_PIN_CONFLICT",
                f"asset {asset_id}@{version} already pinned by {existing['holder']!r}",
            )
        pin_rec = {
            "asset_id": asset_id,
            "version": int(version),
            "digest": rec["digest"],
            "holder": clean_holder,
            "scope": str(scope or "shot"),
            "created_at": datetime.now(UTC).isoformat(),
        }
        self._pins[key] = pin_rec
        return deepcopy(pin_rec)

    def release_pin(self, asset_id: str, version: int, *, holder: str) -> dict[str, Any]:
        key = (asset_id, int(version))
        existing = self._pins.get(key)
        if existing is None:
            raise AssetRegistryError("ASSET_MISSING", f"no pin found for {asset_id}@{version}")
        if existing["holder"] != str(holder or "").strip():
            raise AssetRegistryError("PIN_FORBIDDEN", f"pin for {asset_id}@{version} is owned by {existing['holder']!r}")
        return deepcopy(self._pins.pop(key))

    def list(self, project_id: int | str, *, asset_type: str | None = None) -> list[dict[str, Any]]:
        if asset_type is not None and asset_type not in _ASSET_TYPE_SET:
            raise AssetRegistryError("ASSET_TYPE_UNKNOWN", f"unknown asset type: {asset_type!r}")
        out = [
            deepcopy(rec)
            for _, rec in sorted(self._assets.items())
            if rec["project_id"] == project_id and (asset_type is None or rec["type"] == asset_type)
        ]
        return out

    def snapshot(self, project_id: int | str) -> dict[str, Any]:
        assets = self.list(project_id)
        asset_keys = {(a["asset_id"], a["version"]) for a in assets}
        pins = [deepcopy(p) for k, p in sorted(self._pins.items()) if k in asset_keys]
        body = {
            "project_id": project_id,
            "assets": [{k: v for k, v in a.items() if k != "created_at"} for a in assets],
            "pins": [{k: v for k, v in p.items() if k != "created_at"} for p in pins],
        }
        return {
            "project_id": project_id,
            "assets": assets,
            "pins": pins,
            "snapshot_digest": _canonical_digest(body),
        }


__all__ = ["ASSET_TYPES", "AssetRegistry", "AssetRegistryError"]
