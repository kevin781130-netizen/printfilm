"""H3-P0-B｜RIFE 補幀階段（可插拔 runner、fail-closed、CPU 可測）。

16/24 fps → 24/30 fps。權重取自 models_index.json（category ``interp``、含 rife），
路徑嚴格限制在 models_root 內。實際推論由呼叫端注入的 ``runner`` 執行；本模組
只負責參數驗證、模型解析、原子落檔與空產出檢查，不碰 GPU。
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Callable

from app.services.models_index_resolver import (
    ModelIndexError,
    entries_for,
    safe_path_under_root,
)

SOURCE_FPS = frozenset({16, 24})
TARGET_FPS = frozenset({24, 30})

Runner = Callable[[Path, Path, Path, int, int], None]


class RifeError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


def _fps(value: Any, name: str, allowed: frozenset[int]) -> int:
    if type(value) is not int or value not in allowed:
        raise RifeError("INVALID_FPS", f"{name} must be one of {sorted(allowed)}, got {value!r}")
    return value


def resolve_rife_model(index_path: str | Path, models_root: str | Path | None = None) -> dict[str, Any]:
    try:
        found = entries_for(index_path, "interp", "rife")
        if not found:
            raise RifeError("RIFE_MODEL_MISSING", "no rife entry in models index")
        if len(found) > 1:
            raise RifeError("RIFE_MODEL_AMBIGUOUS", f"{len(found)} rife entries")
        root = Path(models_root) if models_root is not None else Path(index_path).resolve().parent
        entry = found[0]
        rel = entry["relative_path"]
        rp = Path(rel)
        is_dir = not rp.suffix
        path = safe_path_under_root(root, rel, want_dir=is_dir)
    except ModelIndexError as exc:
        code = "RIFE_MODEL_MISSING" if exc.code in ("INDEX_MISSING", "MODEL_PATH_MISSING", "MODELS_ROOT_UNAVAILABLE") else exc.code
        raise RifeError(code, str(exc)) from exc
    return {"slot_id": entry["slot_id"], "path": path}


def interpolate(
    src: str | Path,
    dst: str | Path,
    *,
    src_fps: Any,
    target_fps: Any,
    index_path: str | Path,
    runner: Runner,
    models_root: str | Path | None = None,
) -> dict[str, Any]:
    """補幀 ``src`` → ``dst``；任何不合法輸入、缺模型、runner 失敗或空產出皆拋 :class:`RifeError`。"""
    s_fps = _fps(src_fps, "src_fps", SOURCE_FPS)
    t_fps = _fps(target_fps, "target_fps", TARGET_FPS)
    if t_fps <= s_fps:
        raise RifeError("INVALID_FPS", f"target_fps {t_fps} must exceed src_fps {s_fps}")
    if not callable(runner):
        raise RifeError("INVALID_RUNNER", "runner must be callable")
    src_p, dst_p = Path(src), Path(dst)
    if not src_p.is_file() or src_p.stat().st_size <= 0:
        raise RifeError("SOURCE_MISSING", f"{src_p.name} is not a non-empty file")
    if dst_p.resolve() == src_p.resolve():
        raise RifeError("DST_IS_SOURCE", "dst must differ from src")
    if dst_p.exists():
        raise RifeError("DST_EXISTS", f"{dst_p.name} already exists; refusing to overwrite")
    if not dst_p.parent.is_dir():
        raise RifeError("DST_DIR_MISSING", dst_p.parent.name)
    model = resolve_rife_model(index_path, models_root)

    part = dst_p.with_name(dst_p.name + ".part")
    if part.exists():
        part.unlink()
    try:
        runner(model["path"], src_p, part, s_fps, t_fps)
    except Exception as exc:
        _discard(part)
        raise RifeError("RIFE_RUNNER_FAILED", f"{type(exc).__name__}: {str(exc)[:120]}") from exc
    if not part.is_file() or part.stat().st_size <= 0:
        _discard(part)
        raise RifeError("RIFE_EMPTY_OUTPUT", "runner produced no output")
    size = part.stat().st_size
    os.replace(part, dst_p)
    return {"dst": dst_p.name, "src_fps": s_fps, "target_fps": t_fps, "model_slot": model["slot_id"], "bytes": size}


def _discard(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass
