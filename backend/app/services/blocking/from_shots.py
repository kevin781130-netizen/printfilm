"""W4566：導演台分鏡（workspace.shots）→ 既有 blocking 契約（``schema.validate_spec``）。

純函式、stdlib、CPU。每個分鏡佔一段連續影格；人物位置與朝向跨鏡繼承（同一 scene_slot 內延續，
換場景槽則回到預設站位，``inherit_prev=True`` 可強制延續）；機位依景別／機位／運鏡推算。
座標慣例同 schema：yaw 0 面朝 +Y、正 yaw 逆時針；攝影機預設在 -Y 側朝 +Y 看。
輸出不含任何分鏡文字（旁白不進契約）。
"""
from __future__ import annotations

import math
import re
from typing import Any

from .schema import FPS, MAX_CHARACTERS, MAX_DURATION_SEC, MAX_KEYFRAMES

__all__ = ["ShotsConversionError", "shots_to_blocking_spec"]

# 景別 → (攝影機離焦點距離 m, 焦段 mm)
_SIZES = {
    "extreme_wide": (11.0, 18.0), "wide": (8.5, 24.0), "medium": (5.0, 35.0),
    "medium_close": (3.4, 50.0), "close_up": (2.2, 85.0), "extreme_close_up": (1.3, 100.0),
}
_SIZE_ALIAS = {"medium_close_up": "medium_close", "ecu": "extreme_close_up", "cu": "close_up",
               "long": "wide", "full": "wide", "mcu": "medium_close", "ws": "wide", "ms": "medium"}
# 機位 → (高度 m, pitch 度)
_ANGLES = {"eye_level": (1.5, 0.0), "low_angle": (0.6, 12.0), "high_angle": (3.0, -18.0),
           "overhead": (7.0, -60.0), "birds_eye": (7.0, -60.0)}
_COLORS = ["#e8a0a0", "#a0b8e8", "#a0e8b8", "#e8d8a0", "#c8a0e8", "#a0e0e0"]
WALK_M = 1.2
PAN_DEG = 8.0
SCENE = {"width_m": 12.0, "depth_m": 10.0}


class ShotsConversionError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


def _norm(value: Any, table: dict, alias: dict | None = None, default: str = "") -> str:
    key = re.sub(r"[\s\-]+", "_", str(value or "").strip().lower())
    key = (alias or {}).get(key, key)
    return key if key in table else default


def _formation(n: int) -> list[tuple[float, float, float]]:
    if n == 1:
        return [(0.0, 0.0, 180.0)]
    xs = [(-1.2 + 2.4 * i / (n - 1)) for i in range(n)]
    return [(round(x, 3), 0.0, -90.0 if x < -1e-9 else 90.0 if x > 1e-9 else 180.0) for x in xs]


def _unwrap(prev: float | None, value: float) -> float:
    if prev is None:
        return value
    return prev + ((value - prev + 180.0) % 360.0 - 180.0)


def _cast(workspace: dict) -> list[dict]:
    cast = [c for c in (workspace.get("cast") or []) if isinstance(c, dict) and c.get("id")]
    return cast


def _in_shot(shot: dict, cast: list[dict], lines: list[dict]) -> tuple[list[int], int | None]:
    """回傳 (在這一鏡的 cast 索引, 說話者索引或 None)。"""
    text = str(shot.get("narration") or "")
    idx = [i for i, c in enumerate(cast) if c.get("enabled", True) is not False and c.get("name") and str(c["name"]) in text]
    speaker = None
    for line in lines:
        slot = line.get("roleSlot") if isinstance(line, dict) else None
        if isinstance(slot, int) and 1 <= slot <= len(cast):
            speaker = slot - 1
            if speaker not in idx:
                idx.append(speaker)
            break
    if not idx:
        idx = [i for i, c in enumerate(cast) if c.get("enabled", True) is not False]
    return sorted(idx), speaker


def shots_to_blocking_spec(workspace: dict, shot_ids: list[str] | None = None) -> tuple[dict, list[dict]]:
    shots = [s for s in (workspace.get("shots") or []) if isinstance(s, dict) and s.get("id")]
    if shot_ids is not None:
        by_id = {s["id"]: s for s in shots}
        missing = [i for i in shot_ids if i not in by_id]
        if missing:
            raise ShotsConversionError("SHOT_NOT_FOUND", f"unknown shot ids: {missing}")
        shots = [by_id[i] for i in shot_ids]
    if not shots:
        raise ShotsConversionError("NO_SHOTS", "no shots to convert")
    cast = [c for c in _cast(workspace) if c.get("enabled", True) is not False][:MAX_CHARACTERS]
    if not cast:
        raise ShotsConversionError("NO_CAST", "cast is empty")
    frames = [max(2, int(round(float(s.get("duration_s") or 1) * FPS))) for s in shots]
    total = sum(frames)
    if total / FPS > MAX_DURATION_SEC:
        raise ShotsConversionError("SHOTS_TOO_LONG", f"selected shots total {total / FPS:.1f}s; limit is {MAX_DURATION_SEC:.0f}s")
    if 2 * len(shots) > MAX_KEYFRAMES:
        raise ShotsConversionError("TOO_MANY_SHOTS", f"at most {MAX_KEYFRAMES // 2} shots per preview")

    dialogues = workspace.get("dialogues") or {}
    home = _formation(len(cast))
    state = {i: list(home[i]) for i in range(len(cast))}            # [x, y, yaw] 跨鏡繼承
    char_paths: dict[int, list[dict]] = {i: [] for i in range(len(cast))}
    cam_path: list[dict] = []
    stages: list[dict] = []
    lens0: float | None = None
    prev_slot: Any = None
    f0 = 0
    for n, (shot, nframes) in enumerate(zip(shots, frames)):
        f1 = f0 + nframes - 1
        slot = shot.get("scene_slot")
        if n > 0 and slot != prev_slot and slot not in (None, 0) and prev_slot not in (None, 0) \
                and shot.get("inherit_prev") is not True:
            state = {i: list(home[i]) for i in range(len(cast))}      # 換場景槽：回預設站位
        prev_slot = slot
        lines = dialogues.get(shot["id"]) or []
        present, speaker = _in_shot(shot, cast, lines if isinstance(lines, list) else [])
        size = _norm(shot.get("shot_size"), _SIZES, _SIZE_ALIAS, "medium")
        dist, lens = _SIZES[size]
        height, pitch = _ANGLES[_norm(shot.get("camera_angle"), _ANGLES, None, "eye_level")]
        move = re.sub(r"[\s\-]+", "_", str(shot.get("camera_move") or "static").lower())
        walk = WALK_M if move == "track" else 0.0
        if move in ("push_in", "dolly_in", "zoom_in"):
            d0, d1 = dist, dist * 0.75
        elif move in ("pull_out", "dolly_out", "zoom_out"):
            d0, d1 = dist, dist * 1.25
        else:
            d0 = d1 = dist
        pan = PAN_DEG if move == "pan" else 0.0
        lens0 = lens if lens0 is None else lens0

        start = {i: list(state[i]) for i in state}
        end = {i: ([s[0], s[1] + walk, s[2]] if i in present else list(s)) for i, s in start.items()}

        def focus(pos: dict) -> tuple[float, float]:
            ids = [speaker] if speaker is not None else present
            return (sum(pos[i][0] for i in ids) / len(ids), sum(pos[i][1] for i in ids) / len(ids))

        for tag, frame, pos, d, yaw_off in (("s", f0, start, d0, -pan), ("e", f1, end, d1, pan)):
            fx, fy = focus(pos)
            cam_path.append({"frame": frame, "position": [round(fx, 3), round(fy - d, 3), height],
                             "yaw_deg": _unwrap(cam_path[-1]["yaw_deg"] if cam_path else None, yaw_off),
                             "pitch_deg": pitch})
            for i in range(len(cast)):
                path = char_paths[i]
                path.append({"frame": frame, "position": [round(pos[i][0], 3), round(pos[i][1], 3)],
                             "yaw_deg": _unwrap(path[-1]["yaw_deg"] if path else None, pos[i][2])})
        state = end
        stages.append({"shot_id": shot["id"], "shot_no": shot.get("shot_no"), "start_frame": f0, "end_frame": f1,
                       "shot_size": size, "lens_mm": lens, "characters": [cast[i]["id"] for i in present],
                       "focus": cast[speaker]["id"] if speaker is not None else None})
        f0 = f1 + 1

    spec = {
        "fps": FPS, "duration_sec": total / FPS, "scene": dict(SCENE),
        "characters": [{"id": str(c["id"]), "color": _COLORS[i % len(_COLORS)], "path": char_paths[i]}
                       for i, c in enumerate(cast)],
        "camera": {"lens_mm": lens0, "path": cam_path},
    }
    return spec, stages
