"""KNIFE-11 專案封裝匯出／匯入核心模組（潔淨室獨立實作，僅用標準庫）。

封裝格式（ZIP）：
    manifest.json        標準 manifest（schema_version / exported_at /
                         project_meta / assets[] / checksum）
    <asset 相對路徑>...   原始資產檔案（路徑經嚴格驗證）

安全契約：
- 匯出強制去敏：剝離任何 API Key、token、密碼、資料庫連線字串與
  過期／簽名暫時 URL，絕不寫入封裝檔。
- 匯入嚴格驗證 schema_version、必要欄位、SHA256、單檔／總大小上限；
  拒絕絕對路徑、`..`、反斜線、symlink 與任何越界路徑（Zip Slip）。
- 匯入不覆寫任何既有檔案（預检全部目標後才寫入，衝突即整批拒絕）；
  跨機匯入以 new_project_id 重映射 project_meta 與 `p<id>` 路徑片段。
"""
from __future__ import annotations

import copy
import hashlib
import json
import mimetypes
import re
import zipfile
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any, Mapping
from urllib.parse import parse_qsl, urlsplit

BUNDLE_SCHEMA_VERSION = 1
SUPPORTED_SCHEMA_VERSIONS = frozenset({BUNDLE_SCHEMA_VERSION})
MANIFEST_NAME = "manifest.json"

DEFAULT_MAX_FILES = 4096
DEFAULT_MAX_FILE_BYTES = 512 * 1024 * 1024
DEFAULT_MAX_TOTAL_BYTES = 2 * 1024 * 1024 * 1024

_CHUNK = 1024 * 1024
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_DRIVE_RE = re.compile(r"^[A-Za-z]:")

# 敏感鍵名（大小寫不敏感，值無論何種型別一律整鍵剝離）。
_SENSITIVE_KEY_RE = re.compile(
    r"(api[_-]?key|apikey|secret|token|password|passwd|pwd|credential|authorization|"
    r"database[_-]?url|db[_-]?url|connection[_-]?string|conn[_-]?str|private[_-]?key|"
    r"access[_-]?key|session[_-]?key|signing[_-]?key|refresh[_-]?token|client[_-]?secret)",
    re.IGNORECASE,
)
# 暫時／簽名 URL 的查詢參數鍵名。
_SIGNED_QUERY_KEYS = frozenset(
    {
        "sig", "signature", "token", "access_token", "auth", "expires", "expiry",
        "x-amz-signature", "x-amz-credential", "x-amz-security-token", "awsaccesskeyid",
        "security-token", "key-pair-id", "policy", "mac", "hmac",
    }
)


class ProjectBundleError(ValueError):
    """封裝驗證／匯入失敗（code 為穩定機器碼）。"""

    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(f"{code}: {message}")


# ---------------------------------------------------------------------------
# 路徑安全
# ---------------------------------------------------------------------------


def _validate_relative_path(raw: Any, *, what: str = "path") -> str:
    """驗證並回傳安全的 POSIX 相對路徑；任何穿越／絕對／symlink 風險一律拒絕。"""
    if not isinstance(raw, str) or not raw.strip():
        raise ProjectBundleError("INVALID_PATH", f"{what} must be a non-empty relative path")
    name = raw.strip()
    if "\\" in name:
        raise ProjectBundleError("PATH_TRAVERSAL", f"{what} contains backslash: {raw!r}")
    if name.startswith(("/", "~")) or _DRIVE_RE.match(name):
        raise ProjectBundleError("PATH_TRAVERSAL", f"{what} is absolute: {raw!r}")
    parts = PurePosixPath(name).parts
    if not parts or any(part in {"", ".", ".."} for part in parts):
        raise ProjectBundleError("PATH_TRAVERSAL", f"{what} escapes the bundle root: {raw!r}")
    if PurePosixPath(name).is_absolute():
        raise ProjectBundleError("PATH_TRAVERSAL", f"{what} is absolute: {raw!r}")
    return name


def _confined_target(root: Path, rel_path: str) -> Path:
    """把相對路徑解析到 root 內並確認不越界（解析後再驗，涵蓋 symlink 中間層）。"""
    root_resolved = root.resolve()
    target = (root_resolved / rel_path).resolve()
    if target != root_resolved and root_resolved not in target.parents:
        raise ProjectBundleError("PATH_TRAVERSAL", f"path escapes destination: {rel_path!r}")
    return target


# ---------------------------------------------------------------------------
# 去敏
# ---------------------------------------------------------------------------


def _is_signed_or_temporary_url(value: str) -> bool:
    """http(s) URL 若帶 userinfo 或簽名／過期查詢參數，視為暫時 URL（不得入包）。"""
    try:
        parsed = urlsplit(value)
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return False
    if "@" in parsed.netloc:  # user:password@host 內嵌憑證
        return True
    for key, _val in parse_qsl(parsed.query, keep_blank_values=True):
        lowered = key.lower()
        if lowered in _SIGNED_QUERY_KEYS or "signature" in lowered or "token" in lowered or "expire" in lowered:
            return True
    return False


def sanitize_project_meta(value: Any) -> Any:
    """遞迴剝離敏感鍵與簽名暫時 URL，回傳深拷貝（不修改輸入）。"""
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            if isinstance(key, str) and _SENSITIVE_KEY_RE.search(key):
                continue
            cleaned[key] = sanitize_project_meta(item)
        return cleaned
    if isinstance(value, list):
        return [sanitize_project_meta(item) for item in value]
    if isinstance(value, tuple):
        return [sanitize_project_meta(item) for item in value]
    if isinstance(value, str) and _is_signed_or_temporary_url(value.strip()):
        raise ProjectBundleError(
            "SANITIZATION_FAILED",
            "temporarily signed URL must be stripped by the caller before export",
        )
    return copy.deepcopy(value)


def _strip_signed_urls(value: Any) -> Any:
    """剝離簽名 URL 的值（key 保留、值清除），供匯出強制去敏使用。"""
    if isinstance(value, dict):
        return {k: _strip_signed_urls(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_strip_signed_urls(v) for v in value]
    if isinstance(value, str) and _is_signed_or_temporary_url(value.strip()):
        return None
    return value


def sanitize_for_export(value: Any) -> Any:
    """匯出專用：先剝離簽名暫時 URL，再剝離敏感鍵（文件中的 media_url 簽名值變 None）。"""
    return sanitize_project_meta(_strip_signed_urls(copy.deepcopy(value)))


def _find_sensitive_leaks(value: Any, where: str = "project_meta") -> str | None:
    """回傳第一處敏感殘留的位置描述；無殘留回 None（匯入驗證用）。"""
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str) and _SENSITIVE_KEY_RE.search(key):
                return f"{where}.{key}"
            found = _find_sensitive_leaks(item, f"{where}.{key}")
            if found:
                return found
        return None
    if isinstance(value, list):
        for idx, item in enumerate(value):
            found = _find_sensitive_leaks(item, f"{where}[{idx}]")
            if found:
                return found
        return None
    if isinstance(value, str) and _is_signed_or_temporary_url(value.strip()):
        return f"{where} (signed/temporary URL)"
    return None


# ---------------------------------------------------------------------------
# Manifest
# ---------------------------------------------------------------------------


def _manifest_checksum(manifest_without_checksum: Mapping[str, Any]) -> str:
    canonical = json.dumps(
        dict(manifest_without_checksum), sort_keys=True, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _parse_iso(value: Any) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ProjectBundleError("INVALID_MANIFEST", "exported_at must be an ISO-8601 string")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ProjectBundleError("INVALID_MANIFEST", f"exported_at is not ISO-8601: {value!r}") from None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _hash_zip_entry(zf: zipfile.ZipFile, info: zipfile.ZipInfo, *, max_bytes: int) -> tuple[str, int]:
    """串流讀取 zip 條目並計算 SHA256 與實際大小（超過上限即中止，防 zip bomb）。"""
    digest = hashlib.sha256()
    total = 0
    with zf.open(info, "r") as fh:
        while True:
            chunk = fh.read(_CHUNK)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise ProjectBundleError("FILE_TOO_LARGE", f"asset exceeds size limit: {info.filename!r}")
            digest.update(chunk)
    return digest.hexdigest(), total


# ---------------------------------------------------------------------------
# 匯出
# ---------------------------------------------------------------------------


def export_project_bundle(
    *,
    project_meta: Mapping[str, Any],
    files: Mapping[str, Path | bytes],
    out_path: Path | str,
    max_files: int = DEFAULT_MAX_FILES,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
) -> dict[str, Any]:
    """匯出專案封裝 ZIP 並回傳 manifest（已去敏，checksum 驗證通過）。

    files：key 為封包內相對路徑，value 為來源檔案路徑或原始 bytes。
    """
    if not isinstance(project_meta, Mapping):
        raise ProjectBundleError("INVALID_MANIFEST", "project_meta must be an object")
    if len(files) > max_files:
        raise ProjectBundleError("TOO_MANY_FILES", f"asset count {len(files)} exceeds limit {max_files}")

    cleaned_meta = sanitize_for_export(dict(project_meta))

    assets: list[dict[str, Any]] = []
    payloads: dict[str, bytes] = {}
    total = 0
    for raw_path in sorted(files.keys()):
        rel = _validate_relative_path(raw_path, what="asset path")
        if rel == MANIFEST_NAME:
            raise ProjectBundleError("INVALID_PATH", "asset path collides with manifest.json")
        if rel in payloads:
            raise ProjectBundleError("DUPLICATE_ASSET", f"duplicate asset path: {rel!r}")
        source = files[raw_path]
        if isinstance(source, (bytes, bytearray)):
            data = bytes(source)
        elif isinstance(source, Path):
            if source.is_symlink():
                raise ProjectBundleError("PATH_TRAVERSAL", f"asset source is a symlink: {source}")
            if not source.is_file():
                raise ProjectBundleError("ASSET_NOT_FOUND", f"asset source is not a file: {source}")
            data = source.read_bytes()
        else:
            raise ProjectBundleError("INVALID_ASSET", f"asset {rel!r} source must be Path or bytes")
        if len(data) > max_file_bytes:
            raise ProjectBundleError("FILE_TOO_LARGE", f"asset {rel!r} exceeds single-file limit")
        total += len(data)
        if total > max_total_bytes:
            raise ProjectBundleError("BUNDLE_TOO_LARGE", "bundle exceeds total size limit")
        payloads[rel] = data
        assets.append(
            {
                "path": rel,
                "sha256": _sha256_bytes(data),
                "size_bytes": len(data),
                "media_type": mimetypes.guess_type(rel)[0] or "application/octet-stream",
            }
        )

    manifest: dict[str, Any] = {
        "schema_version": BUNDLE_SCHEMA_VERSION,
        "exported_at": _now_iso(),
        "project_meta": cleaned_meta,
        "assets": assets,
    }
    manifest["checksum"] = _manifest_checksum(manifest)

    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    manifest_bytes = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        info = zipfile.ZipInfo(MANIFEST_NAME, date_time=(1980, 1, 1, 0, 0, 0))
        info.compress_type = zipfile.ZIP_DEFLATED
        info.external_attr = 0o644 << 16
        zf.writestr(info, manifest_bytes)
        for asset in assets:
            rel = asset["path"]
            info = zipfile.ZipInfo(rel, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, payloads[rel])
    return manifest


# ---------------------------------------------------------------------------
# 匯入驗證
# ---------------------------------------------------------------------------


def _validate_manifest_shape(manifest: Any) -> dict[str, Any]:
    if not isinstance(manifest, dict):
        raise ProjectBundleError("INVALID_MANIFEST", "manifest.json must be a JSON object")
    schema = manifest.get("schema_version")
    if isinstance(schema, bool) or not isinstance(schema, int) or schema not in SUPPORTED_SCHEMA_VERSIONS:
        raise ProjectBundleError("UNSUPPORTED_SCHEMA", f"unsupported schema_version: {schema!r}")
    _parse_iso(manifest.get("exported_at"))
    if not isinstance(manifest.get("project_meta"), dict):
        raise ProjectBundleError("INVALID_MANIFEST", "project_meta must be an object")
    if not isinstance(manifest.get("assets"), list):
        raise ProjectBundleError("INVALID_MANIFEST", "assets must be an array")
    checksum = manifest.get("checksum")
    if not isinstance(checksum, str) or not _SHA256_RE.fullmatch(checksum):
        raise ProjectBundleError("INVALID_MANIFEST", "checksum must be a 64-hex SHA256")
    return manifest


def validate_project_bundle(
    bundle_path: Path | str,
    *,
    max_files: int = DEFAULT_MAX_FILES,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
) -> dict[str, Any]:
    """嚴格驗證封裝並回傳 manifest；任一檢查失敗即拋 ProjectBundleError（不寫入任何檔案）。"""
    path = Path(bundle_path)
    if not path.is_file():
        raise ProjectBundleError("BUNDLE_NOT_FOUND", f"bundle not found: {path}")
    try:
        zf = zipfile.ZipFile(path, "r")
    except zipfile.BadZipFile:
        raise ProjectBundleError("INVALID_BUNDLE", "bundle is not a valid ZIP archive") from None

    with zf:
        infos = zf.infolist()
        if len(infos) > max_files:
            raise ProjectBundleError("TOO_MANY_FILES", f"entry count {len(infos)} exceeds limit {max_files}")
        names = [info.filename for info in infos]
        if len(set(names)) != len(names):
            raise ProjectBundleError("DUPLICATE_ENTRY", "duplicate entry names in bundle")
        if MANIFEST_NAME not in names:
            raise ProjectBundleError("MANIFEST_MISSING", "manifest.json is missing")

        # 路徑／型別安全（先於內容讀取）；目錄條目直接拒絕（封裝只允許正規檔案）。
        for info in infos:
            _validate_relative_path(info.filename, what="archive entry")
            unix_mode = (info.external_attr >> 16) & 0o170000
            if unix_mode not in (0, 0o100000):  # 0=無 unix 模式；0o100000=正規檔案
                raise ProjectBundleError("PATH_TRAVERSAL", f"non-regular entry (symlink/device?): {info.filename!r}")
            if info.is_dir():
                raise ProjectBundleError("INVALID_ENTRY", f"directory entries are not allowed: {info.filename!r}")

        try:
            manifest = json.loads(zf.read(MANIFEST_NAME).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ProjectBundleError("INVALID_MANIFEST", "manifest.json is not valid UTF-8 JSON") from None
        manifest = _validate_manifest_shape(manifest)

        leak = _find_sensitive_leaks(manifest.get("project_meta"))
        if leak:
            raise ProjectBundleError("BUNDLE_NOT_SANITIZED", f"sensitive data remains at {leak}")

        without_checksum = {k: v for k, v in manifest.items() if k != "checksum"}
        if _manifest_checksum(without_checksum) != manifest["checksum"]:
            raise ProjectBundleError("CHECKSUM_MISMATCH", "manifest checksum verification failed")

        assets = manifest["assets"]
        asset_paths = []
        for idx, asset in enumerate(assets):
            if not isinstance(asset, dict):
                raise ProjectBundleError("INVALID_MANIFEST", f"assets[{idx}] must be an object")
            rel = _validate_relative_path(asset.get("path"), what=f"assets[{idx}].path")
            if rel == MANIFEST_NAME:
                raise ProjectBundleError("INVALID_MANIFEST", f"assets[{idx}].path collides with manifest.json")
            sha = asset.get("sha256")
            if not isinstance(sha, str) or not _SHA256_RE.fullmatch(sha):
                raise ProjectBundleError("INVALID_MANIFEST", f"assets[{idx}].sha256 must be 64-hex")
            size = asset.get("size_bytes")
            if isinstance(size, bool) or not isinstance(size, int) or size < 0:
                raise ProjectBundleError("INVALID_MANIFEST", f"assets[{idx}].size_bytes must be a non-negative integer")
            if size > max_file_bytes:
                raise ProjectBundleError("FILE_TOO_LARGE", f"asset {rel!r} exceeds single-file limit")
            asset_paths.append(rel)
        if len(set(asset_paths)) != len(asset_paths):
            raise ProjectBundleError("DUPLICATE_ASSET", "duplicate asset paths in manifest")

        expected_entries = {MANIFEST_NAME, *asset_paths}
        if set(names) != expected_entries:
            missing = sorted(expected_entries - set(names))
            extra = sorted(set(names) - expected_entries)
            raise ProjectBundleError(
                "MANIFEST_ENTRIES_MISMATCH",
                f"archive entries do not match manifest (missing={missing}, extra={extra})",
            )

        total = 0
        by_name = {info.filename: info for info in infos}
        for asset in assets:
            rel = asset["path"]
            total += int(asset["size_bytes"])
            if total > max_total_bytes:
                raise ProjectBundleError("BUNDLE_TOO_LARGE", "bundle exceeds total size limit")
            actual_sha, actual_size = _hash_zip_entry(zf, by_name[rel], max_bytes=max_file_bytes)
            if actual_size != asset["size_bytes"]:
                raise ProjectBundleError("SIZE_MISMATCH", f"size mismatch for {rel!r}")
            if actual_sha != asset["sha256"]:
                raise ProjectBundleError("SHA256_MISMATCH", f"sha256 mismatch for {rel!r}")

    return manifest


# ---------------------------------------------------------------------------
# 資產重映射與匯入
# ---------------------------------------------------------------------------


def _remap_project_value(value: Any, *, old_id: Any, new_id: int) -> Any:
    """遞迴重映射：數值型 project_id 欄位與字串中 `p<old>` 路徑片段。"""
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if key == "project_id" and isinstance(item, int) and not isinstance(item, bool):
                out[key] = new_id
            else:
                out[key] = _remap_project_value(item, old_id=old_id, new_id=new_id)
        return out
    if isinstance(value, list):
        return [_remap_project_value(v, old_id=old_id, new_id=new_id) for v in value]
    if isinstance(value, str) and old_id is not None:
        old_token = f"p{old_id}"
        # 只替換完整路徑片段（前後為邊界或 /），避免誤傷 p123 中的 p12。
        pattern = re.compile(rf"(^|/){re.escape(old_token)}(/|$)")
        return pattern.sub(lambda m: f"{m.group(1)}p{new_id}{m.group(2)}", value)
    return value


def import_project_bundle(
    bundle_path: Path | str,
    dest_dir: Path | str,
    *,
    new_project_id: int | None = None,
    overwrite: bool = False,
    max_files: int = DEFAULT_MAX_FILES,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
) -> dict[str, Any]:
    """驗證並匯入封裝到 dest_dir；回傳 {project_meta, files_written, manifest}。

    - 全部目標預检通過才寫入（衝突且 overwrite=False 時整批拒絕、不覆寫既有資料）。
    - new_project_id 指定時重映射 project_meta 與 `p<old>` 路徑片段，
      並把重映射後的 manifest 同步寫入 dest_dir/manifest.json。
    """
    manifest = validate_project_bundle(
        bundle_path,
        max_files=max_files,
        max_file_bytes=max_file_bytes,
        max_total_bytes=max_total_bytes,
    )

    root = Path(dest_dir)
    root.mkdir(parents=True, exist_ok=True)
    root_resolved = root.resolve()

    plan: list[tuple[str, Path]] = []
    for asset in manifest["assets"]:
        rel = _validate_relative_path(asset["path"], what="asset path")
        target = _confined_target(root_resolved, rel)
        if target.is_symlink():
            raise ProjectBundleError("PATH_TRAVERSAL", f"destination is a symlink: {rel!r}")
        plan.append((rel, target))

    if not overwrite:
        conflicts = [rel for rel, target in plan if target.exists()]
        if conflicts:
            raise ProjectBundleError("ASSET_CONFLICT", f"destination already contains: {conflicts}")

    project_meta = copy.deepcopy(manifest["project_meta"])
    old_project_id = project_meta.get("project_id") if isinstance(project_meta.get("project_id"), int) else None
    if new_project_id is not None:
        project_meta = _remap_project_value(project_meta, old_id=old_project_id, new_id=int(new_project_id))

    written: list[str] = []
    with zipfile.ZipFile(Path(bundle_path), "r") as zf:
        by_name = {info.filename: info for info in zf.infolist()}
        for rel, target in plan:
            target.parent.mkdir(parents=True, exist_ok=True)
            # 寫入前再次確認父目錄未被 symlink 導出（mkdir 後 resolve）。
            if root_resolved not in target.resolve().parents and target.resolve() != root_resolved:
                raise ProjectBundleError("PATH_TRAVERSAL", f"path escapes destination: {rel!r}")
            data = zf.read(by_name[rel])
            target.write_bytes(data)
            written.append(rel)

    if new_project_id is not None:
        remapped_manifest = copy.deepcopy(manifest)
        remapped_manifest["project_meta"] = project_meta
        remapped_manifest.pop("checksum", None)
        remapped_manifest["checksum"] = _manifest_checksum(remapped_manifest)
        (root_resolved / MANIFEST_NAME).write_text(
            json.dumps(remapped_manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    return {"project_meta": project_meta, "files_written": written, "manifest": manifest}
