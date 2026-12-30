"""可替換 .md SKILL 模組（W4159）：內建預設＋自訂上傳／選取。

- 內建預設：本模組同目錄 skills/minimax_h3_director_skill.md（隨 repo 打包，唯讀語義）。
- 自訂 SKILL 存於 custom_dir（預設 STATIC_ROOT / "director_skills"），current active 記錄於 .active 檔。
- 上傳驗證：副檔名必為 .md、大小 <= 256KB、非空且合法 UTF-8；檔名安全清理（防路徑穿越）；
  撞內建 default 名稱時加 custom_ 前綴（不覆寫內建）。上傳成功自動設為 active。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from app.services.director_state import write_atomic
from app.services.storage import STATIC_ROOT

DEFAULT_SKILL_NAME = "minimax_h3_director_skill.md"
MAX_SKILL_BYTES = 256 * 1024
_BUILTIN_DIR = Path(__file__).resolve().parent / "skills"
_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _custom_dir(custom_dir: str | Path | None) -> Path:
    if custom_dir is not None:
        return Path(custom_dir)
    return Path(STATIC_ROOT) / "director_skills"


def _default_content() -> str:
    return (_BUILTIN_DIR / DEFAULT_SKILL_NAME).read_text(encoding="utf-8")


def _safe_skill_name(filename: str) -> str:
    """安全檔名：去路徑組件、非安全字元換底線、限長；缺 .md 補上。"""
    name = Path(str(filename or "")).name
    name = _SAFE_NAME_RE.sub("_", name).strip("._") or "skill"
    if not name.lower().endswith(".md"):
        name += ".md"
    return name[:120]


def _read_active(d: Path) -> str | None:
    f = d / ".active"
    if not f.is_file():
        return None
    try:
        name = f.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return name or None


def _write_active(d: Path, name: str) -> None:
    d.mkdir(parents=True, exist_ok=True)
    write_atomic(d / ".active", name.encode("utf-8"))


def _available(d: Path) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if d.is_dir():
        for p in sorted(d.glob("*.md")):
            out.append({"name": p.name, "is_default": p.name == DEFAULT_SKILL_NAME})
    if not any(item["name"] == DEFAULT_SKILL_NAME for item in out):
        out.append({"name": DEFAULT_SKILL_NAME, "is_default": True})  # 內建恆可用
    return out


def get_active_skill(custom_dir: str | Path | None = None) -> dict[str, Any]:
    """目前生效 SKILL：active 記錄有效（且檔存在）用之，否則安全退回內建預設。"""
    d = _custom_dir(custom_dir)
    available = _available(d)
    active = _read_active(d)
    if active and active != DEFAULT_SKILL_NAME and (d / active).is_file():
        try:
            content = (d / active).read_text(encoding="utf-8")
        except OSError:
            content = _default_content()
            active = DEFAULT_SKILL_NAME
        return {"active_name": active, "is_default": False, "available": available, "content": content}
    return {"active_name": DEFAULT_SKILL_NAME, "is_default": True, "available": available,
            "content": _default_content()}


def save_uploaded_skill(custom_dir: str | Path | None, filename: str, raw_bytes: bytes) -> dict[str, Any]:
    """驗證＋安全清理＋原子寫入＋自動 active。失敗拋 ValueError。"""
    if Path(str(filename or "")).suffix.lower() != ".md":
        raise ValueError("僅支援 .md 檔案")
    if not raw_bytes:
        raise ValueError("檔案是空的")
    if len(raw_bytes) > MAX_SKILL_BYTES:
        raise ValueError("檔案超過 256KB 上限")
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("檔案不是合法 UTF-8") from exc
    if not text.strip():
        raise ValueError("檔案是空的")
    d = _custom_dir(custom_dir)
    d.mkdir(parents=True, exist_ok=True)
    safe = _safe_skill_name(filename)
    if safe == DEFAULT_SKILL_NAME:  # 撞內建名稱 → 加前綴，不覆寫內建
        safe = "custom_" + safe
    write_atomic(d / safe, raw_bytes)
    _write_active(d, safe)
    return {"name": safe, "active_name": safe, "is_default": False}


def select_skill(custom_dir: str | Path | None, name: str) -> dict[str, Any]:
    """選取 active SKILL；'default' 或內建名稱還原預設；custom_dir 內不存在拋 ValueError。"""
    d = _custom_dir(custom_dir)
    name = str(name or "").strip()
    if name in ("default", DEFAULT_SKILL_NAME):
        _write_active(d, DEFAULT_SKILL_NAME)
        return {"active_name": DEFAULT_SKILL_NAME, "is_default": True}
    if not name or ".." in name or "/" in name or "\\" in name or Path(name).name != name:
        raise ValueError("SKILL 名稱不合法")
    if not name.lower().endswith(".md"):
        raise ValueError("SKILL 檔案必須是 .md")
    if not (d / name).is_file():
        raise ValueError(f"SKILL 不存在：{name}")
    _write_active(d, name)
    return {"active_name": name, "is_default": False}