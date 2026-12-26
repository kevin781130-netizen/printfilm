"""K05-B｜攝影語言 Enum（11 景別＋14 運鏡）、純 Python FOV/DOF 計算與連戲／軸線檢查器。

設計原則：
- 純 Python 標準庫＋`math`，零新第三方依賴，不碰 DB / GPU / 框架。
- 純函式檢查：絕不修改輸入鏡頭資料。
- 涵蓋：180° 軸線（`AXIS_180`）、畫面方向（`SCREEN_DIRECTION`）、視線匹配（`EYELINE_MISMATCH`）、
  正反打一致性（`SHOT_REVERSE_SHOT_BREAK`）、動作銜接（`MATCH_ON_ACTION_BREAK`）、空間連續（`SPATIAL_CONTINUITY_BREAK`）。
- 支援導演故意跨軸創作例外（`crossing_exception=True` 且非空 `crossing_reason` 放行記為 `info`/waived；
  無理由僅設 True 一律 fail-closed 維持 `error`）。
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum
from typing import Any, Mapping, Sequence


class ShotSize(str, Enum):
    """11 種標準景別。"""

    EXTREME_WIDE = "extreme_wide"
    WIDE = "wide"
    FULL = "full"
    MEDIUM_WIDE = "medium_wide"
    MEDIUM = "medium"
    MEDIUM_CLOSE_UP = "medium_close_up"
    CLOSE_UP = "close_up"
    EXTREME_CLOSE_UP = "extreme_close_up"
    INSERT = "insert"
    POV = "pov"
    OTS = "ots"


class CameraMovement(str, Enum):
    """15 值涵蓋 14 類運鏡（rack_focus 與 follow_focus 同屬「調焦」一類、分开保留兩值；
    完整包含 Dolly In/Out、Rack Focus 與 Follow Focus）。"""

    PAN = "pan"
    TILT = "tilt"
    DOLLY_IN = "dolly_in"
    DOLLY_OUT = "dolly_out"
    TRUCK = "truck"
    TRACKING = "tracking"
    ORBIT = "orbit"
    CRANE = "crane"
    JIB = "jib"
    ZOOM = "zoom"
    HANDHELD = "handheld"
    STEADICAM = "steadicam"
    WHIP_PAN = "whip_pan"
    RACK_FOCUS = "rack_focus"
    FOLLOW_FOCUS = "follow_focus"


class CinematographyError(ValueError):
    """攝影參數或規則檢查輸入錯誤；`code` 為穩定錯誤碼。"""

    def __init__(self, code: str, message: str, *, details: Any = None) -> None:
        self.code = code
        self.details = details
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True)
class CinematographyViolation:
    """連戲與攝影規則檢查結果。"""

    code: str
    severity: str
    evidence: dict[str, Any]
    shot_a_id: str
    shot_b_id: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "severity": self.severity,
            "evidence": dict(self.evidence),
            "shot_a_id": self.shot_a_id,
            "shot_b_id": self.shot_b_id,
        }


def _require_positive_finite(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CinematographyError("INVALID_OPTICS_PARAM", f"{name} must be a positive finite number")
    num = float(value)
    if not math.isfinite(num) or num <= 0.0:
        raise CinematographyError("INVALID_OPTICS_PARAM", f"{name} must be > 0 and finite, got {value!r}")
    return num


def compute_horizontal_fov_deg(focal_mm: float, sensor_width_mm: float = 36.0) -> float:
    """計算水平視角（度）。全片幅 36mm 搭配 50mm 鏡頭約為 39.60°。"""
    f = _require_positive_finite(focal_mm, "focal_mm")
    sw = _require_positive_finite(sensor_width_mm, "sensor_width_mm")
    return 2.0 * math.degrees(math.atan(sw / (2.0 * f)))


def compute_dof_approx(
    focal_mm: float,
    aperture: float,
    focus_distance_m: float,
    coc_mm: float = 0.03,
) -> dict[str, float]:
    """薄透鏡景深近似計算（公尺）：回傳 hyperfocal_m、near_m、far_m、total_dof_m。"""
    f = _require_positive_finite(focal_mm, "focal_mm")
    n = _require_positive_finite(aperture, "aperture")
    dist_m = _require_positive_finite(focus_distance_m, "focus_distance_m")
    c = _require_positive_finite(coc_mm, "coc_mm")

    s_mm = dist_m * 1000.0
    if s_mm <= f:
        raise CinematographyError(
            "INVALID_OPTICS_PARAM",
            f"focus_distance_m ({dist_m}m) must exceed focal_mm ({f}mm)",
        )

    h_mm = (f * f) / (n * c) + f
    near_mm = (h_mm * s_mm) / (h_mm + (s_mm - f))
    if s_mm >= h_mm:
        far_m = math.inf
        total_dof_m = math.inf
    else:
        far_mm = (h_mm * s_mm) / (h_mm - (s_mm - f))
        far_m = far_mm / 1000.0
        total_dof_m = (far_mm - near_mm) / 1000.0

    return {
        "hyperfocal_m": h_mm / 1000.0,
        "near_m": near_mm / 1000.0,
        "far_m": far_m,
        "total_dof_m": total_dof_m,
    }


def _get(shot: Any, key: str, default: Any = None) -> Any:
    if isinstance(shot, Mapping):
        return shot.get(key, default)
    return getattr(shot, key, default)


# ---------------------------------------------------------------------------
# K05-FIX：ShotContract（camera.axis.* 巢狀）→ 檢查器扁平輸入之單一對映
#
# 背景（K05_CLAUDE_FINAL_REVIEW §2）：K05-B 檢查器原本只讀頂層扁平鍵；K05-A 契約把
# screen_direction／crossing_exception／crossing_reason／line_of_action_deg 放在
# camera.axis.* 巢狀，導致真實 ShotContract 送進檢查器「偵測不到任何違規」（fail-open）。
# 本對映函式為兩世界的單一橋接；契約缺少 axis_side／eyeline／subject_id／target_id 欄位
# （本次不強補契約 schema），其合規載體為 ShotContract.extensions 字典或呼叫端扁平 dict。
# ---------------------------------------------------------------------------

_FLAT_CINEMA_KEYS: tuple[str, ...] = (
    "shot_id", "scene_id", "shot_size",
    "axis_side", "eyeline", "subject_id", "target_id", "is_reverse_shot",
    "action_id", "action_progress", "character_positions", "allow_spatial_jump",
    "camera_pos", "subject_a_pos", "subject_b_pos",
    "screen_direction", "crossing_exception", "crossing_reason",
)

_AXIS_KEYS: tuple[str, ...] = (
    "screen_direction", "crossing_exception", "crossing_reason", "line_of_action_deg",
)

# 兩個同名 ShotSize enum 值不同（K05-B "ots" vs 契約 "over_the_shoulder"）→ 正規化為契約口徑
_SHOT_SIZE_CANONICAL: dict[str, str] = {"ots": "over_the_shoulder"}


def _enum_to_str(value: Any) -> Any:
    return value.value if isinstance(value, Enum) else value


def _pydantic_extras(obj: Any) -> dict[str, Any]:
    """pydantic `extra="allow"` 的額外欄位（model_extra）；非 pydantic／無 extras → {}。"""
    extras = getattr(obj, "model_extra", None)
    return dict(extras) if isinstance(extras, Mapping) else {}


def extract_cinematography_input(shot: Any) -> dict[str, Any]:
    """把镜头資料（真實 ShotContract／任意物件／扁平 dict）對映成檢查器可读的扁平 dict。

    **永不修改輸入、永不擲錯**（缺欄回 None 由檢查器跳过）。規則：
    - 扁平 dict／Mapping：淺拷貝原樣保留（既有呼叫端行为不变）；
    - 物件（ShotContract 等）：讀頂層攝影鍵＋pydantic extras＋`extensions` 字典
      （契約外欄位 axis_side／eyeline／subject_id／target_id 等的合規載體）；
    - `camera.axis.*` 巢狀（pydantic 属性或嵌套 dict 皆可）攤平到頂層鍵；
      **頂層既有鍵优先**（flat dict 呼叫端不被巢狀覆盖）；
    - enum → 字串值；`shot_size` 正規化：`"ots"` → `"over_the_shoulder"`（兩 enum 等價）。
    """
    out: dict[str, Any] = {}
    if shot is None:
        return out

    if isinstance(shot, Mapping):
        out.update(dict(shot))  # 淺拷貝；不修改原 dict
        container: Any = shot
    else:
        container = shot
        for key in _FLAT_CINEMA_KEYS:
            value = getattr(shot, key, None)
            if value is not None:
                out[key] = _enum_to_str(value)
        for key, value in _pydantic_extras(shot).items():
            out.setdefault(key, value)
        # ShotContract.extensions（dict）：契約外檢查器欄位的合規載體
        extensions = getattr(shot, "extensions", None)
        if isinstance(extensions, Mapping):
            for key in _FLAT_CINEMA_KEYS:
                if key in extensions and out.get(key) is None:
                    out[key] = _enum_to_str(extensions[key])

    # camera.axis.* 巢狀（属性或 dict；camera 本身也可能带 extras/巢狀 dict）
    camera = out.get("camera")
    if camera is None and not isinstance(shot, Mapping):
        camera = getattr(shot, "camera", None)
    if camera is not None:
        axis = camera.get("axis") if isinstance(camera, Mapping) else getattr(camera, "axis", None)
        if axis is not None:
            axis_map = dict(axis) if isinstance(axis, Mapping) else {
                key: _enum_to_str(getattr(axis, key))
                for key in _AXIS_KEYS if getattr(axis, key, None) is not None
            }
            for key, value in axis_map.items():
                if value is not None:
                    out.setdefault(key, value)
            # Camera 模型自身的 extras（extra="allow"）
            if not isinstance(camera, Mapping):
                for key, value in _pydantic_extras(camera).items():
                    out.setdefault(key, value)

    # shot_size 兩 enum 等價正規化（ots ↔ over_the_shoulder）
    shot_size = out.get("shot_size")
    if shot_size is not None:
        normalized = _enum_to_str(shot_size)
        if isinstance(normalized, str):
            out["shot_size"] = _SHOT_SIZE_CANONICAL.get(normalized.strip().lower(), normalized)
    return out


def _axis_side_for_shot(shot: Any) -> str | None:
    explicit = _get(shot, "axis_side")
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip().lower()
    cam = _get(shot, "camera_pos")
    subj_a = _get(shot, "subject_a_pos")
    subj_b = _get(shot, "subject_b_pos")
    if cam is None or subj_a is None or subj_b is None:
        return None
    ax, ay = float(subj_a[0]), float(subj_a[1])
    bx, by = float(subj_b[0]), float(subj_b[1])
    cx, cy = float(cam[0]), float(cam[1])
    cross = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
    if abs(cross) <= 1e-9:
        return "on_axis"
    return "left" if cross > 0.0 else "right"


def _opposite_eyeline(eyeline: str) -> str | None:
    if eyeline == "screen_left":
        return "screen_right"
    if eyeline == "screen_right":
        return "screen_left"
    return None


def _is_mutual_reverse_pair(shot_a: Any, shot_b: Any) -> bool:
    sa, ta = _get(shot_a, "subject_id"), _get(shot_a, "target_id")
    sb, tb = _get(shot_b, "subject_id"), _get(shot_b, "target_id")
    if sa and ta and sb and tb and sa == tb and sb == ta and sa != sb:
        return True
    return bool(_get(shot_a, "is_reverse_shot")) and bool(_get(shot_b, "is_reverse_shot"))


def evaluate_shot_pair_cinematography(
    shot_a: Mapping[str, Any] | Any,
    shot_b: Mapping[str, Any] | Any,
    *,
    max_spatial_jump_m: float = 3.0,
) -> list[CinematographyViolation]:
    """檢查相鄰兩鏡的 180° 軸線、畫面方向、視線、正反打、動作銜接與空間連續性。

    K05-FIX：入口自動经 ``extract_cinematography_input`` 對映——直接喂入兩個真實
    ShotContract（camera.axis.* 巢狀）即可偵測 SCREEN_DIRECTION／AXIS_180／crossing
    豁免與拒絕；扁平 dict 呼叫端行为不变（extract 为冪等淺拷貝）。
    """
    shot_a = extract_cinematography_input(shot_a)
    shot_b = extract_cinematography_input(shot_b)
    shot_a_id = str(_get(shot_a, "shot_id") or "shot_a")
    shot_b_id = str(_get(shot_b, "shot_id") or "shot_b")

    # 跨場切場不做同場連戲檢核
    scene_a, scene_b = _get(shot_a, "scene_id"), _get(shot_b, "scene_id")
    if scene_a is not None and scene_b is not None and scene_a != scene_b:
        return []

    violations: list[CinematographyViolation] = []

    # 1. 180° 軸線檢查（支援導演故意跨軸創作例外）
    side_a = _axis_side_for_shot(shot_a)
    side_b = _axis_side_for_shot(shot_b)
    crossed_axis = (
        side_a in {"left", "right"}
        and side_b in {"left", "right"}
        and side_a != side_b
    )
    if crossed_axis:
        exc_flag = bool(_get(shot_b, "crossing_exception", False))
        exc_reason = str(_get(shot_b, "crossing_reason") or "").strip()
        if exc_flag and exc_reason:
            violations.append(
                CinematographyViolation(
                    code="AXIS_180",
                    severity="info",
                    evidence={
                        "side_a": side_a,
                        "side_b": side_b,
                        "waived": True,
                        "crossing_reason": exc_reason,
                    },
                    shot_a_id=shot_a_id,
                    shot_b_id=shot_b_id,
                )
            )
        else:
            violations.append(
                CinematographyViolation(
                    code="AXIS_180",
                    severity="error",
                    evidence={
                        "side_a": side_a,
                        "side_b": side_b,
                        "waived": False,
                        "reason_missing": exc_flag and not exc_reason,
                    },
                    shot_a_id=shot_a_id,
                    shot_b_id=shot_b_id,
                )
            )

    # 2. Screen Direction（畫面移動方向一致性）
    dir_a = _get(shot_a, "screen_direction")
    dir_b = _get(shot_b, "screen_direction")
    if (
        isinstance(dir_a, str)
        and isinstance(dir_b, str)
        and dir_a in {"left_to_right", "right_to_left"}
        and dir_b in {"left_to_right", "right_to_left"}
        and dir_a != dir_b
    ):
        violations.append(
            CinematographyViolation(
                code="SCREEN_DIRECTION",
                severity="error",
                evidence={"direction_a": dir_a, "direction_b": dir_b},
                shot_a_id=shot_a_id,
                shot_b_id=shot_b_id,
            )
        )

    # 3. Eyeline Match & 4. Shot-Reverse-Shot 一致性
    mutual_reverse = _is_mutual_reverse_pair(shot_a, shot_b)
    eye_a = _get(shot_a, "eyeline")
    eye_b = _get(shot_b, "eyeline")
    if mutual_reverse and isinstance(eye_a, str) and isinstance(eye_b, str):
        expected_b = _opposite_eyeline(eye_a)
        if expected_b is not None and eye_b != expected_b:
            violations.append(
                CinematographyViolation(
                    code="EYELINE_MISMATCH",
                    severity="error",
                    evidence={"eyeline_a": eye_a, "eyeline_b": eye_b, "expected_b": expected_b},
                    shot_a_id=shot_a_id,
                    shot_b_id=shot_b_id,
                )
            )

    if mutual_reverse and (
        crossed_axis
        or (isinstance(eye_a, str) and isinstance(eye_b, str) and _opposite_eyeline(eye_a) not in {None, eye_b})
    ):
        # 若跨軸已具備合法導演例外且視線匹配，不額外報正反打破裂
        has_valid_exc = bool(_get(shot_b, "crossing_exception", False)) and bool(
            str(_get(shot_b, "crossing_reason") or "").strip()
        )
        eyeline_broken = (
            isinstance(eye_a, str) and isinstance(eye_b, str) and _opposite_eyeline(eye_a) not in {None, eye_b}
        )
        if eyeline_broken or (crossed_axis and not has_valid_exc):
            violations.append(
                CinematographyViolation(
                    code="SHOT_REVERSE_SHOT_BREAK",
                    severity="error",
                    evidence={
                        "crossed_axis": crossed_axis,
                        "eyeline_a": eye_a,
                        "eyeline_b": eye_b,
                    },
                    shot_a_id=shot_a_id,
                    shot_b_id=shot_b_id,
                )
            )

    # 5. Match on Action（動作銜接連續性）
    act_a = _get(shot_a, "action_id")
    act_b = _get(shot_b, "action_id")
    prog_a = _get(shot_a, "action_progress")
    prog_b = _get(shot_b, "action_progress")
    if act_a is not None and act_b is not None and act_a == act_b:
        if isinstance(prog_a, (int, float)) and isinstance(prog_b, (int, float)):
            if float(prog_b) + 1e-6 < float(prog_a):
                violations.append(
                    CinematographyViolation(
                        code="MATCH_ON_ACTION_BREAK",
                        severity="error",
                        evidence={
                            "action_id": act_a,
                            "progress_a": float(prog_a),
                            "progress_b": float(prog_b),
                        },
                        shot_a_id=shot_a_id,
                        shot_b_id=shot_b_id,
                    )
                )

    # 6. 空間與人物位置連續性（防瞬移）
    pos_a = _get(shot_a, "character_positions")
    pos_b = _get(shot_b, "character_positions")
    if (
        isinstance(pos_a, Mapping)
        and isinstance(pos_b, Mapping)
        and not bool(_get(shot_b, "allow_spatial_jump", False))
    ):
        for char_id in sorted(set(pos_a.keys()) & set(pos_b.keys())):
            pa, pb = pos_a[char_id], pos_b[char_id]
            dx = float(pb[0]) - float(pa[0])
            dy = float(pb[1]) - float(pa[1])
            dist = math.hypot(dx, dy)
            if dist > max_spatial_jump_m:
                violations.append(
                    CinematographyViolation(
                        code="SPATIAL_CONTINUITY_BREAK",
                        severity="error",
                        evidence={
                            "character_id": char_id,
                            "distance_m": round(dist, 4),
                            "max_spatial_jump_m": max_spatial_jump_m,
                        },
                        shot_a_id=shot_a_id,
                        shot_b_id=shot_b_id,
                    )
                )

    return violations


def evaluate_sequence_cinematography(
    shots: Sequence[Mapping[str, Any] | Any],
    *,
    max_spatial_jump_m: float = 3.0,
) -> list[CinematographyViolation]:
    """逐對檢查連續鏡頭序列的攝影與連戲規則，不修改輸入。"""
    all_violations: list[CinematographyViolation] = []
    for idx in range(len(shots) - 1):
        all_violations.extend(
            evaluate_shot_pair_cinematography(
                shots[idx],
                shots[idx + 1],
                max_spatial_jump_m=max_spatial_jump_m,
            )
        )
    return all_violations


__all__ = [
    "CameraMovement",
    "CinematographyError",
    "CinematographyViolation",
    "ShotSize",
    "compute_dof_approx",
    "compute_horizontal_fov_deg",
    "evaluate_sequence_cinematography",
    "evaluate_shot_pair_cinematography",
    "extract_cinematography_input",
]
