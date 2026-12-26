"""H3-REF2VA-B1｜MiniMax-H3 Ref2VA 9 圖／3 視頻／3 音頻槽位預算器（純 stdlib、fail-closed）。

規則：單項 ≤ 上限、總數 ≤ 12、音頻不得單獨存在、路徑禁 ``..`` 與控制字元
（給定 ``root`` 時須留在 root 內）、強制含獨立空場景錨點圖（``role="scene_anchor"``
且 ``empty_plate is True``，禁止借用道具特寫）。
"""
from __future__ import annotations

import unicodedata
from pathlib import Path, PurePath, PurePosixPath, PureWindowsPath
from typing import Any, Iterable, Mapping

MAX_PICTURES = 9
MAX_VIDEOS = 3
MAX_AUDIOS = 3
MAX_TOTAL = 12
PICTURE_ROLES = frozenset({"face_lock", "turnaround", "scene_anchor", "prop", "costume", "style"})
LABELS = {"pictures": "Picture", "videos": "Video", "audios": "Audio"}


class SlotBudgetError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


def _path(raw: Any, where: str, root: Path | None) -> str:
    if type(raw) is not str or not raw.strip():
        raise SlotBudgetError("INVALID_PATH", f"{where}.path must be a non-empty string")
    if any(unicodedata.category(ch) == "Cc" for ch in raw):
        raise SlotBudgetError("INVALID_PATH", f"{where}.path contains control characters")
    if ".." in PurePath(raw.replace("\\", "/")).parts:
        raise SlotBudgetError("PATH_ESCAPE", f"{where}.path contains '..'")
    if root is None and (PureWindowsPath(raw).drive or PureWindowsPath(raw).root
                         or PurePosixPath(raw.replace("\\", "/")).is_absolute()):
        raise SlotBudgetError("ABSOLUTE_PATH_NOT_ALLOWED", f"{where}.path must be relative when no root is given")
    if root is not None:
        p = Path(raw)
        p = (p if p.is_absolute() else root / p).resolve()
        try:
            p.relative_to(root)
        except ValueError as exc:
            raise SlotBudgetError("PATH_ESCAPE", f"{where}.path escapes root") from exc
    return raw


def _items(raw: Any, kind: str) -> list[Mapping[str, Any]]:
    if raw is None:
        return []
    if isinstance(raw, (str, bytes, Mapping)) or not isinstance(raw, Iterable):
        raise SlotBudgetError("INVALID_SLOTS", f"{kind} must be a list")
    out = list(raw)
    for i, it in enumerate(out):
        if not isinstance(it, Mapping):
            raise SlotBudgetError("INVALID_SLOTS", f"{kind}[{i}] must be a mapping")
    return out


def build_slot_plan(
    *, pictures: Any = None, videos: Any = None, audios: Any = None, root: str | Path | None = None
) -> dict[str, Any]:
    """校驗並分配槽位；回傳 ``{"slots": {"<Picture 1>": path, ...}, "counts": {...}}``。"""
    root_p = Path(root).resolve() if root is not None else None
    groups = {"pictures": _items(pictures, "pictures"), "videos": _items(videos, "videos"),
              "audios": _items(audios, "audios")}
    limits = {"pictures": MAX_PICTURES, "videos": MAX_VIDEOS, "audios": MAX_AUDIOS}
    for kind, items in groups.items():
        if len(items) > limits[kind]:
            raise SlotBudgetError("SLOT_LIMIT_EXCEEDED", f"{len(items)} {kind} > {limits[kind]}")
    total = sum(len(v) for v in groups.values())
    if total > MAX_TOTAL:
        raise SlotBudgetError("TOTAL_LIMIT_EXCEEDED", f"{total} files > {MAX_TOTAL}")
    if groups["audios"] and not (groups["pictures"] or groups["videos"]):
        raise SlotBudgetError("AUDIO_ONLY", "audio requires at least one picture or video")

    has_anchor = False
    for i, pic in enumerate(groups["pictures"]):
        role = pic.get("role")
        if role not in PICTURE_ROLES or type(role) is not str:
            raise SlotBudgetError("INVALID_ROLE", f"pictures[{i}].role {role!r} not allowed")
        if role == "scene_anchor":
            if pic.get("empty_plate") is not True:
                raise SlotBudgetError(
                    "SCENE_ANCHOR_NOT_EMPTY_PLATE",
                    f"pictures[{i}] scene anchor must be an empty plate, not a borrowed prop/close-up",
                )
            has_anchor = True
    if not has_anchor:
        raise SlotBudgetError("SCENE_ANCHOR_MISSING", "an independent empty scene anchor picture is required")

    slots: dict[str, str] = {}
    seen: set[str] = set()
    for kind, items in groups.items():
        for n, it in enumerate(items, 1):
            p = _path(it.get("path"), f"{kind}[{n - 1}]", root_p)
            key = p.replace("\\", "/").casefold()
            if key in seen:
                raise SlotBudgetError("DUPLICATE_PATH", f"{kind}[{n - 1}] duplicates another slot")
            seen.add(key)
            slots[f"<{LABELS[kind]} {n}>"] = p
    return {"slots": slots, "counts": {k: len(v) for k, v in groups.items()}, "total": total}
