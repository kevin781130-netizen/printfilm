"""K04-C｜3D 資產安全匯入驗證器、K03 AssetRegistry 銜接與 Blender 交換契約。

設計原則：
- 純 Python 標準庫＋`hashlib`，零新第三方依賴。
- 唯讀消費 K03-D `AssetRegistry` 公開介面（不修改 `asset_registry.py`），確保引用中之 3D 資產被覆寫時觸發 `ASSET_PINNED_OVERRIDE`。
- 純資料交換契約（`filmprint.blender_exchange.v1`）：絕不啟動 Blender 執行檔或觸發 GPU；`live_gpu_gated` 未帶核准令牌一律拒絕 `BLENDER_LIVE_GATED`。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import struct
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from app.services.asset_registry import AssetRegistry

SUPPORTED_3D_EXTENSIONS: tuple[str, ...] = (".glb", ".gltf", ".fbx", ".obj")
_SUPPORTED_3D_EXT_SET = frozenset(SUPPORTED_3D_EXTENSIONS)
DEFAULT_MAX_ASSET_BYTES: int = 256 * 1024 * 1024  # 256 MiB
EXCHANGE_SCHEMA_VERSION: str = "filmprint.blender_exchange.v1"
VALID_EXCHANGE_MODES: tuple[str, ...] = ("dry_run", "live_gpu_gated")
_VALID_EXCHANGE_MODE_SET = frozenset(VALID_EXCHANGE_MODES)

_GLB_MAGIC = b"glTF"
_FBX_BINARY_MAGIC = b"Kaydara FBX Binary  \x00"


class Scene3DExchangeError(ValueError):
    """3D 安全匯入驗證與 Blender 交換契約錯誤；`code` 為穩定拒絕碼。"""

    def __init__(self, code: str, message: str, *, details: Any = None) -> None:
        self.code = code
        self.details = details
        super().__init__(f"{code}: {message}")


def _canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _canonical_digest(value: Any) -> str:
    return "sha256:" + hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _validate_safe_path(file_path: str | os.PathLike[str], allowed_root: str | os.PathLike[str]) -> Path:
    raw = os.fspath(file_path)
    if not isinstance(raw, str) or not raw.strip():
        raise Scene3DExchangeError("UNSAFE_ASSET_PATH", "asset path is empty")
    if "\x00" in raw:
        raise Scene3DExchangeError("UNSAFE_ASSET_PATH", "asset path contains NUL byte")
    if raw.startswith("\\\\") or raw.startswith("//"):
        raise Scene3DExchangeError("UNSAFE_ASSET_PATH", "UNC network paths are forbidden")

    normalized_parts = raw.replace("\\", "/").split("/")
    if ".." in normalized_parts:
        raise Scene3DExchangeError("UNSAFE_ASSET_PATH", "path traversal ('..') is forbidden")

    root_raw = os.fspath(allowed_root)
    if not isinstance(root_raw, str) or not root_raw.strip() or "\x00" in root_raw:
        raise Scene3DExchangeError("UNSAFE_ASSET_PATH", "allowed_root is invalid")
    root_path = Path(root_raw).resolve(strict=False)

    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = root_path / candidate

    # 逐層檢查符號連結（防止 symlink 逃出白名單根）
    probe = candidate
    for _ in range(64):
        if probe.is_symlink():
            raise Scene3DExchangeError("UNSAFE_ASSET_PATH", "symlink paths are forbidden")
        if probe == root_path or probe.parent == probe:
            break
        probe = probe.parent

    resolved = candidate.resolve(strict=False)
    try:
        resolved.relative_to(root_path)
    except ValueError as exc:
        raise Scene3DExchangeError(
            "UNSAFE_ASSET_PATH",
            "asset path escapes allowed_root",
            details={"allowed_root": str(root_path)},
        ) from exc
    return resolved


def _validate_header(path: Path, ext: str, size_bytes: int) -> None:
    if size_bytes <= 0:
        raise Scene3DExchangeError("ASSET_CORRUPT_HEADER", f"{ext} file is empty")

    if ext == ".glb":
        if size_bytes < 12:
            raise Scene3DExchangeError("ASSET_CORRUPT_HEADER", "GLB file shorter than 12-byte header")
        with path.open("rb") as fh:
            header = fh.read(12)
        magic, version, declared_len = struct.unpack("<4sII", header)
        if magic != _GLB_MAGIC or version < 1 or declared_len < 12:
            raise Scene3DExchangeError(
                "ASSET_CORRUPT_HEADER",
                "invalid GLB header magic or version",
                details={"magic": repr(magic), "version": version, "declared_len": declared_len},
            )
        return

    if ext == ".gltf":
        try:
            raw_text = path.read_text(encoding="utf-8")
            doc = json.loads(raw_text)
        except (UnicodeDecodeError, ValueError) as exc:
            raise Scene3DExchangeError("ASSET_CORRUPT_HEADER", "GLTF is not valid UTF-8 JSON") from exc
        if not isinstance(doc, dict) or not isinstance(doc.get("asset"), dict):
            raise Scene3DExchangeError("ASSET_CORRUPT_HEADER", "GLTF JSON missing required 'asset' object")
        return

    if ext == ".fbx":
        with path.open("rb") as fh:
            head = fh.read(64)
        if head.startswith(_FBX_BINARY_MAGIC):
            return
        try:
            head_text = head.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise Scene3DExchangeError("ASSET_CORRUPT_HEADER", "invalid FBX binary/ASCII header") from exc
        if "FBX" not in head_text:
            raise Scene3DExchangeError("ASSET_CORRUPT_HEADER", "invalid FBX ASCII header")
        return

    if ext == ".obj":
        with path.open("rb") as fh:
            sample = fh.read(4096)
        if b"\x00" in sample:
            raise Scene3DExchangeError("ASSET_CORRUPT_HEADER", "OBJ file contains binary NUL byte")
        try:
            sample.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise Scene3DExchangeError("ASSET_CORRUPT_HEADER", "OBJ file is not valid UTF-8 text") from exc


def _compute_file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def validate_3d_asset_file(
    file_path: str | os.PathLike[str],
    *,
    allowed_root: str | os.PathLike[str],
    max_bytes: int = DEFAULT_MAX_ASSET_BYTES,
) -> dict[str, Any]:
    """驗證 3D 資產路徑、副檔名白名單、檔案大小上限、標頭魔數並計算 SHA-256。"""
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes <= 0:
        raise Scene3DExchangeError("ASSET_INVALID_LIMIT", "max_bytes must be a positive integer")

    resolved = _validate_safe_path(file_path, allowed_root)
    ext = resolved.suffix.lower()
    if ext not in _SUPPORTED_3D_EXT_SET:
        raise Scene3DExchangeError(
            "UNSUPPORTED_3D_FORMAT",
            f"unsupported 3D format: {ext or '<none>'}",
            details={"supported": list(SUPPORTED_3D_EXTENSIONS)},
        )

    if not resolved.is_file():
        raise Scene3DExchangeError("ASSET_NOT_FOUND", f"3D asset file not found: {resolved.name}")

    size_bytes = resolved.stat().st_size
    if size_bytes > max_bytes:
        raise Scene3DExchangeError(
            "ASSET_TOO_LARGE",
            f"3D asset exceeds size limit ({size_bytes} > {max_bytes} bytes)",
            details={"size_bytes": size_bytes, "max_bytes": max_bytes},
        )

    _validate_header(resolved, ext, size_bytes)
    sha256_hex = _compute_file_sha256(resolved)
    return {
        "path": str(resolved),
        "extension": ext,
        "size_bytes": size_bytes,
        "sha256": sha256_hex,
    }


def import_and_pin_3d_asset(
    registry: AssetRegistry,
    *,
    asset_id: str,
    project_id: int | str,
    file_path: str | os.PathLike[str],
    allowed_root: str | os.PathLike[str],
    holder: str,
    version: int = 1,
    asset_type: str = "previs",
    scope: str = "scene",
    max_bytes: int = DEFAULT_MAX_ASSET_BYTES,
    provenance: Mapping[str, Any] | None = None,
    require_verified_license: bool = False,
) -> dict[str, Any]:
    """安全驗證 3D 資產後，經由 K03 `AssetRegistry` 註冊並 pin（覆寫已 pin 資產觸發 `ASSET_PINNED_OVERRIDE`）。"""
    validation = validate_3d_asset_file(file_path, allowed_root=allowed_root, max_bytes=max_bytes)
    record: dict[str, Any] = {
        "asset_id": asset_id,
        "project_id": project_id,
        "type": asset_type,
        "version": version,
        "digest": validation["sha256"],
        "media_ref": validation["path"],
        "kind": "3d_asset",
        "source": f"scene3d_exchange:{validation['extension'].lstrip('.')}",
    }
    if provenance is not None:
        record["provenance"] = dict(provenance)

    asset_rec = registry.register(record, require_verified_license=require_verified_license)
    pin_rec = registry.pin(asset_id, version, holder=holder, scope=scope)
    return {
        "asset": asset_rec,
        "pin": pin_rec,
        "validation": validation,
    }


@dataclass(frozen=True)
class BlenderExchangeManifest:
    """純資料 Blender 交換請求契約（`filmprint.blender_exchange.v1`），不啟動任何實機程序。"""

    schema_version: str
    project_id: str | int
    scene_id: str
    stage_digest: str
    assets: tuple[dict[str, Any], ...]
    cameras: tuple[dict[str, Any], ...]
    lights: tuple[dict[str, Any], ...]
    mode: str
    manifest_digest: str
    approval_digest: str | None = None

    def _payload_without_digest(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "schema_version": self.schema_version,
            "project_id": self.project_id,
            "scene_id": self.scene_id,
            "stage_digest": self.stage_digest,
            "assets": list(deepcopy(self.assets)),
            "cameras": list(deepcopy(self.cameras)),
            "lights": list(deepcopy(self.lights)),
            "mode": self.mode,
        }
        if self.approval_digest is not None:
            payload["approval_digest"] = self.approval_digest
        return payload

    def to_dict(self) -> dict[str, Any]:
        out = self._payload_without_digest()
        out["manifest_digest"] = self.manifest_digest
        return out

    def to_canonical_json(self) -> str:
        return _canonical_json(self.to_dict())


def build_blender_exchange_manifest(
    *,
    project_id: str | int,
    scene_id: str,
    stage_digest: str,
    assets: Sequence[Mapping[str, Any]],
    cameras: Sequence[Mapping[str, Any]],
    lights: Sequence[Mapping[str, Any]],
    mode: str = "dry_run",
    approval_token: str | None = None,
) -> BlenderExchangeManifest:
    """建立確定性 Blender 交換清單；`live_gpu_gated` 未帶明確核准令牌一律拒止 `BLENDER_LIVE_GATED`。"""
    clean_scene = str(scene_id or "").strip()
    clean_stage_digest = str(stage_digest or "").strip()
    clean_mode = str(mode or "").strip()
    if project_id is None or (isinstance(project_id, str) and not project_id.strip()):
        raise Scene3DExchangeError("EXCHANGE_INVALID", "project_id is required")
    if not clean_scene:
        raise Scene3DExchangeError("EXCHANGE_INVALID", "scene_id is required")
    if not clean_stage_digest:
        raise Scene3DExchangeError("EXCHANGE_INVALID", "stage_digest is required")
    if clean_mode not in _VALID_EXCHANGE_MODE_SET:
        raise Scene3DExchangeError(
            "INVALID_EXCHANGE_MODE",
            f"mode must be one of {VALID_EXCHANGE_MODES}, got {clean_mode!r}",
        )

    approval_digest: str | None = None
    if clean_mode == "live_gpu_gated":
        clean_token = str(approval_token or "").strip()
        if not clean_token:
            raise Scene3DExchangeError(
                "BLENDER_LIVE_GATED",
                "live_gpu_gated mode requires explicit approval_token; real Blender/GPU execution is gated",
            )
        approval_digest = "sha256:" + hashlib.sha256(clean_token.encode("utf-8")).hexdigest()

    norm_assets = tuple(deepcopy(dict(a)) for a in assets)
    norm_cameras = tuple(deepcopy(dict(c)) for c in cameras)
    norm_lights = tuple(deepcopy(dict(l)) for l in lights)

    body: dict[str, Any] = {
        "schema_version": EXCHANGE_SCHEMA_VERSION,
        "project_id": project_id,
        "scene_id": clean_scene,
        "stage_digest": clean_stage_digest,
        "assets": list(norm_assets),
        "cameras": list(norm_cameras),
        "lights": list(norm_lights),
        "mode": clean_mode,
    }
    if approval_digest is not None:
        body["approval_digest"] = approval_digest
    digest = _canonical_digest(body)

    return BlenderExchangeManifest(
        schema_version=EXCHANGE_SCHEMA_VERSION,
        project_id=project_id,
        scene_id=clean_scene,
        stage_digest=clean_stage_digest,
        assets=norm_assets,
        cameras=norm_cameras,
        lights=norm_lights,
        mode=clean_mode,
        manifest_digest=digest,
        approval_digest=approval_digest,
    )


def verify_blender_exchange_manifest(manifest: Mapping[str, Any]) -> bool:
    """驗證 Blender 交換清單的 schema_version、mode 閘門與確定性 manifest_digest。"""
    if not isinstance(manifest, Mapping):
        return False
    if manifest.get("schema_version") != EXCHANGE_SCHEMA_VERSION:
        return False
    mode = manifest.get("mode")
    if mode not in _VALID_EXCHANGE_MODE_SET:
        return False
    if mode == "live_gpu_gated" and not str(manifest.get("approval_digest") or "").startswith("sha256:"):
        return False
    claimed = manifest.get("manifest_digest")
    if not isinstance(claimed, str) or not claimed.startswith("sha256:"):
        return False
    body = {k: v for k, v in manifest.items() if k != "manifest_digest"}
    expected = _canonical_digest(body)
    return hmac.compare_digest(claimed, expected)


__all__ = [
    "BlenderExchangeManifest",
    "DEFAULT_MAX_ASSET_BYTES",
    "EXCHANGE_SCHEMA_VERSION",
    "SUPPORTED_3D_EXTENSIONS",
    "Scene3DExchangeError",
    "VALID_EXCHANGE_MODES",
    "build_blender_exchange_manifest",
    "import_and_pin_3d_asset",
    "validate_3d_asset_file",
    "verify_blender_exchange_manifest",
]
