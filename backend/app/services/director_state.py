"""導演台逐鏡成果狀態：以專案目錄內的實際檔案為唯一來源（不另存 JSON，避免與檔案不一致）。"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any

_URL = "/static/generated/director/p{pid}"


def project_dir(root: Path, project_id: int) -> Path:
    pid = int(project_id)
    if pid <= 0:
        raise ValueError("project_id 必須為正整數")
    return Path(root) / "generated" / "director" / f"p{pid}"


def shot_path(root: Path, project_id: int, shot_no: int) -> Path:
    if int(shot_no) <= 0:
        raise ValueError("shot_no 必須為正整數")
    return project_dir(root, project_id) / f"shot_{int(shot_no):03d}.mp4"


def assembled_path(root: Path, project_id: int) -> Path:
    return project_dir(root, project_id) / "assembled.mp4"


def write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".part")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def save_shot(root: Path, project_id: int, shot_no: int, data: bytes) -> str:
    write_atomic(shot_path(root, project_id, shot_no), data)
    return f"{_URL.format(pid=int(project_id))}/shot_{int(shot_no):03d}.mp4"


def status(root: Path, project_id: int) -> dict[str, Any]:
    d = project_dir(root, project_id)
    shots: dict[int, float] = {}
    if d.is_dir():
        for p in d.glob("shot_*.mp4"):
            try:
                shots[int(p.stem.split("_")[1])] = p.stat().st_mtime
            except (ValueError, IndexError, OSError):
                continue
    asm = assembled_path(root, project_id)
    has_asm = asm.is_file()
    stale = bool(has_asm and shots and asm.stat().st_mtime < max(shots.values()))
    return {
        "generated": sorted(shots),
        "assembled_url": f"{_URL.format(pid=int(project_id))}/assembled.mp4" if has_asm else None,
        "assembled_stale": stale,
    }
