"""導演台逐鏡成果狀態：以專案目錄內的實際檔案為唯一來源（不另存 JSON，避免與檔案不一致）。"""
from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

_URL = "/static/generated/director/p{pid}"


def static_url(project_id: int, *parts: str) -> str:
    """專案目錄內的 /static/ 位址（W4150：上傳與集數共用）。"""
    return "/".join([_URL.format(pid=int(project_id)), *(str(p) for p in parts)])


def project_dir(root: Path, project_id: int) -> Path:
    pid = int(project_id)
    if pid <= 0:
        raise ValueError("project_id 必須為正整數")
    return Path(root) / "generated" / "director" / f"p{pid}"


WORKSPACE_MAX_BYTES = 512 * 1024


class WorkspaceTooLarge(ValueError):
    pass


def workspace_path(root: Path, project_id: int) -> Path:
    return project_dir(root, project_id) / "workspace.json"


def load_workspace(root: Path, project_id: int) -> dict[str, Any] | None:
    try:
        with workspace_path(root, project_id).open("rb") as stream:
            raw = stream.read(WORKSPACE_MAX_BYTES + 1)
    except FileNotFoundError:
        return None
    if len(raw) > WORKSPACE_MAX_BYTES:
        raise WorkspaceTooLarge("Workspace exceeds 512 KiB")
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Workspace must be a JSON object")
    return data


def save_workspace(root: Path, project_id: int, data: dict[str, Any]) -> dict[str, Any]:
    raw = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    if len(raw) > WORKSPACE_MAX_BYTES:
        raise WorkspaceTooLarge("Workspace exceeds 512 KiB")
    write_atomic(workspace_path(root, project_id), raw)
    return data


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


_EPISODE_RE = re.compile(r"^episode_(\d+)\.mp4$")
_CN_DIGITS = "零一二三四五六七八九"


def _cn_num(n: int) -> str:
    """1–9999 的中文數字（集數標籤用）。"""
    d = _CN_DIGITS
    if n < 10:
        return d[n]
    if n < 20:
        return "十" + (d[n % 10] if n % 10 else "")
    if n < 100:
        tens, ones = divmod(n, 10)
        return d[tens] + "十" + (d[ones] if ones else "")
    if n < 1000:
        hundreds, rem = divmod(n, 100)
        head = d[hundreds] + "百"
        if rem == 0:
            return head
        if rem < 10:
            return head + "零" + d[rem]
        return head + _cn_num(rem)
    thousands, rem = divmod(n, 1000)
    head = d[thousands] + "千"
    if rem == 0:
        return head
    if rem < 100:
        return head + "零" + _cn_num(rem)
    return head + _cn_num(rem)


def episodes(root: Path, project_id: int) -> list[dict[str, Any]]:
    """W4150：集數成片清單。assembled.mp4 視為第一集；episode_NNN.mp4 依序編號
    （episode_001 僅在無 assembled.mp4 時算第一集，避免第一集重複）。無成片回 []。"""
    d = project_dir(root, project_id)
    pid = int(project_id)
    if not d.is_dir():
        return []
    eps: dict[int, str] = {}
    for p in d.iterdir():
        m = _EPISODE_RE.match(p.name) if p.is_file() else None
        if m and int(m.group(1)) > 0:
            eps[int(m.group(1))] = p.name
    has_asm = assembled_path(root, project_id).is_file()
    out: list[dict[str, Any]] = []
    if has_asm:
        out.append({"episode_no": 1, "label": "第一集", "url": static_url(pid, "assembled.mp4")})
    for n in sorted(eps):
        if n == 1 and has_asm:
            continue  # assembled.mp4 已佔第一集
        out.append({"episode_no": n, "label": f"第{_cn_num(n)}集", "url": static_url(pid, eps[n])})
    return sorted(out, key=lambda e: e["episode_no"])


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
    scene_refs = []
    directory = project_dir(root, project_id)
    for slot in range(1, 4):
        for angle in ("main", "reverse"):
            name = f"scene{slot}_{angle}.png"
            if (directory / name).is_file():
                scene_refs.append({"scene_slot": slot, "angle": angle, "url": static_url(project_id, name)})
    return {
        "generated": sorted(shots),
        "shots": [{"shot_no": n, "url": _shot_url(root, project_id, path)} for n, (_, path) in sorted(shots.items())],
        "character_refs": character_refs(root, project_id),
        "scene_refs": scene_refs,
        "episodes": episodes(root, project_id),
        "assembled_url": asm_url if has_asm else None,
        "assembled_stale": stale,
    }
