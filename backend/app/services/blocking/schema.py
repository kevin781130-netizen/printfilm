"""白模走位預演（blocking preview）分鏡 JSON 契約——純 stdlib、fail-closed。

供 FILMPRINT「Step 2 白模走位確認」使用：分鏡 JSON → Blender headless 預演。
本模組不得 import bpy／任何第三方套件（Blender 內嵌 Python 與一般 Python 共用）。

語意（與 FP_H3_BLOCKING_EVOLUTION_RESEARCH §2 一致）：
- 時間軸：``fps`` 固定 24；``duration_sec`` 總秒數；影格數
  ``total_frames = round(duration_sec * fps)``，keyframe 的 ``frame`` 為 0 起算、
  必須落在 ``[0, total_frames - 1]``。
- 角色：膠囊身＋球頭＋朝向楔形＋柔和色標（無四肢）；``path`` 為位置＋yaw 關鍵影格
  （線性插值），``yaw_deg = 0`` 面朝 +Y、正 yaw 向左轉（逆時針）。W4280：``scale``
  整體縮放人偶（預設 1.0）；path 關鍵影格可帶 ``z``（懸浮／站上面塊，預設 0）。
- 攝影機：``lens_mm`` 焦段＋``path`` 推拉搖移軌跡；``yaw_deg``/``pitch_deg`` 同角色
  慣例（pitch 正＝抬頭）。
- 道具／場景幾何：``size_m`` scalar＝等立方（置於地面 z=size/2）；``[x, y, z]``＝長方塊；
  ``z0``＝底面高度（預設 0）；``name``＝可選幾何標籤（W4280 場景雕塑）。
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

FPS = 24
MIN_DURATION_SEC = 0.25
MAX_DURATION_SEC = 60.0
MAX_SCENE_SIZE_M = 200.0
MAX_PROPS = 50
MAX_CHARACTERS = 6
MAX_KEYFRAMES = 64
MAX_COORD = 1000.0
MIN_LENS_MM = 8.0
MAX_LENS_MM = 200.0
DEFAULT_RESOLUTION = {"width": 1024, "height": 576}
MIN_PIXEL = 64
MAX_PIXEL = 4096

_HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")

_TOP_REQUIRED = frozenset({"fps", "duration_sec", "scene", "characters", "camera"})
_TOP_OPTIONAL = frozenset({"resolution", "props", "spec_version", "direction"})
_TOP_KEYS = _TOP_REQUIRED | _TOP_OPTIONAL
_SCENE_KEYS = frozenset({"width_m", "depth_m"})
_PROP_REQUIRED = frozenset({"position", "size_m"})
# W4280 場景雕塑：size_m 可為 scalar（等立方）或 [x, y, z] 長方塊；z0＝底面高度；name＝幾何標籤。
_PROP_OPTIONAL = frozenset({"color", "z0", "name", "scene_id"})
_CHARACTER_KEYS = frozenset({"id", "color", "path"})
_CHARACTER_OPTIONAL = frozenset({"scale"})  # W4280：人偶縮放（預設 1.0，不入契約）
_KEYFRAME_KEYS = frozenset({"frame", "position", "yaw_deg"})
_KEYFRAME_OPTIONAL = frozenset({"z"})  # W4280：角色關鍵影格高度（預設 0.0，不入契約）
_CAM_KEYFRAME_KEYS = frozenset({"frame", "position", "yaw_deg", "pitch_deg"})
_CAMERA_KEYS = frozenset({"lens_mm", "path"})
_RESOLUTION_KEYS = frozenset({"width", "height"})


class BlockingSpecError(ValueError):
    """穩定錯誤碼（``CODE: message``）；呼叫端可映射為 HTTP/MCP 錯誤。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


def _fail(code: str, message: str) -> BlockingSpecError:
    return BlockingSpecError(code, message)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _finite(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except (OverflowError, ValueError):
        return False


def _number(value: Any, lo: float, hi: float, what: str) -> float:
    if not _finite(value):
        raise _fail("INVALID_NUMBER", f"{what} must be a finite number")
    number = float(value)
    if number < lo or number > hi:
        raise _fail("OUT_OF_RANGE", f"{what} must be within [{lo}, {hi}]")
    return number


def _hex_color(value: Any, what: str) -> str:
    if not isinstance(value, str) or not _HEX_RE.match(value):
        raise _fail("INVALID_COLOR", f"{what} must be a #RRGGBB hex color")
    return value.lower()


def hex_to_rgb01(value: str) -> tuple[float, float, float]:
    """#RRGGBB → (r, g, b) 0..1（渲染端共用；純函式）。"""
    return tuple(int(value[i:i + 2], 16) / 255.0 for i in (1, 3, 5))  # type: ignore[return-value]


def _require_keys(
    record: Any,
    required: frozenset[str],
    optional: frozenset[str] = frozenset(),
    what: str = "",
) -> dict[str, Any]:
    if not isinstance(record, dict):
        raise _fail("INVALID_OBJECT", f"{what} must be an object")
    allowed = required | optional
    unknown = sorted(set(record) - allowed)
    if unknown:
        raise _fail("UNKNOWN_KEYS", f"{what} has unknown keys: {unknown}")
    missing = sorted(required - set(record))
    if missing:
        raise _fail("MISSING_KEYS", f"{what} is missing keys: {missing}")
    return record


def _coord(value: Any, what: str) -> float:
    return _number(value, -MAX_COORD, MAX_COORD, what)


def _point2(value: Any, what: str) -> list[float]:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise _fail("INVALID_POINT", f"{what} must be [x, y]")
    return [_coord(value[0], f"{what}[0]"), _coord(value[1], f"{what}[1]")]


def _point3(value: Any, what: str) -> list[float]:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise _fail("INVALID_POINT", f"{what} must be [x, y, z]")
    return [_coord(value[0], f"{what}[0]"), _coord(value[1], f"{what}[1]"), _coord(value[2], f"{what}[2]")]


def _validate_keyframes(path: Any, what: str, total_frames: int, *, camera: bool) -> list[dict[str, Any]]:
    if not isinstance(path, (list, tuple)) or not path:
        raise _fail("EMPTY_PATH", f"{what} must be a non-empty list")
    if len(path) > MAX_KEYFRAMES:
        raise _fail("TOO_MANY_KEYFRAMES", f"{what} has more than {MAX_KEYFRAMES} keyframes")
    out: list[dict[str, Any]] = []
    last_frame = -1
    for index, raw in enumerate(path):
        keys = _CAM_KEYFRAME_KEYS if camera else _KEYFRAME_KEYS
        optional = frozenset() if camera else _KEYFRAME_OPTIONAL
        kf = _require_keys(raw, keys, optional, what=f"{what}[{index}]")
        frame = kf["frame"]
        if not _is_int(frame):
            raise _fail("INVALID_FRAME", f"{what}[{index}].frame must be an int (no bool)")
        if frame < 0 or frame > total_frames - 1:
            raise _fail(
                "FRAME_OUT_OF_RANGE",
                f"{what}[{index}].frame must be within [0, {total_frames - 1}]",
            )
        if frame <= last_frame:
            raise _fail("NON_MONOTONIC_FRAME", f"{what}[{index}].frame must be strictly increasing")
        last_frame = frame
        entry: dict[str, Any] = {
            "frame": frame,
            "position": _point3(kf["position"], f"{what}[{index}].position") if camera
            else _point2(kf["position"], f"{what}[{index}].position"),
            "yaw_deg": _number(kf["yaw_deg"], -3600.0, 3600.0, f"{what}[{index}].yaw_deg"),
        }
        if camera:
            entry["pitch_deg"] = _number(kf["pitch_deg"], -89.0, 89.0, f"{what}[{index}].pitch_deg")
        elif kf.get("z") is not None:  # W4280：角色高度（懸浮／站上面塊）
            entry["z"] = _number(kf["z"], 0.0, 100.0, f"{what}[{index}].z")
        out.append(entry)
    return out


def total_frames_for(spec: dict[str, Any]) -> int:
    """影格數＝round(duration_sec × fps)；至少 1。"""
    return max(1, int(round(float(spec["duration_sec"]) * FPS)))


def validate_spec(data: Any) -> dict[str, Any]:
    """驗證並回傳標準化（深拷貝、小寫 hex、float 化）的分鏡契約；任何違規 fail-closed。"""
    spec = _require_keys(data, _TOP_REQUIRED, _TOP_OPTIONAL, "spec")
    if not _is_int(spec["fps"]) or spec["fps"] != FPS:
        raise _fail("INVALID_FPS", f"fps must be exactly {FPS}")
    duration = _number(spec["duration_sec"], MIN_DURATION_SEC, MAX_DURATION_SEC, "duration_sec")
    total_frames = max(1, int(round(duration * FPS)))

    resolution = dict(DEFAULT_RESOLUTION)
    if "resolution" in spec and spec["resolution"] is not None:
        res = _require_keys(spec["resolution"], _RESOLUTION_KEYS, what="resolution")
        for key in ("width", "height"):
            if not _is_int(res[key]) or not MIN_PIXEL <= res[key] <= MAX_PIXEL:
                raise _fail("INVALID_RESOLUTION", f"resolution.{key} must be an int within [{MIN_PIXEL}, {MAX_PIXEL}]")
        resolution = {"width": int(res["width"]), "height": int(res["height"])}

    scene = _require_keys(spec["scene"], _SCENE_KEYS, what="scene")
    scene_out = {
        "width_m": _number(scene["width_m"], 1.0, MAX_SCENE_SIZE_M, "scene.width_m"),
        "depth_m": _number(scene["depth_m"], 1.0, MAX_SCENE_SIZE_M, "scene.depth_m"),
    }

    props_out: list[dict[str, Any]] = []
    raw_props = spec.get("props") or []
    if not isinstance(raw_props, (list, tuple)):
        raise _fail("INVALID_PROPS", "props must be a list")
    if len(raw_props) > MAX_PROPS:
        raise _fail("TOO_MANY_PROPS", f"props has more than {MAX_PROPS} entries")
    for index, raw in enumerate(raw_props):
        prop = _require_keys(raw, _PROP_REQUIRED, _PROP_OPTIONAL, what=f"props[{index}]")
        size_raw = prop["size_m"]
        if isinstance(size_raw, (list, tuple)):
            # W4280：長方塊 [x, y, z]（每維仍限 [0.05, 20.0]）
            if len(size_raw) != 3:
                raise _fail("INVALID_SIZE", f"props[{index}].size_m list must have exactly 3 entries [x, y, z]")
            size: Any = [_number(v, 0.05, 20.0, f"props[{index}].size_m[{i}]") for i, v in enumerate(size_raw)]
        else:
            size = _number(size_raw, 0.05, 20.0, f"props[{index}].size_m")
        entry: dict[str, Any] = {
            "position": _point2(prop["position"], f"props[{index}].position"),
            "size_m": size,
        }
        if prop.get("color") is not None:
            entry["color"] = _hex_color(prop["color"], f"props[{index}].color")
        if prop.get("z0") is not None:  # W4280：底面高度（預設 0＝置於地面）
            entry["z0"] = _number(prop["z0"], 0.0, 100.0, f"props[{index}].z0")
        if prop.get("name") is not None:  # W4280：幾何標籤（Blender 物件名）
            name = prop["name"]
            if not isinstance(name, str) or not 1 <= len(name.strip()) <= 32:
                raise _fail("INVALID_NAME", f"props[{index}].name must be a string of 1-32 chars")
            entry["name"] = name.strip()
        if "scene_id" in prop:
            scene_id = prop["scene_id"]
            if not isinstance(scene_id, str) or not scene_id:
                raise _fail("INVALID_DIRECTION", "prop.scene_id must be a nonempty string")
            entry["scene_id"] = scene_id
        props_out.append(entry)

    raw_characters = spec["characters"]
    # W4627①：允許空列表（零角色／道具主體鏡）；empty_cast 守門留在 director_planning 層。
    if not isinstance(raw_characters, (list, tuple)):
        raise _fail("INVALID_CHARACTERS", "characters must be a list")
    if len(raw_characters) > MAX_CHARACTERS:
        raise _fail("TOO_MANY_CHARACTERS", f"characters has more than {MAX_CHARACTERS} entries")
    characters_out: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for index, raw in enumerate(raw_characters):
        character = _require_keys(raw, _CHARACTER_KEYS, _CHARACTER_OPTIONAL, what=f"characters[{index}]")
        cid = character["id"]
        if not isinstance(cid, str) or not 1 <= len(cid.strip()) <= 32:
            raise _fail("INVALID_CHARACTER_ID", f"characters[{index}].id must be a string of 1-32 chars")
        cid = cid.strip()
        if cid in seen_ids:
            raise _fail("DUPLICATE_CHARACTER_ID", f"duplicate character id {cid!r}")
        seen_ids.add(cid)
        char_entry: dict[str, Any] = {
            "id": cid,
            "color": _hex_color(character["color"], f"characters[{index}].color"),
            "path": _validate_keyframes(character["path"], f"characters[{index}].path", total_frames, camera=False),
        }
        if character.get("scale") is not None:  # W4280：人偶縮放（預設 1.0 不入契約）
            char_entry["scale"] = _number(character["scale"], 0.1, 5.0, f"characters[{index}].scale")
        characters_out.append(char_entry)

    camera_in = _require_keys(spec["camera"], _CAMERA_KEYS, what="camera")
    camera_out = {
        "lens_mm": _number(camera_in["lens_mm"], MIN_LENS_MM, MAX_LENS_MM, "camera.lens_mm"),
        "path": _validate_keyframes(camera_in["path"], "camera.path", total_frames, camera=True),
    }

    direction_out = {}
    if "spec_version" in spec or "direction" in spec:
        if not _is_int(spec.get("spec_version")) or spec["spec_version"] != 2:
            raise _fail("INVALID_DIRECTION", "expected BlockingSpec version 2")
        direction = _require_keys(spec.get("direction"), frozenset({"source_digest", "shots"}), frozenset({"scenes"}), what="direction")
        digest = direction["source_digest"]
        shots = direction["shots"]
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise _fail("INVALID_DIRECTION", "direction.source_digest must be SHA-256")
        if not isinstance(shots, list) or not shots:
            raise _fail("INVALID_DIRECTION", "direction.shots must be non-empty")
        scenes = direction.get("scenes")
        if scenes is not None:
            if not isinstance(scenes, dict) or not scenes:
                raise _fail("INVALID_DIRECTION", "direction.scenes must be a nonempty map")
            for scene_id, dims in scenes.items():
                if not isinstance(scene_id, str) or not scene_id:
                    raise _fail("INVALID_DIRECTION", "invalid scene id")
                _require_keys(dims, _SCENE_KEYS, what="direction.scenes")
                for field in _SCENE_KEYS:
                    _number(dims[field], 1.0, MAX_SCENE_SIZE_M, field)
        if any("scene_id" in p and (scenes is None or p["scene_id"] not in scenes) for p in props_out):
            raise _fail("INVALID_DIRECTION", "prop scene is unknown")
        cursor = 0
        ids = set()
        camera_frames = {key["frame"] for key in camera_out["path"]}
        for shot in shots:
            required = {"shot_id", "beat_id", "scene_id", "start_frame", "end_frame", "lens_mm",
                        "beat_intent", "shot_size", "camera_move", "axis_rule", "emphasis_point", "rationale"}
            if not isinstance(shot, dict) or not required <= shot.keys():
                raise _fail("INVALID_DIRECTION", "direction shot missing fields")
            left, right, sid = shot["start_frame"], shot["end_frame"], shot["shot_id"]
            if (not _is_int(left) or not _is_int(right) or not cursor == left <= right < total_frames
                    or left not in camera_frames or right not in camera_frames
                    or not isinstance(sid, str) or not sid or sid in ids):
                raise _fail("INVALID_DIRECTION", "direction shots must cover the camera timeline once")
            if scenes is not None:
                scene_id = shot["scene_id"]
                cast = shot.get("characters")
                if not isinstance(scene_id, str) or scene_id not in scenes:
                    raise _fail("INVALID_DIRECTION", "shot scene is unknown")
                if not isinstance(cast, list) or any(not isinstance(cid, str) or cid not in seen_ids for cid in cast):
                    raise _fail("INVALID_DIRECTION", "shot cast is unknown")
                emphasis = shot["emphasis_point"]
                if not isinstance(emphasis, dict):
                    raise _fail("INVALID_DIRECTION", "shot emphasis must be an object")
                if not cast and (emphasis.get("kind") not in ("prop", "scene_anchor")
                                 or not any(p.get("scene_id") == scene_id for p in props_out)):
                    raise _fail("INVALID_DIRECTION", "empty shot cast requires grounded scene geometry")
            ids.add(sid)
            cursor = right + 1
            _number(shot["lens_mm"], MIN_LENS_MM, MAX_LENS_MM, "direction.shot.lens_mm")
        if cursor != total_frames:
            raise _fail("INVALID_DIRECTION", "direction shots must cover the full timeline")
        import copy
        direction_out = {"spec_version": 2, "direction": copy.deepcopy(direction)}

    return {
        **direction_out,
        "fps": FPS,
        "duration_sec": duration,
        "resolution": resolution,
        "scene": scene_out,
        "props": props_out,
        "characters": characters_out,
        "camera": camera_out,
    }


def spec_has_motion(spec: dict[str, Any]) -> bool:
    """標準化契約中是否存在任何位移／朝向／運鏡變化（任一路徑的關鍵影格之間數值不同）。"""
    def _moves(path: list[dict[str, Any]]) -> bool:
        if len(path) < 2:
            return False
        first = path[0]
        return any(
            kf["position"] != first["position"] or kf["yaw_deg"] != first["yaw_deg"]
            or kf.get("pitch_deg") != first.get("pitch_deg")
            or kf.get("z") != first.get("z")  # W4280：高度變化也是動作
            for kf in path[1:]
        )

    return any(_moves(c["path"]) for c in spec["characters"]) or _moves(spec["camera"]["path"])


def load_spec_file(path: str | Path) -> dict[str, Any]:
    """讀檔→解析→驗證；讀檔/解析錯誤一律 fail-closed 穩定碼。"""
    p = Path(path)
    try:
        raw = p.read_text(encoding="utf-8")
    except OSError as exc:
        raise _fail("SPEC_UNREADABLE", f"spec file cannot be read: {type(exc).__name__}") from None
    try:
        data = json.loads(raw)
    except ValueError:
        raise _fail("SPEC_MALFORMED", "spec file is not valid JSON") from None
    if not isinstance(data, dict):
        raise _fail("SPEC_MALFORMED", "spec must be a JSON object")
    return validate_spec(data)