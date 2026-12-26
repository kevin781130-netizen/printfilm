"""H3-P0-A2｜高密短劇分鏡節奏契約 ＋ 封禁靜圖 PPT 降級（純 stdlib、fail-closed）。

兩個獨立閘門，皆回傳可序列化報告，違規一律拋 :class:`PacingError`（帶 ``code``）：

* :func:`validate_pacing`：單鏡硬上限、預設節奏帶、鏡數區間、開頭 3 秒鉤子、
  連續對白鏡必須交替景別／正反打。
* :func:`validate_motion_plan`：人物／動作鏡必走真實 I2V/FL2VA；Ken Burns 靜圖
  只准純空鏡且單鏡 ≤ 3.0 秒、整片佔比 ≤ 10%；:func:`assert_no_silent_downgrade`
  禁止把已請求的真實影片生成靜默降成靜圖。

本模組不做任何生成、不碰 GPU，也不修改合成層（ffmpeg_compose）。
"""
from __future__ import annotations

import math
from typing import Any, Iterable, Mapping

# --- 節奏常數 ---------------------------------------------------------------
SHOT_MIN_SEC = 2.5            # 預設節奏帶下限（帶外但 ≤ 硬上限 → 軟違規，記入報告）
SHOT_MAX_DEFAULT_SEC = 4.0    # 預設節奏帶上限
SHOT_HARD_MAX_SEC = 5.0       # 硬上限（> 此值 fail-closed）
HOOK_WINDOW_SEC = 3.0         # 鉤子必須在此時間內「開始」
MIN_AVG_SHOT_SEC = 3.0        # 鏡數區間：avg 3.0–4.0 秒（120 秒 → 30–40 鏡）
MAX_AVG_SHOT_SEC = 4.0
MAX_SHOTS = 2000

# --- 動態／靜圖常數 -----------------------------------------------------------
REAL_VIDEO_RENDERS = frozenset({"i2v", "fl2va", "ref2va"})
STILL_RENDER = "ken_burns"
KEN_BURNS_MAX_SHOT_SEC = 3.0
STILL_RATIO_MAX = 0.10

SHOT_SIZES = frozenset({"wide", "full", "medium", "over_shoulder", "close", "extreme_close", "insert"})


class PacingError(ValueError):
    """節奏／動態規則違反；``code`` 為機器可讀代碼，``details`` 為證據。"""

    def __init__(self, code: str, message: str, details: Any = None) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.details = details


def _num(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PacingError("INVALID_NUMBER", f"{name} must be a number, got {type(value).__name__}")
    try:
        f = float(value)
    except OverflowError as exc:
        raise PacingError("INVALID_NUMBER", f"{name} out of range") from exc
    if not math.isfinite(f):
        raise PacingError("INVALID_NUMBER", f"{name} must be finite")
    return f


def _shots(shots: Any) -> list[Mapping[str, Any]]:
    if isinstance(shots, (str, bytes, Mapping)) or not isinstance(shots, Iterable):
        raise PacingError("INVALID_SHOTS", "shots must be a list of mappings")
    out = list(shots)
    if not out:
        raise PacingError("EMPTY_SHOTS", "at least one shot is required")
    if len(out) > MAX_SHOTS:
        raise PacingError("TOO_MANY_SHOTS", f"{len(out)} shots exceeds {MAX_SHOTS}")
    for i, s in enumerate(out):
        if not isinstance(s, Mapping):
            raise PacingError("INVALID_SHOTS", f"shot[{i}] must be a mapping")
    return out


def _duration(shot: Mapping[str, Any], idx: int) -> float:
    if "duration_sec" not in shot:
        raise PacingError("MISSING_FIELD", f"shot[{idx}] lacks duration_sec")
    d = _num(shot["duration_sec"], f"shot[{idx}].duration_sec")
    if d <= 0:
        raise PacingError("INVALID_NUMBER", f"shot[{idx}].duration_sec must be > 0")
    return d


def expected_shot_count_range(total_sec: float) -> tuple[int, int]:
    """目標總長對應的鏡數區間（avg 3.0–4.0 秒；120 秒 → 30–40 鏡）。"""
    t = _num(total_sec, "total_sec")
    if t <= 0:
        raise PacingError("INVALID_NUMBER", "total_sec must be > 0")
    return math.ceil(t / MAX_AVG_SHOT_SEC), math.floor(t / MIN_AVG_SHOT_SEC)


def validate_pacing(shots: Any, *, target_total_sec: Any = None) -> dict[str, Any]:
    """驗證分鏡節奏；違規拋 :class:`PacingError`，通過回傳報告。"""
    items = _shots(shots)
    durations = [_duration(s, i) for i, s in enumerate(items)]

    too_long = [i for i, d in enumerate(durations) if d > SHOT_HARD_MAX_SEC]
    if too_long:
        raise PacingError(
            "SHOT_TOO_LONG",
            f"shots {too_long} exceed hard max {SHOT_HARD_MAX_SEC}s",
            {"shots": too_long, "max_sec": SHOT_HARD_MAX_SEC},
        )
    soft = [i for i, d in enumerate(durations) if d < SHOT_MIN_SEC or d > SHOT_MAX_DEFAULT_SEC]

    total = sum(durations)
    if target_total_sec is not None:
        lo, hi = expected_shot_count_range(target_total_sec)
        if not lo <= len(items) <= hi:
            raise PacingError(
                "SHOT_COUNT_OUT_OF_RANGE",
                f"{len(items)} shots for {target_total_sec}s target; expected {lo}-{hi}",
                {"count": len(items), "min": lo, "max": hi},
            )

    # 鉤子：必須有鏡頭在 3 秒內「開始」且標記 hook。
    start = 0.0
    hook_ok = False
    for s, d in zip(items, durations):
        if start < HOOK_WINDOW_SEC and s.get("hook") is True:
            hook_ok = True
            break
        start += d
        if start >= HOOK_WINDOW_SEC:
            break
    if not hook_ok:
        raise PacingError("HOOK_MISSING", f"no hook shot starts within the first {HOOK_WINDOW_SEC}s")

    # 對白鏡：連續對白鏡不得景別與正反打側別皆相同。
    for i in range(1, len(items)):
        a, b = items[i - 1], items[i]
        if a.get("dialogue") is True and b.get("dialogue") is True:
            size_a, size_b = a.get("shot_size"), b.get("shot_size")
            for k, sz in ((i - 1, size_a), (i, size_b)):
                if sz not in SHOT_SIZES:
                    raise PacingError("INVALID_SHOT_SIZE", f"shot[{k}].shot_size {sz!r} is not recognised")
            if size_a == size_b and a.get("side") == b.get("side"):
                raise PacingError(
                    "DIALOGUE_NO_ALTERNATION",
                    f"consecutive dialogue shots {i - 1},{i} repeat the same size and side",
                    {"shots": [i - 1, i]},
                )

    return {
        "ok": True,
        "shot_count": len(items),
        "total_sec": round(total, 3),
        "soft_violations": soft,
    }


def validate_motion_plan(shots: Any) -> dict[str, Any]:
    """驗證生成方式：封禁靜圖 PPT；違規拋 :class:`PacingError`。"""
    items = _shots(shots)
    total = 0.0
    still = 0.0
    for i, s in enumerate(items):
        d = _duration(s, i)
        total += d
        render = s.get("render")
        if render in REAL_VIDEO_RENDERS:
            continue
        if render != STILL_RENDER:
            raise PacingError("UNKNOWN_RENDER", f"shot[{i}].render {render!r} is not allowed")
        if s.get("has_character") is not False or s.get("has_action") is not False:
            raise PacingError(
                "STILL_ON_CHARACTER_SHOT",
                f"shot[{i}] with character/action must use real I2V/FL2VA, not {STILL_RENDER}",
            )
        if s.get("empty_plate") is not True:
            raise PacingError("STILL_NOT_EMPTY_PLATE", f"shot[{i}] still image is only allowed for empty plates")
        if d > KEN_BURNS_MAX_SHOT_SEC:
            raise PacingError(
                "STILL_TOO_LONG",
                f"shot[{i}] still lasts {d}s > {KEN_BURNS_MAX_SHOT_SEC}s",
            )
        still += d
    ratio = still / total
    if ratio > STILL_RATIO_MAX:
        raise PacingError(
            "STILL_RATIO_EXCEEDED",
            f"still-image share {ratio:.1%} exceeds {STILL_RATIO_MAX:.0%}",
            {"ratio": ratio},
        )
    return {"ok": True, "total_sec": round(total, 3), "still_sec": round(still, 3), "still_ratio": ratio}


def assert_no_silent_downgrade(requested: Any, actual: Any) -> None:
    """已請求真實影片生成卻實際落到靜圖 → 拋錯（禁止靜默降級成 PPT）。"""
    if requested in REAL_VIDEO_RENDERS and actual not in REAL_VIDEO_RENDERS:
        raise PacingError(
            "SILENT_DOWNGRADE",
            f"requested {requested!r} but produced {actual!r}; refusing silent downgrade",
        )


# --- H3-REF2VA-B1｜MiniMax-H3 Ref2VA 單元節奏（雙軌：與上方高密快切並存） -----------
REF2VA_FPS = 24
REF2VA_UNIT_MIN_SEC = 5.0
REF2VA_UNIT_MAX_SEC = 15.0
REF2VA_RECOMMENDED_SEC = (10, 12, 15)
REF2VA_INNER_SHOTS_MIN = 2
REF2VA_INNER_SHOTS_MAX = 5
REF2VA_MAX_CAMERA_MOVES = 1
REF2VA_CHAIN_REANCHOR_AFTER = 3


def _int(value: Any, name: str) -> int:
    if type(value) is not int:
        raise PacingError("INVALID_NUMBER", f"{name} must be an int, got {type(value).__name__}")
    return value


def is_legal_ref2va_frames(frames: Any) -> bool:
    """24fps 合法幀數：``17*k + 5``（k ≥ 1）。"""
    return type(frames) is int and frames >= 22 and (frames - 5) % 17 == 0


def snap_ref2va_frames(seconds: Any) -> int:
    """依秒數向上吸附至最小合法 ``17k+5`` 幀數；超過 15.0 秒 fail-closed。"""
    s = _num(seconds, "seconds")
    if s <= 0:
        raise PacingError("INVALID_NUMBER", "seconds must be > 0")
    if s > REF2VA_UNIT_MAX_SEC:
        raise PacingError("UNIT_TOO_LONG", f"{s}s exceeds Ref2VA max {REF2VA_UNIT_MAX_SEC}s")
    need = math.ceil(round(s * REF2VA_FPS, 6))
    k = max(1, math.ceil((need - 5) / 17))
    return 17 * k + 5


def validate_ref2va_unit_pacing(unit: Any) -> dict[str, Any]:
    """驗證單一 Ref2VA 文戲單元；違規拋 :class:`PacingError`。

    unit 欄位：``duration_sec``、``frames``、``shots``（2–5 個內切鏡，每鏡
    ``camera_moves`` 為 ≤1 條字串、``reverse_shot``/``continues_prev_video`` 為 bool）、
    ``chain_depth``（連續鏈式續接段數，int ≥ 0）、``reanchored_face_lock``（bool）。
    """
    if not isinstance(unit, Mapping):
        raise PacingError("INVALID_UNIT", "unit must be a mapping")
    for key in ("duration_sec", "frames", "shots"):
        if key not in unit:
            raise PacingError("MISSING_FIELD", f"unit lacks {key}")
    d = _num(unit["duration_sec"], "unit.duration_sec")
    if not REF2VA_UNIT_MIN_SEC <= d <= REF2VA_UNIT_MAX_SEC:
        raise PacingError(
            "UNIT_DURATION_OUT_OF_RANGE",
            f"unit lasts {d}s; Ref2VA requires {REF2VA_UNIT_MIN_SEC}-{REF2VA_UNIT_MAX_SEC}s",
        )
    frames = _int(unit["frames"], "unit.frames")
    if not is_legal_ref2va_frames(frames):
        raise PacingError("ILLEGAL_FRAME_COUNT", f"{frames} frames is not 17k+5")
    if frames != snap_ref2va_frames(d):
        raise PacingError(
            "FRAME_DURATION_MISMATCH",
            f"{frames} frames does not match {d}s (expected {snap_ref2va_frames(d)})",
        )
    shots = unit["shots"]
    if isinstance(shots, (str, bytes, Mapping)) or not isinstance(shots, Iterable):
        raise PacingError("INVALID_SHOTS", "unit.shots must be a list")
    shots = list(shots)
    if not REF2VA_INNER_SHOTS_MIN <= len(shots) <= REF2VA_INNER_SHOTS_MAX:
        raise PacingError(
            "INNER_SHOT_COUNT_OUT_OF_RANGE",
            f"{len(shots)} inner shots; expected {REF2VA_INNER_SHOTS_MIN}-{REF2VA_INNER_SHOTS_MAX}",
        )
    for i, s in enumerate(shots):
        if not isinstance(s, Mapping):
            raise PacingError("INVALID_SHOTS", f"shot[{i}] must be a mapping")
        moves = s.get("camera_moves", [])
        if isinstance(moves, (str, bytes, Mapping)) or not isinstance(moves, (list, tuple)):
            raise PacingError("INVALID_CAMERA_MOVES", f"shot[{i}].camera_moves must be a list")
        if any(type(m) is not str or not m.strip() for m in moves):
            raise PacingError("INVALID_CAMERA_MOVES", f"shot[{i}].camera_moves must be non-empty strings")
        if len(moves) > REF2VA_MAX_CAMERA_MOVES:
            raise PacingError("TOO_MANY_CAMERA_MOVES", f"shot[{i}] has {len(moves)} camera moves (max 1)")
        for flag in ("reverse_shot", "continues_prev_video"):
            if flag in s and type(s[flag]) is not bool:
                raise PacingError("INVALID_FLAG", f"shot[{i}].{flag} must be bool")
        if s.get("reverse_shot") is True and s.get("continues_prev_video") is True:
            raise PacingError(
                "REVERSE_SHOT_MUST_HARD_CUT",
                f"shot[{i}] is a reverse shot and must hard-cut, not continue the previous video",
            )
    depth = _int(unit.get("chain_depth", 0), "unit.chain_depth")
    if depth < 0:
        raise PacingError("INVALID_NUMBER", "unit.chain_depth must be >= 0")
    reanchored = unit.get("reanchored_face_lock", False)
    if type(reanchored) is not bool:
        raise PacingError("INVALID_FLAG", "unit.reanchored_face_lock must be bool")
    if depth > REF2VA_CHAIN_REANCHOR_AFTER and not reanchored:
        raise PacingError(
            "CHAIN_REANCHOR_REQUIRED",
            f"chain depth {depth} > {REF2VA_CHAIN_REANCHOR_AFTER}; must re-anchor original face-lock images",
        )
    return {
        "ok": True,
        "duration_sec": d,
        "frames": frames,
        "inner_shots": len(shots),
        "recommended": int(d) in REF2VA_RECOMMENDED_SEC and float(int(d)) == d,
    }
