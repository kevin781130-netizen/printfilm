"""models_index.json 的最小解析器：依 category 找條目，並嚴格限制路徑在 models_root 內。

純 stdlib、fail-closed。供 TTS 生產閘門與 RIFE 補幀階段共用（H3-P0-B）。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

MAX_INDEX_BYTES = 16 * 1024 * 1024
_SLOT_RE = re.compile(r"^[a-z0-9][a-z0-9_.\-]{0,127}$")


class ModelIndexError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


def load_entries(index_path: str | Path) -> list[dict[str, Any]]:
    p = Path(index_path)
    try:
        if p.stat().st_size > MAX_INDEX_BYTES:
            raise ModelIndexError("INDEX_TOO_LARGE", p.name)
        data = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ModelIndexError("INDEX_MISSING", p.name) from exc
    except (OSError, ValueError) as exc:
        if isinstance(exc, ModelIndexError):
            raise
        raise ModelIndexError("INDEX_UNREADABLE", p.name) from exc
    entries = data.get("collected") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise ModelIndexError("INDEX_MALFORMED", "missing 'collected' list")
    return [e for e in entries if isinstance(e, dict)]


def entries_for(index_path: str | Path, category: str, family_hint: str) -> list[dict[str, Any]]:
    """category 相符且 slot_id/relative_path 含 family_hint（不分大小寫）的條目。"""
    hint = family_hint.lower()
    out = []
    for e in load_entries(index_path):
        if e.get("category") != category:
            continue
        slot, rel = e.get("slot_id"), e.get("relative_path")
        if not isinstance(slot, str) or not _SLOT_RE.match(slot) or not isinstance(rel, str) or not rel:
            raise ModelIndexError("INDEX_MALFORMED", "entry lacks valid slot_id/relative_path")
        if hint in slot.lower() or hint in rel.lower():
            out.append(e)
    return out


def safe_path_under_root(models_root: str | Path, rel: str, *, want_dir: bool) -> Path:
    """相對路徑必須在 models_root 內（拒絕絕對、``..``、UNC、symlink/junction 逃逸）。"""
    if not isinstance(rel, str) or not rel or "\x00" in rel:
        raise ModelIndexError("PATH_FORBIDDEN", "invalid relative path")
    rp = Path(rel)
    if rp.is_absolute() or rp.drive or rp.root or ".." in rp.parts or rel.startswith(("\\\\", "//")):
        raise ModelIndexError("PATH_FORBIDDEN", rel)
    root = Path(models_root)
    try:
        root_resolved = root.resolve(strict=True)
    except OSError as exc:
        raise ModelIndexError("MODELS_ROOT_UNAVAILABLE", "models root missing") from exc
    cur = root_resolved
    for part in rp.parts:
        cur = cur / part
        if cur.is_symlink():
            raise ModelIndexError("PATH_FORBIDDEN", f"link component in {rel}")
    try:
        resolved = cur.resolve(strict=True)
    except OSError as exc:
        raise ModelIndexError("MODEL_PATH_MISSING", rel) from exc
    try:
        resolved.relative_to(root_resolved)
    except ValueError as exc:
        raise ModelIndexError("PATH_FORBIDDEN", rel) from exc
    if want_dir:
        if not resolved.is_dir() or not any(c.is_file() for c in resolved.rglob("*")):
            raise ModelIndexError("MODEL_PATH_MISSING", f"{rel} is not a non-empty directory")
    elif not resolved.is_file() or resolved.stat().st_size <= 0:
        raise ModelIndexError("MODEL_PATH_MISSING", f"{rel} is not a non-empty file")
    return resolved
