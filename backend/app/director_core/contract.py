"""KNIFE 01-A Shot Contract.

Downstream tasks (K01-B/C/D) depend on this importable interface:
- app.director_core.contract.DirectorMode (6 modes)
- nested submodels Camera, Lens, Lighting, Performance (extra="allow")
- app.director_core.contract.ShotContract with required
  shot_id / project_id / director_mode / revision and
  contract_version default "1.0"
- export_json_schema()
"""

import math
import re
from enum import Enum
from typing import Any

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_serializer,
    model_validator,
)


class DirectorMode(str, Enum):
    motion_comic = "motion_comic"
    live_action_drama = "live_action_drama"
    music_video = "music_video"
    social_short = "social_short"
    talking_head = "talking_head"
    commercial = "commercial"


# ---------------------------------------------------------------------------
# KNIFE 05-A：Camera / Lens 結構化 schema（相容擴充）
#
# 相容原則（K01 契約不得破壞）：
# - 子模型仍是 ``extra="allow"``：舊文件裡的任意鍵（``legacy_label``、``lens`` 字串等）原樣保留。
# - 新欄位全部 Optional、預設 None；**未設定的新欄位不會出現在 model_dump() 輸出**
#   （見 ``_CompactModel``），所以舊文件的 round-trip 輸出逐位不變。
# - 舊的 ``camera`` 字串（如 "medium_shot"）可經 ``camera_from_legacy`` 薄層正規化；
#   ``ShotContract.camera`` 也接受字串輸入（以前會直接驗證失敗，現在映射成 Camera）。
# - 景別／運鏡 enum 的值不在列舉內就拒絕（含錯字）；縮寫與常見寫法經 ``parse_shot_size`` /
#   ``parse_movement`` 正規化成標準值。
# 不含任何檢查器（180° 軸線、正反打等屬 K05-B），本檔只定義資料契約。
# ---------------------------------------------------------------------------


class ShotSize(str, Enum):
    extreme_wide = "extreme_wide"
    wide = "wide"
    full = "full"
    medium_wide = "medium_wide"
    medium = "medium"
    medium_close_up = "medium_close_up"
    close_up = "close_up"
    extreme_close_up = "extreme_close_up"
    insert = "insert"
    pov = "pov"
    over_the_shoulder = "over_the_shoulder"


class Movement(str, Enum):
    pan = "pan"
    tilt = "tilt"
    dolly_in = "dolly_in"
    dolly_out = "dolly_out"
    truck = "truck"
    tracking = "tracking"
    orbit = "orbit"
    crane = "crane"
    jib = "jib"
    zoom = "zoom"
    handheld = "handheld"
    steadicam = "steadicam"
    whip_pan = "whip_pan"
    rack_focus = "rack_focus"  # 計畫的「Rack／Follow Focus」合為一值


class DepthOfField(str, Enum):
    shallow = "shallow"
    medium = "medium"
    deep = "deep"


class CameraAngle(str, Enum):
    eye_level = "eye_level"
    low_angle = "low_angle"
    high_angle = "high_angle"
    dutch = "dutch"
    birds_eye = "birds_eye"
    worms_eye = "worms_eye"
    overhead = "overhead"


class ScreenDirection(str, Enum):
    left_to_right = "left_to_right"
    right_to_left = "right_to_left"
    toward_camera = "toward_camera"
    away_from_camera = "away_from_camera"
    neutral = "neutral"


_SHOT_SIZE_ALIASES = {
    "ews": "extreme_wide", "els": "extreme_wide", "extreme_long": "extreme_wide",
    "extreme_long_shot": "extreme_wide", "extreme_wide_shot": "extreme_wide",
    "ws": "wide", "ls": "wide", "wide_shot": "wide", "long_shot": "wide",
    "fs": "full", "full_shot": "full",
    "mws": "medium_wide", "medium_wide_shot": "medium_wide", "cowboy": "medium_wide",
    "ms": "medium", "medium_shot": "medium", "mid_shot": "medium",
    "mcu": "medium_close_up", "medium_closeup": "medium_close_up", "medium_close_up_shot": "medium_close_up",
    "cu": "close_up", "closeup": "close_up", "close": "close_up", "close_up_shot": "close_up",
    "ecu": "extreme_close_up", "extreme_closeup": "extreme_close_up", "extreme_close_up_shot": "extreme_close_up",
    "insert_shot": "insert",
    "point_of_view": "pov", "pov_shot": "pov",
    "ots": "over_the_shoulder", "over_shoulder": "over_the_shoulder", "over_the_shoulder_shot": "over_the_shoulder",
}
_MOVEMENT_ALIASES = {
    "dolly": None,  # 方向不明，不猜
    "push_in": "dolly_in", "push": "dolly_in", "pull_out": "dolly_out", "pull_back": "dolly_out",
    "track": "tracking", "tracking_shot": "tracking", "follow": "tracking",
    "whip": "whip_pan", "swish_pan": "whip_pan",
    "rack": "rack_focus", "follow_focus": "rack_focus", "focus_pull": "rack_focus", "pull_focus": "rack_focus",
    "zoom_in": "zoom", "zoom_out": "zoom",
    "orbit_shot": "orbit", "arc": "orbit",
    "hand_held": "handheld", "handheld_shot": "handheld",
}


def _norm_token(value: str) -> str:
    s = re.sub(r"[\s\-]+", "_", value.strip().lower())
    return re.sub(r"_+", "_", s).strip("_")


def _parse_enum(value: Any, enum_cls: type[Enum], aliases: dict[str, str | None], what: str) -> Any:
    if isinstance(value, enum_cls):
        return value
    if isinstance(value, bool) or not isinstance(value, str):
        raise ValueError(f"{what} must be a string, got {type(value).__name__}")
    tok = _norm_token(value)
    for member in enum_cls:
        if tok == member.value:
            return member
    mapped = aliases.get(tok)
    if mapped is not None:
        return enum_cls(mapped)
    raise ValueError(f"unknown {what}: {value!r}; allowed: {[m.value for m in enum_cls]}")


def parse_shot_size(value: Any) -> ShotSize:
    """標準值、縮寫（CU/MCU/OTS…）與常見寫法 → ``ShotSize``；不認得就 ``ValueError``。"""
    return _parse_enum(value, ShotSize, _SHOT_SIZE_ALIASES, "shot_size")


def parse_movement(value: Any) -> Movement:
    return _parse_enum(value, Movement, _MOVEMENT_ALIASES, "movement")


def _num(value: Any, name: str, lo: float, hi: float, *, lo_exclusive: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number, got {type(value).__name__}")
    f = float(value)
    if not math.isfinite(f):
        raise ValueError(f"{name} must be finite (NaN/Inf rejected)")
    if (f <= lo) if lo_exclusive else (f < lo):
        raise ValueError(f"{name}={f} must be {'>' if lo_exclusive else '>='} {lo}")
    if f > hi:
        raise ValueError(f"{name}={f} must be <= {hi}")
    return f + 0.0 if f != 0.0 else 0.0


class _CompactModel(BaseModel):
    """extra="allow"，且序列化時省略「從未設定且為 None」的宣告欄位。

    目的：舊文件 ``Camera.model_validate({"lens": "35mm"}).model_dump()`` 仍等於
    ``{"lens": "35mm"}``，K01 的 round-trip 與 adapter 契約不受新欄位影響。
    明確設定過的欄位（即使是 None）會保留。
    """

    model_config = ConfigDict(extra="allow")

    @model_serializer(mode="wrap")
    def _omit_unset_none(self, handler: Any) -> dict[str, Any]:
        data = handler(self)
        for key in list(data):
            if data[key] is None and key in type(self).model_fields and key not in self.model_fields_set:
                del data[key]
        return data


class CameraAxis(_CompactModel):
    """軸線資料（只存資料；180° 檢查器屬 K05-B）。"""

    line_of_action_deg: float | None = None
    screen_direction: ScreenDirection | None = None
    crossing_exception: bool | None = None
    crossing_reason: str | None = None

    @field_validator("line_of_action_deg", mode="before")
    @classmethod
    def _v_line(cls, v: Any) -> Any:
        return None if v is None else _num(v, "line_of_action_deg", -360.0, 360.0)

    @field_validator("screen_direction", mode="before")
    @classmethod
    def _v_dir(cls, v: Any) -> Any:
        if v is None or isinstance(v, ScreenDirection):
            return v
        if isinstance(v, str):
            return _norm_token(v)
        raise ValueError("screen_direction must be a string")

    @field_validator("crossing_exception", mode="before")
    @classmethod
    def _v_exc(cls, v: Any) -> Any:
        if v is not None and not isinstance(v, bool):
            raise ValueError("crossing_exception must be a bool")
        return v

    @field_validator("crossing_reason", mode="before")
    @classmethod
    def _v_reason(cls, v: Any) -> Any:
        if v is None:
            return None
        if not isinstance(v, str):
            raise ValueError("crossing_reason must be a string")
        v = v.strip()
        if len(v) > 500:
            raise ValueError("crossing_reason must be <= 500 characters")
        return v or None

    @model_validator(mode="after")
    def _v_crossing(self) -> "CameraAxis":
        # 導演故意跨軸必須附理由；沒有跨軸例外就不該帶理由（避免資料自相矛盾）。
        if self.crossing_exception is True and not self.crossing_reason:
            raise ValueError("crossing_exception=true requires a non-empty crossing_reason")
        if self.crossing_reason and self.crossing_exception is not True:
            raise ValueError("crossing_reason is only valid with crossing_exception=true")
        return self


class PrevisRef(_CompactModel):
    """對應 ``render_previs_3d`` 的 ``{yaw, pitch, distance, fov}``；範圍與預演渲染器夾值一致。"""

    yaw: float | None = None
    pitch: float | None = None
    distance: float | None = None
    fov: float | None = None
    scene_ref: str | None = None

    @field_validator("yaw", mode="before")
    @classmethod
    def _v_yaw(cls, v: Any) -> Any:
        return None if v is None else _num(v, "yaw", -36000.0, 36000.0)

    @field_validator("pitch", mode="before")
    @classmethod
    def _v_pitch(cls, v: Any) -> Any:
        return None if v is None else _num(v, "pitch", -90.0, 90.0)

    @field_validator("distance", mode="before")
    @classmethod
    def _v_dist(cls, v: Any) -> Any:
        return None if v is None else _num(v, "distance", 2.0, 1000.0)

    @field_validator("fov", mode="before")
    @classmethod
    def _v_fov(cls, v: Any) -> Any:
        return None if v is None else _num(v, "fov", 20.0, 110.0)

    @field_validator("scene_ref", mode="before")
    @classmethod
    def _v_scene(cls, v: Any) -> Any:
        if v is None:
            return None
        if not isinstance(v, str) or not v.strip() or len(v) > 256:
            raise ValueError("scene_ref must be a non-empty string of at most 256 characters")
        return v


class Camera(_CompactModel):
    shot_size: ShotSize | None = None
    movement: Movement | None = None
    focal_mm: float | None = None
    aperture: float | None = None
    shutter: float | None = None  # 秒；輸入可用 "1/48"
    iso: int | None = None
    fov_deg: float | None = None
    focus_distance: float | None = None  # 公尺
    dof: DepthOfField | None = None
    composition: str | None = None
    exposure: float | None = None  # EV 補償
    camera_height: float | None = None  # 公尺
    camera_angle: CameraAngle | None = None
    axis: CameraAxis | None = None
    previs_ref: PrevisRef | None = None

    @field_validator("shot_size", mode="before")
    @classmethod
    def _v_shot_size(cls, v: Any) -> Any:
        return None if v is None else parse_shot_size(v)

    @field_validator("movement", mode="before")
    @classmethod
    def _v_movement(cls, v: Any) -> Any:
        return None if v is None else parse_movement(v)

    @field_validator("focal_mm", mode="before")
    @classmethod
    def _v_focal(cls, v: Any) -> Any:
        return None if v is None else _num(v, "focal_mm", 0.0, 2000.0, lo_exclusive=True)

    @field_validator("aperture", mode="before")
    @classmethod
    def _v_aperture(cls, v: Any) -> Any:
        return None if v is None else _num(v, "aperture", 0.5, 128.0)

    @field_validator("shutter", mode="before")
    @classmethod
    def _v_shutter(cls, v: Any) -> Any:
        if v is None:
            return None
        if isinstance(v, str):
            m = re.fullmatch(r"\s*1\s*/\s*(\d+(?:\.\d+)?)\s*s?\s*", v)
            if not m:
                raise ValueError("shutter string must look like '1/48'")
            denom = float(m.group(1))
            if denom <= 0:
                raise ValueError("shutter denominator must be > 0")
            v = 1.0 / denom
        return _num(v, "shutter", 0.0, 3600.0, lo_exclusive=True)

    @field_validator("iso", mode="before")
    @classmethod
    def _v_iso(cls, v: Any) -> Any:
        if v is None:
            return None
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not float(v).is_integer():
            raise ValueError("iso must be an integer")
        if not 1 <= int(v) <= 409600:
            raise ValueError("iso must be within 1..409600")
        return int(v)

    @field_validator("fov_deg", mode="before")
    @classmethod
    def _v_fov(cls, v: Any) -> Any:
        if v is None:
            return None
        f = _num(v, "fov_deg", 0.0, 180.0, lo_exclusive=True)
        if f >= 180.0:
            raise ValueError("fov_deg must be < 180")
        return f

    @field_validator("focus_distance", mode="before")
    @classmethod
    def _v_focus(cls, v: Any) -> Any:
        return None if v is None else _num(v, "focus_distance", 0.0, 1_000_000.0, lo_exclusive=True)

    @field_validator("dof", "camera_angle", mode="before")
    @classmethod
    def _v_norm_enum(cls, v: Any) -> Any:
        if v is None or isinstance(v, Enum):
            return v
        if isinstance(v, str):
            return _norm_token(v)
        raise ValueError("must be a string")

    @field_validator("composition", mode="before")
    @classmethod
    def _v_composition(cls, v: Any) -> Any:
        if v is None:
            return None
        if not isinstance(v, str):
            raise ValueError("composition must be a string")
        v = v.strip()
        if len(v) > 200:
            raise ValueError("composition must be <= 200 characters")
        return v or None

    @field_validator("exposure", mode="before")
    @classmethod
    def _v_exposure(cls, v: Any) -> Any:
        return None if v is None else _num(v, "exposure", -20.0, 20.0)

    @field_validator("camera_height", mode="before")
    @classmethod
    def _v_height(cls, v: Any) -> Any:
        return None if v is None else _num(v, "camera_height", 0.0, 10000.0)


class Lens(_CompactModel):
    focal_length_mm: float | None = None
    max_aperture: float | None = None
    lens_notes: str | None = None

    @field_validator("focal_length_mm", mode="before")
    @classmethod
    def _v_focal(cls, v: Any) -> Any:
        return None if v is None else _num(v, "focal_length_mm", 0.0, 2000.0, lo_exclusive=True)

    @field_validator("max_aperture", mode="before")
    @classmethod
    def _v_max_ap(cls, v: Any) -> Any:
        return None if v is None else _num(v, "max_aperture", 0.5, 128.0)

    @field_validator("lens_notes", mode="before")
    @classmethod
    def _v_notes(cls, v: Any) -> Any:
        if v is None:
            return None
        if not isinstance(v, str) or len(v) > 1000:
            raise ValueError("lens_notes must be a string of at most 1000 characters")
        return v


def _scan_enum(label: str, enum_cls: type[Enum], aliases: dict[str, str | None]) -> str | None:
    """在舊標籤字串裡找景別／運鏡（最長視窗優先、最多 3 個詞）；找不到回 None，絕不擲錯。"""
    words = [w for w in re.split(r"[^a-z0-9]+", label.lower()) if w]
    for size in (3, 2, 1):
        for i in range(len(words) - size + 1):
            tok = "_".join(words[i:i + size])
            for member in enum_cls:
                if tok == member.value:
                    return member.value
            mapped = aliases.get(tok)
            if mapped:
                return mapped
    return None


def normalize_legacy_camera(value: Any) -> dict[str, Any] | None:
    """舊畫布 ``camera`` 字串 → Camera 物件 dict（薄層，永不擲錯）。

    - ``None``／空字串 → ``None``
    - 字串 → ``{"legacy_label": 原字串, ["shot_size": …], ["movement": …]}``：
      原字串一律保留；能辨識景別／運鏡才額外補欄位（辨識不到就只有 legacy_label）。
    - 已是 dict → 淺拷貝原樣返回（不重新驗證，保持舊資料逐位不變）。
    - 其他型別 → ``{"legacy_label": str(value)}``。
    """
    if value is None:
        return None
    if isinstance(value, Camera):
        return value.model_dump()
    if isinstance(value, dict):
        return dict(value)
    if not isinstance(value, str):
        return {"legacy_label": str(value)}
    if not value.strip():
        return None
    out: dict[str, Any] = {"legacy_label": value}
    size = _scan_enum(value, ShotSize, _SHOT_SIZE_ALIASES)
    if size:
        out["shot_size"] = size
    move = _scan_enum(value, Movement, _MOVEMENT_ALIASES)
    if move:
        out["movement"] = move
    return out


def camera_from_legacy(value: Any) -> "Camera | None":
    data = normalize_legacy_camera(value)
    return None if data is None else Camera.model_validate(data)


class Lighting(BaseModel):
    model_config = ConfigDict(extra="allow")


class Performance(BaseModel):
    model_config = ConfigDict(extra="allow")


class ShotContract(BaseModel):
    contract_version: str = "1.0"
    shot_id: str
    project_id: int
    director_mode: DirectorMode
    revision: int
    episode_id: int | None = None
    scene_id: str | None = None
    start_frame: int | None = None
    end_frame: int | None = None
    duration: float | None = None
    fps: int | None = None
    character_refs: list[str] = Field(default_factory=list)
    scene_ref: str | None = None
    prop_refs: list[str] = Field(default_factory=list)
    costume_refs: list[str] = Field(default_factory=list)
    performance: Performance | None = None
    emotion: str | None = None
    blocking: str | None = None
    camera: Camera | None = None
    lens: Lens | None = None
    camera_path: str | None = None
    lighting: Lighting | None = None
    visual_style: str | None = None
    start_frame_ref: str | None = None
    end_frame_ref: str | None = None
    pose_refs: list[str] = Field(default_factory=list)
    depth_refs: list[str] = Field(default_factory=list)
    audio_refs: list[str] = Field(default_factory=list)
    dialogue: str | None = None
    continuity_constraints: str | None = None
    locked_fields: list[str] = Field(default_factory=list)
    generation_profile: dict[str, Any] | None = None
    qa_requirements: dict[str, Any] | None = None
    approval_state: str | None = None
    extensions: dict[str, Any] = {}
    title: str | None = None
    description: str | None = None
    order: int | None = None

    @field_validator("camera", mode="before")
    @classmethod
    def _accept_legacy_camera_string(cls, value: Any) -> Any:
        # K05-A：舊畫布的 camera 字串（如 "medium_shot"）薄層映射；dict／Camera／None 原樣通過
        if isinstance(value, str):
            return normalize_legacy_camera(value)
        return value

    @model_validator(mode="after")
    def _validate_frame_duration(self) -> "ShotContract":
        if self.start_frame is None or self.end_frame is None or self.fps is None:
            return self
        if self.fps <= 0:
            raise ValueError("fps must be a positive integer when frame fields are set")
        derived = (self.end_frame - self.start_frame) / self.fps
        if self.duration is None:
            self.duration = derived
        elif not math.isclose(
            self.duration, derived, rel_tol=1e-9, abs_tol=1e-9
        ):
            raise ValueError(
                f"duration {self.duration} is inconsistent with "
                f"(end_frame - start_frame) / fps = {derived}"
            )
        return self

    @field_validator("locked_fields")
    @classmethod
    def _validate_locked_fields(cls, value: list[str]) -> list[str]:
        valid = set(cls.model_fields)
        for key in value:
            if key not in valid:
                raise ValueError(
                    f"locked_fields contains unknown contract field: {key!r}"
                )
        return value


def export_json_schema() -> dict[str, Any]:
    return ShotContract.model_json_schema()
