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


def legacy_dir(root: Path, project_id: int) -> Path:
    """舊管線的專案目錄：root/generated/p{project_id}（舊檔名含時間戳）。"""
    pid = int(project_id)
    if pid <= 0:
        raise ValueError("project_id 必須為正整數")
    return Path(root) / "generated" / f"p{pid}"


def _scan_shot_files(root: Path, project_id: int) -> dict[int, Path]:
    """掃新約定目錄（shot_NNN.mp4）與舊目錄（shot_NNN_<ts>.mp4）；同 shot_no 新檔優先。"""
    out: dict[int, Path] = {}
    for d in (project_dir(root, project_id), legacy_dir(root, project_id)):
        if not d.is_dir():
            continue
        for p in sorted(d.glob("shot_*.mp4")):
            try:
                n = int(p.stem.split("_")[1])
            except (ValueError, IndexError):
                continue
            if n not in out:
                out[n] = p
    return out


def resolve_shot_path(root: Path, project_id: int, shot_no: int) -> Path:
    """讀取用：新約定檔（shot_NNN.mp4）優先；缺檔時回舊目錄的 timestamped 檔。"""
    p = shot_path(root, project_id, shot_no)
    if p.is_file():
        return p
    matches = sorted(legacy_dir(root, project_id).glob(f"shot_{int(shot_no):03d}_*.mp4"))
    if matches:
        return matches[0]
    return p


def _assembled_target(root: Path, project_id: int) -> tuple[Path | None, str | None]:
    """組裝輸出：新約定 assembled.mp4 優先；舊專案的 final.mp4 視為組裝成片。"""
    new = assembled_path(root, project_id)
    if new.is_file():
        return new, f"{_URL.format(pid=int(project_id))}/assembled.mp4"
    legacy = legacy_dir(root, project_id) / "final.mp4"
    if legacy.is_file():
        return legacy, f"/static/generated/p{project_id}/final.mp4"
    return None, None


def _shot_url(root: Path, project_id: int, path: Path) -> str:
    """各鏡可播 URL：新約定檔用新目錄位址；舊管線檔用實際（含時間戳）檔名。"""
    pid = int(project_id)
    if path.parent == project_dir(root, project_id):
        return f"{_URL.format(pid=pid)}/{path.name}"
    return f"/static/generated/p{pid}/{path.name}"


_REF_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
_REF_KEYWORDS = ("sheet", "head", "ref", "turnaround")


def character_refs(root: Path, project_id: int) -> list[dict[str, str]]:
    """W4140：專案目錄內的三視圖／參考圖。檔名含關鍵字（sheet/head/ref/turnaround）優先；
    無關鍵字命中時退回全部圖片（向後相容：不影響 status 既有欄位）。"""
    d = project_dir(root, project_id)
    pid = int(project_id)
    if not d.is_dir():
        return []
    files = [p for p in sorted(d.iterdir()) if p.is_file() and p.suffix.lower() in _REF_EXTS]
    keyed = [p for p in files if any(k in p.stem.lower() for k in _REF_KEYWORDS)]
    return [{"label": p.stem, "url": f"{_URL.format(pid=pid)}/{p.name}"} for p in (keyed or files)]


def status(root: Path, project_id: int) -> dict[str, Any]:
    shots: dict[int, tuple[float, Path]] = {}
    for n, p in _scan_shot_files(root, project_id).items():
        try:
            shots[n] = (p.stat().st_mtime, p)
        except OSError:
            continue
    asm, asm_url = _assembled_target(root, project_id)
    has_asm = asm is not None
    stale = bool(has_asm and shots and asm.stat().st_mtime < max(mtime for mtime, _ in shots.values()))
    return {
        "generated": sorted(shots),
        "shots": [{"shot_no": n, "url": _shot_url(root, project_id, path)} for n, (_, path) in sorted(shots.items())],
        "character_refs": character_refs(root, project_id),
        "assembled_url": asm_url if has_asm else None,
        "assembled_stale": stale,
    }
