"""H3-P0-A2｜鏡頭運鏡 → 庫內 H3 影片 LoRA 解析器（純 stdlib、fail-closed）。

來源為 ``models/models_index.json``（slot/capability 抽象）。庫內 H3 影片 LoRA
共 7 個 slot：6 個 motion 類（nsfw-a/b/motion、slop-a/b、swap）＋1 個蒸餾類（dmad）。
重要事實：**沒有任何一個是「運鏡」LoRA**，且 6 個 motion 類在 index 皆標註為「NSFW 用户裁決」（僅蒸餾類 dmad 不受限）。
因此預設綁定表為空（所有運鏡 → prompt-only，不掛 LoRA）；要綁定必須由呼叫端顯式
提供 ``bindings``，受限（NSFW）slot 另需 ``allow_restricted=True``。缺檔、未知
slot、能力不符一律 fail-closed。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

CAMERA_MOVES = ("static", "push_in", "pull_out", "pan", "tilt", "orbit", "handheld")
DEFAULT_CAMERA_MOVE_BINDINGS: Mapping[str, str | None] = {m: None for m in CAMERA_MOVES}

VIDEO_LORA_SLOT_PREFIX = "h3-video-lora-"
DISTILL_SLOTS = frozenset({"h3-video-lora-dmad"})
VIDEO_CAPABILITIES = frozenset({"i2v", "fl2va"})
MAX_INDEX_BYTES = 16 * 1024 * 1024


class MotionLoraError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


def _capabilities(raw: Any) -> frozenset[str]:
    if isinstance(raw, str):
        try:
            import ast
            raw = ast.literal_eval(raw)
        except (ValueError, SyntaxError):
            return frozenset()
    if not isinstance(raw, (list, tuple)):
        return frozenset()
    return frozenset(c for c in raw if isinstance(c, str))


def load_video_loras(index_path: str | Path) -> dict[str, dict[str, Any]]:
    """讀 index，回傳 ``slot_id -> {relative_path, capability, restricted, kind}``。"""
    p = Path(index_path)
    try:
        if p.stat().st_size > MAX_INDEX_BYTES:
            raise MotionLoraError("INDEX_TOO_LARGE", p.name)
        data = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise MotionLoraError("INDEX_MISSING", p.name) from exc
    except (OSError, ValueError) as exc:
        if isinstance(exc, MotionLoraError):
            raise
        raise MotionLoraError("INDEX_UNREADABLE", p.name) from exc
    entries = data.get("collected") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise MotionLoraError("INDEX_MALFORMED", "missing 'collected' list")
    out: dict[str, dict[str, Any]] = {}
    for e in entries:
        if not isinstance(e, dict):
            continue
        slot = e.get("slot_id")
        if not (isinstance(slot, str) and slot.startswith(VIDEO_LORA_SLOT_PREFIX)):
            continue
        rel = e.get("relative_path")
        caps = _capabilities(e.get("capability"))
        if not isinstance(rel, str) or not rel or not (caps & VIDEO_CAPABILITIES):
            raise MotionLoraError("INDEX_MALFORMED", f"slot {slot} lacks path or video capability")
        if slot in out:
            raise MotionLoraError("INDEX_MALFORMED", f"duplicate slot {slot}")
        out[slot] = {
            "relative_path": rel,
            "capability": sorted(caps),
            "restricted": "NSFW" in str(e.get("manifest_entry", "")),
            "kind": "distill" if slot in DISTILL_SLOTS else "motion",
        }
    if not out:
        raise MotionLoraError("NO_VIDEO_LORAS", "index has no h3 video lora slots")
    return out


def _safe_file(models_root: Path, rel: str) -> Path:
    rp = Path(rel)
    if rp.is_absolute() or ".." in rp.parts:
        raise MotionLoraError("PATH_FORBIDDEN", rel)
    f = models_root / rp
    if not f.is_file():
        raise MotionLoraError("LORA_FILE_MISSING", rel)
    try:
        f.resolve().relative_to(models_root.resolve())
    except ValueError as exc:
        raise MotionLoraError("PATH_FORBIDDEN", rel) from exc
    return f


def resolve_camera_move(
    move: Any,
    index_path: str | Path,
    *,
    bindings: Mapping[str, str | None] | None = None,
    models_root: str | Path | None = None,
    allow_restricted: bool = False,
) -> dict[str, Any]:
    """解析運鏡類型 → ``{move, mode, slot_id, path}``；``mode`` 為 prompt_only 或 lora。"""
    if move not in CAMERA_MOVES:
        raise MotionLoraError("UNKNOWN_CAMERA_MOVE", repr(move))
    table = DEFAULT_CAMERA_MOVE_BINDINGS if bindings is None else bindings
    if not isinstance(table, Mapping):
        raise MotionLoraError("INVALID_BINDINGS", "bindings must be a mapping")
    for k in table:
        if k not in CAMERA_MOVES:
            raise MotionLoraError("UNKNOWN_CAMERA_MOVE", f"binding for {k!r}")
    slot = table.get(move)
    if slot is None:
        return {"move": move, "mode": "prompt_only", "slot_id": None, "path": None}
    loras = load_video_loras(index_path)
    if slot not in loras:
        raise MotionLoraError("LORA_SLOT_UNKNOWN", str(slot))
    info = loras[slot]
    if info["restricted"] and not allow_restricted:
        raise MotionLoraError("LORA_RESTRICTED", f"{slot} is restricted; explicit allow_restricted required")
    root = Path(models_root) if models_root is not None else Path(index_path).resolve().parent
    f = _safe_file(root, info["relative_path"])
    return {"move": move, "mode": "lora", "slot_id": slot, "path": str(f)}
