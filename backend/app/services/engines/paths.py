"""受控的本機路徑存取：允許目錄、路徑穿越防護、檔案格式檢查與目錄瀏覽。

由 Local Engine Controller（模型檔案所在的機器）執行。瀏覽器無法取得使用者電腦的
完整檔案路徑，所以「選擇檔案／資料夾」改由 Controller 在允許的目錄內列出內容。

安全規則：
- 只接受絕對路徑；一律 `resolve()` 後再檢查是否位於允許目錄內（防 `..`、符號連結跳出）。
- 只讀取檔頭少量位元組判斷格式，不載入權重、不執行任何檔案。
"""
from __future__ import annotations

import json
import os
import struct
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Any, Iterable

MAX_LIST_ENTRIES = 500
_SAFETENSORS_MAX_HEADER = 100 * 1024 * 1024


class PathAccessError(ValueError):
    """路徑不在允許範圍或格式不正確；訊息為可直接顯示的中文短句。"""

    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


def _norm(path: Path) -> str:
    return os.path.normcase(str(path))


@dataclass(frozen=True)
class AllowedRoots:
    """允許瀏覽與引用的根目錄集合（已 resolve）。"""

    roots: tuple[Path, ...]

    @classmethod
    def from_strings(cls, values: Iterable[str]) -> "AllowedRoots":
        roots: list[Path] = []
        for raw in values:
            text = str(raw or "").strip()
            if not text:
                continue
            candidate = Path(text)
            if not candidate.is_absolute():
                continue
            try:
                resolved = candidate.resolve()
            except OSError:
                continue
            if _norm(resolved) not in {_norm(item) for item in roots}:
                roots.append(resolved)
        return cls(tuple(roots))

    def public(self) -> list[dict[str, Any]]:
        return [{"path": str(root), "exists": root.is_dir()} for root in self.roots]

    def contains(self, path: Path) -> bool:
        target = _norm(path)
        for root in self.roots:
            base = _norm(root)
            if target == base or target.startswith(base.rstrip("\\/") + os.sep):
                return True
        return False

    def resolve(self, raw: str) -> Path:
        """把使用者輸入的絕對路徑解析為真實路徑，並確認位於允許目錄內。"""
        text = str(raw or "").strip().strip('"')
        if not text:
            raise PathAccessError("PATH_EMPTY", "路徑不可為空")
        if len(text) > 1024 or any(ord(ch) < 32 for ch in text):
            raise PathAccessError("PATH_INVALID", "路徑格式無效")
        candidate = Path(text)
        windows_abs = PureWindowsPath(text).is_absolute() if os.name == "nt" else False
        if not (candidate.is_absolute() or windows_abs):
            raise PathAccessError("PATH_NOT_ABSOLUTE", "請輸入絕對路徑（例如 E:\\models\\model.gguf）")
        if not self.roots:
            raise PathAccessError("NO_ALLOWED_ROOTS", "Engine Controller 未設定允許瀏覽的目錄")
        try:
            resolved = candidate.resolve()
        except OSError:
            raise PathAccessError("PATH_INVALID", "路徑無法解析") from None
        if not self.contains(resolved):
            raise PathAccessError("PATH_OUTSIDE_ROOTS", "路徑不在允許的模型目錄內")
        return resolved


def sniff_format(path: Path) -> str:
    """讀檔頭判斷權重格式：gguf／safetensors／zip（PyTorch）／pickle／unknown。"""
    try:
        with path.open("rb") as handle:
            head = handle.read(8)
            if head[:4] == b"GGUF":
                return "gguf"
            if len(head) == 8:
                header_len = struct.unpack("<Q", head)[0]
                if 2 <= header_len <= _SAFETENSORS_MAX_HEADER:
                    first = handle.read(min(header_len, 64 * 1024))
                    if first[:1] == b"{":
                        if header_len <= 64 * 1024:
                            json.loads(first.decode("utf-8"))
                        return "safetensors"
            if head[:2] == b"PK":
                return "zip"
            if head[:1] == b"\x80":
                return "pickle"
    except (OSError, ValueError, UnicodeDecodeError):
        return "unknown"
    return "unknown"


_FORMAT_ALIASES = {"ckpt": {"zip", "pickle"}, "pt": {"zip", "pickle"}, "bin": {"zip", "pickle"}}


def check_component(roots: AllowedRoots, raw_path: str, *, kind: str, extensions: list[str], formats: list[str]) -> dict[str, Any]:
    """檢查一個元件路徑；回傳狀態而非拋出例外，方便一次列出全部問題。"""
    result: dict[str, Any] = {
        "path": str(raw_path or ""), "exists": False, "kind_ok": False, "extension_ok": None,
        "format": None, "format_ok": None, "size_bytes": None, "status": "NOT_SET", "message": "尚未設定",
    }
    if not str(raw_path or "").strip():
        return result
    try:
        path = roots.resolve(raw_path)
    except PathAccessError as exc:
        result.update(status=exc.code, message=str(exc))
        return result
    result["path"] = str(path)
    if not path.exists():
        result.update(status="PATH_NOT_FOUND", message="路徑不存在")
        return result
    result["exists"] = True
    if kind == "dir":
        if not path.is_dir():
            result.update(status="KIND_MISMATCH", message="此元件需要資料夾")
            return result
        result.update(kind_ok=True, status="OK", message="資料夾存在")
        return result
    if not path.is_file():
        result.update(status="KIND_MISMATCH", message="此元件需要檔案")
        return result
    result["kind_ok"] = True
    try:
        result["size_bytes"] = path.stat().st_size
    except OSError:
        pass
    if extensions:
        ok = path.suffix.casefold() in {ext.casefold() for ext in extensions}
        result["extension_ok"] = ok
        if not ok:
            result.update(status="EXTENSION_MISMATCH", message=f"副檔名需為 {'、'.join(extensions)}")
            return result
    wanted = [item for item in formats if item != "any"]
    if wanted:
        detected = sniff_format(path)
        result["format"] = detected
        accepted = set()
        for item in wanted:
            accepted |= _FORMAT_ALIASES.get(item, {item})
        ok = detected in accepted
        result["format_ok"] = ok
        if not ok:
            result.update(status="FORMAT_MISMATCH", message=f"檔案內容不是 {'／'.join(wanted)} 格式（偵測為 {detected}）")
            return result
    result.update(status="OK", message="檔案存在且格式正確")
    return result


def list_directory(roots: AllowedRoots, raw_path: str = "", *, extensions: list[str] | None = None) -> dict[str, Any]:
    """列出允許目錄內的一層內容；空路徑時列出允許的根目錄。"""
    if not str(raw_path or "").strip():
        return {"path": "", "parent": None, "roots": roots.public(),
                "entries": [{"name": str(root), "path": str(root), "type": "dir", "size_bytes": None}
                            for root in roots.roots if root.is_dir()], "truncated": False}
    path = roots.resolve(raw_path)
    if not path.is_dir():
        raise PathAccessError("NOT_A_DIRECTORY", "此路徑不是資料夾")
    wanted = {ext.casefold() for ext in (extensions or []) if ext}
    entries: list[dict[str, Any]] = []
    truncated = False
    try:
        children = sorted(path.iterdir(), key=lambda item: (not item.is_dir(), item.name.casefold()))
    except OSError:
        raise PathAccessError("LIST_FAILED", "無法讀取此資料夾") from None
    for child in children:
        try:
            resolved = child.resolve()
        except OSError:
            continue
        if not roots.contains(resolved):
            continue  # 符號連結指向允許範圍外：不顯示
        is_dir = child.is_dir()
        if not is_dir and wanted and child.suffix.casefold() not in wanted:
            continue
        if len(entries) >= MAX_LIST_ENTRIES:
            truncated = True
            break
        size = None
        if not is_dir:
            try:
                size = child.stat().st_size
            except OSError:
                size = None
        entries.append({"name": child.name, "path": str(child), "type": "dir" if is_dir else "file", "size_bytes": size})
    parent = path.parent if roots.contains(path.parent) and path.parent != path else None
    return {"path": str(path), "parent": str(parent) if parent else None, "roots": roots.public(),
            "entries": entries, "truncated": truncated}
