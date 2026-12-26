"""KNIFE 04 切片 B：3D 場景樹＋燈光配置＋多機位引擎（純 stdlib，無 I/O、無 GPU、無 Blender）。

範圍（工單 FILMPRINT-K04-B-SCENE-STAGE）：
- ``SceneStage``：場景樹（root/character/prop/set/light/camera）、防環、鎖定、世界座標合成、確定性 digest。
- ``LightingRig``：key/fill/rim/ambient/practical 燈光管理與驗證。
- ``MultiCamRig``：多機位註冊、active 切換、鎖定、``export_previs_camera_dict`` 橋接。

邊界（如實）：
- **不做 K05 範圍**：景別／運鏡欄位 enum、180° 軸線檢查器不在此檔。
- 不修改 ``production_pipeline.render_previs_3d``；僅輸出其可消費的 ``{yaw, pitch, distance, fov}`` 字典。
  該渲染器會把 distance 夾到 >= 2.0、fov 夾到 [20, 110]；為避免「存下來的機位」與「預演實際畫面」悄悄不一致，
  本模組在驗證階段就拒絕超出此範圍的機位（``CAMERA_INVALID``），而非事後夾值。
- 場景樹、燈光、機位三者互相獨立（不互相引用）；整體指紋用 ``compute_scene_digest``。
- 世界座標：旋轉為 Euler XYZ 度數，矩陣 R = Rz·Ry·Rx。``WorldTransform.matrix`` 才是權威；
  ``rotation_deg``／``scale`` 是由矩陣分解而來，祖先帶非等比縮放且旋轉時會產生剪切，此時分解值僅為近似。
- 鎖定語意：節點被鎖＝其世界姿態凍結。因此「自身、任一祖先被鎖」阻擋修改／移除／重掛，
  「任一後代被鎖」阻擋會移動該後代世界姿態的操作（transform/reparent/remove）。
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Tuple

SCHEMA_VERSION = 1
ROOT_ID = "root"
MAX_NODES = 10_000
MAX_ABS_POSITION = 1e9
MAX_ABS_ROTATION_DEG = 1e6
MAX_SCALE = 1e6

NODE_KINDS: Tuple[str, ...] = ("root", "character", "prop", "set", "light", "camera")
LIGHT_TYPES: Tuple[str, ...] = ("key", "fill", "rim", "ambient", "practical")

LIGHT_MAX_INTENSITY = 1e5
LIGHT_MIN_KELVIN = 1000.0
LIGHT_MAX_KELVIN = 40000.0

# 與 production_pipeline._render_simple_3d_previs_png 的夾值範圍一致
CAMERA_MIN_DISTANCE = 2.0
CAMERA_MAX_DISTANCE = 1000.0
CAMERA_MIN_FOV = 20.0
CAMERA_MAX_FOV = 110.0
CAMERA_MIN_PITCH = -90.0
CAMERA_MAX_PITCH = 90.0
CAMERA_MAX_ABS_YAW = 36000.0

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,63}$")
_UNSET: Any = object()


class SceneStageError(Exception):
    """帶穩定錯誤碼的領域錯誤。"""

    def __init__(self, code: str, message: str, details: Optional[Dict[str, Any]] = None):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.details = dict(details or {})


# ---------------------------------------------------------------------------
# 基礎驗證
# ---------------------------------------------------------------------------

def _num(value: Any, name: str, code: str, *, lo: Optional[float] = None, hi: Optional[float] = None,
         lo_exclusive: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SceneStageError(code, f"{name} 必須是數值（得到 {type(value).__name__}）")
    f = float(value)
    if not math.isfinite(f):
        raise SceneStageError(code, f"{name} 必須是有限數值（拒絕 NaN/Inf）")
    if lo is not None and (f <= lo if lo_exclusive else f < lo):
        raise SceneStageError(code, f"{name}={f} 低於下限 {lo}")
    if hi is not None and f > hi:
        raise SceneStageError(code, f"{name}={f} 超過上限 {hi}")
    return f + 0.0 if f != 0.0 else 0.0  # 正規化 -0.0


def _vec3(value: Any, name: str, code: str, **kw: Any) -> Tuple[float, float, float]:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise SceneStageError(code, f"{name} 必須是長度 3 的序列")
    return (_num(value[0], f"{name}[0]", code, **kw),
            _num(value[1], f"{name}[1]", code, **kw),
            _num(value[2], f"{name}[2]", code, **kw))


def _check_id(value: Any, what: str, code: str) -> str:
    if not isinstance(value, str) or not _ID_RE.match(value):
        raise SceneStageError(code, f"{what} 必須符合 [A-Za-z0-9][A-Za-z0-9_.-]{{0,63}}（得到 {value!r}）")
    return value


def _check_asset_ref(value: Any) -> Optional[str]:
    if value is None:
        return None
    if not isinstance(value, str) or not value or len(value) > 256:
        raise SceneStageError("SCENE_INVALID_ASSET_REF", "asset_ref 必須是 1–256 字元的字串或 None")
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise SceneStageError("SCENE_INVALID_ASSET_REF", "asset_ref 含控制字元")
    norm = value.replace("\\", "/")
    if norm.startswith("/") or re.match(r"^[A-Za-z]:", norm) or ".." in norm.split("/"):
        raise SceneStageError("SCENE_INVALID_ASSET_REF", "asset_ref 不可為絕對路徑或含 '..'（只接受資產識別碼／相對引用）")
    return value


def _canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def _sha256(obj: Any) -> str:
    return hashlib.sha256(_canonical(obj).encode("utf-8")).hexdigest()


def _only_keys(data: Any, keys: Iterable[str], what: str, code: str) -> Dict[str, Any]:
    if not isinstance(data, dict):
        raise SceneStageError(code, f"{what} 必須是物件")
    expected = set(keys)
    got = set(data.keys())
    if got != expected:
        raise SceneStageError(code, f"{what} 欄位不符：缺 {sorted(expected - got)}，多 {sorted(got - expected)}")
    return data


# ---------------------------------------------------------------------------
# Transform / WorldTransform
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Transform3D:
    position: Tuple[float, float, float] = (0.0, 0.0, 0.0)
    rotation_deg: Tuple[float, float, float] = (0.0, 0.0, 0.0)
    scale: Tuple[float, float, float] = (1.0, 1.0, 1.0)

    def __post_init__(self) -> None:
        c = "SCENE_INVALID_TRANSFORM"
        object.__setattr__(self, "position", _vec3(self.position, "position", c,
                                                   lo=-MAX_ABS_POSITION, hi=MAX_ABS_POSITION))
        object.__setattr__(self, "rotation_deg", _vec3(self.rotation_deg, "rotation_deg", c,
                                                       lo=-MAX_ABS_ROTATION_DEG, hi=MAX_ABS_ROTATION_DEG))
        object.__setattr__(self, "scale", _vec3(self.scale, "scale", c, lo=0.0, lo_exclusive=True, hi=MAX_SCALE))

    def to_dict(self) -> Dict[str, Any]:
        return {"position": list(self.position), "rotation_deg": list(self.rotation_deg), "scale": list(self.scale)}

    @classmethod
    def from_dict(cls, data: Any) -> "Transform3D":
        d = _only_keys(data, ("position", "rotation_deg", "scale"), "transform", "SCENE_SCHEMA_INVALID")
        return cls(tuple(d["position"]) if isinstance(d["position"], list) else d["position"],
                   tuple(d["rotation_deg"]) if isinstance(d["rotation_deg"], list) else d["rotation_deg"],
                   tuple(d["scale"]) if isinstance(d["scale"], list) else d["scale"])


_Matrix = List[List[float]]


def _identity() -> _Matrix:
    return [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0], [0.0, 0.0, 0.0, 1.0]]


def _matmul(a: _Matrix, b: _Matrix) -> _Matrix:
    return [[sum(a[i][k] * b[k][j] for k in range(4)) for j in range(4)] for i in range(4)]


def _local_matrix(t: Transform3D) -> _Matrix:
    rx, ry, rz = (math.radians(v) for v in t.rotation_deg)
    cx, sx = math.cos(rx), math.sin(rx)
    cy, sy = math.cos(ry), math.sin(ry)
    cz, sz = math.cos(rz), math.sin(rz)
    # R = Rz · Ry · Rx
    r = [
        [cz * cy, cz * sy * sx - sz * cx, cz * sy * cx + sz * sx],
        [sz * cy, sz * sy * sx + cz * cx, sz * sy * cx - cz * sx],
        [-sy, cy * sx, cy * cx],
    ]
    sc = t.scale
    m = _identity()
    for i in range(3):
        for j in range(3):
            m[i][j] = r[i][j] * sc[j]
        m[i][3] = t.position[i]
    return m


def _clean(x: float) -> float:
    r = round(x, 9)
    return 0.0 if r == 0.0 else r


@dataclass(frozen=True)
class WorldTransform:
    matrix: Tuple[Tuple[float, float, float, float], ...]
    position: Tuple[float, float, float]
    rotation_deg: Tuple[float, float, float]
    scale: Tuple[float, float, float]

    def to_dict(self) -> Dict[str, Any]:
        return {"matrix": [list(r) for r in self.matrix], "position": list(self.position),
                "rotation_deg": list(self.rotation_deg), "scale": list(self.scale)}


def _decompose(m: _Matrix) -> WorldTransform:
    cols = [(m[0][j], m[1][j], m[2][j]) for j in range(3)]
    scale = [math.sqrt(c[0] ** 2 + c[1] ** 2 + c[2] ** 2) for c in cols]
    if not all(math.isfinite(v) for row in m for v in row):
        raise SceneStageError("SCENE_INVALID_TRANSFORM", "世界座標合成溢位（非有限數值）")
    r = [[(cols[j][i] / scale[j]) if scale[j] > 0 else 0.0 for j in range(3)] for i in range(3)]
    sy = -r[2][0]
    sy = max(-1.0, min(1.0, sy))
    ry = math.asin(sy)
    if abs(sy) < 0.999999:
        rx = math.atan2(r[2][1], r[2][2])
        rz = math.atan2(r[1][0], r[0][0])
    else:  # gimbal lock：rz 設 0
        rx = math.atan2(-r[1][2], r[1][1])
        rz = 0.0
    return WorldTransform(
        matrix=tuple(tuple(_clean(v) for v in row) for row in m),
        position=(_clean(m[0][3]), _clean(m[1][3]), _clean(m[2][3])),
        rotation_deg=(_clean(math.degrees(rx)), _clean(math.degrees(ry)), _clean(math.degrees(rz))),
        scale=(_clean(scale[0]), _clean(scale[1]), _clean(scale[2])),
    )


# ---------------------------------------------------------------------------
# SceneNode / SceneStage
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class SceneNode:
    node_id: str
    parent_id: Optional[str]
    kind: str
    asset_ref: Optional[str] = None
    transform: Transform3D = Transform3D()
    locked: bool = False

    def __post_init__(self) -> None:
        _check_id(self.node_id, "node_id", "SCENE_INVALID_NODE_ID")
        if self.kind not in NODE_KINDS:
            raise SceneStageError("SCENE_INVALID_KIND", f"kind 必須是 {NODE_KINDS}（得到 {self.kind!r}）")
        if self.parent_id is not None:
            _check_id(self.parent_id, "parent_id", "SCENE_INVALID_NODE_ID")
        object.__setattr__(self, "asset_ref", _check_asset_ref(self.asset_ref))
        if not isinstance(self.transform, Transform3D):
            raise SceneStageError("SCENE_INVALID_TRANSFORM", "transform 必須是 Transform3D")
        if not isinstance(self.locked, bool):
            raise SceneStageError("SCENE_SCHEMA_INVALID", "locked 必須是 bool")

    def to_dict(self) -> Dict[str, Any]:
        return {"node_id": self.node_id, "parent_id": self.parent_id, "kind": self.kind,
                "asset_ref": self.asset_ref, "transform": self.transform.to_dict(), "locked": self.locked}

    @classmethod
    def from_dict(cls, data: Any) -> "SceneNode":
        d = _only_keys(data, ("node_id", "parent_id", "kind", "asset_ref", "transform", "locked"),
                       "node", "SCENE_SCHEMA_INVALID")
        return cls(d["node_id"], d["parent_id"], d["kind"], d["asset_ref"],
                   Transform3D.from_dict(d["transform"]), d["locked"])


class SceneStage:
    """場景樹。永遠有且僅有一個 ``root`` 節點（node_id=``root``，不可移除、不可重掛）。"""

    def __init__(self) -> None:
        self._nodes: Dict[str, SceneNode] = {ROOT_ID: SceneNode(ROOT_ID, None, "root")}

    # ---- 查詢 ----
    def get_node(self, node_id: str) -> SceneNode:
        node = self._nodes.get(node_id) if isinstance(node_id, str) else None
        if node is None:
            raise SceneStageError("SCENE_NODE_NOT_FOUND", f"節點 {node_id!r} 不存在")
        return node

    def nodes(self) -> List[SceneNode]:
        return [self._nodes[k] for k in sorted(self._nodes)]

    def children_of(self, node_id: str) -> List[str]:
        self.get_node(node_id)
        return sorted(n.node_id for n in self._nodes.values() if n.parent_id == node_id)

    def ancestors(self, node_id: str) -> List[str]:
        """由近到遠（不含自身）。"""
        out: List[str] = []
        cur = self.get_node(node_id).parent_id
        while cur is not None:
            if cur in out or len(out) > len(self._nodes):
                raise SceneStageError("SCENE_CYCLE_DETECTED", f"偵測到環（經 {cur!r}）")
            out.append(cur)
            cur = self._nodes[cur].parent_id
        return out

    def descendants(self, node_id: str) -> List[str]:
        self.get_node(node_id)
        by_parent: Dict[Optional[str], List[str]] = {}
        for n in self._nodes.values():
            by_parent.setdefault(n.parent_id, []).append(n.node_id)
        out: List[str] = []
        stack = sorted(by_parent.get(node_id, []), reverse=True)
        while stack:
            cur = stack.pop()
            out.append(cur)
            stack.extend(sorted(by_parent.get(cur, []), reverse=True))
        return out

    def __len__(self) -> int:
        return len(self._nodes)

    # ---- 鎖定 ----
    def _blocking_lock(self, node_id: str, *, include_descendants: bool) -> Optional[str]:
        if self._nodes[node_id].locked:
            return node_id
        for a in self.ancestors(node_id):
            if self._nodes[a].locked:
                return a
        if include_descendants:
            for d in self.descendants(node_id):
                if self._nodes[d].locked:
                    return d
        return None

    def _require_unlocked(self, node_id: str, *, include_descendants: bool) -> None:
        blocker = self._blocking_lock(node_id, include_descendants=include_descendants)
        if blocker is not None:
            raise SceneStageError("SCENE_NODE_LOCKED", f"節點 {node_id!r} 受鎖定節點 {blocker!r} 保護，拒絕修改",
                                  {"node_id": node_id, "locked_by": blocker})

    def lock_node(self, node_id: str) -> SceneNode:
        node = self.get_node(node_id)
        new = SceneNode(node.node_id, node.parent_id, node.kind, node.asset_ref, node.transform, True)
        self._nodes[node_id] = new
        return new

    def unlock_node(self, node_id: str) -> SceneNode:
        node = self.get_node(node_id)
        new = SceneNode(node.node_id, node.parent_id, node.kind, node.asset_ref, node.transform, False)
        self._nodes[node_id] = new
        return new

    # ---- 變更 ----
    def add_node(self, node_id: str, kind: str, *, parent_id: str = ROOT_ID, asset_ref: Optional[str] = None,
                 transform: Optional[Transform3D] = None, locked: bool = False) -> SceneNode:
        _check_id(node_id, "node_id", "SCENE_INVALID_NODE_ID")
        if kind == "root" or node_id == ROOT_ID:
            raise SceneStageError("SCENE_ROOT_PROTECTED", "root 由 SceneStage 內建，不可新增")
        if node_id in self._nodes:
            raise SceneStageError("SCENE_NODE_EXISTS", f"節點 {node_id!r} 已存在")
        if len(self._nodes) >= MAX_NODES:
            raise SceneStageError("SCENE_TOO_MANY_NODES", f"節點數已達上限 {MAX_NODES}")
        if parent_id not in self._nodes:
            raise SceneStageError("SCENE_PARENT_NOT_FOUND", f"父節點 {parent_id!r} 不存在")
        self._require_unlocked(parent_id, include_descendants=False)
        node = SceneNode(node_id, parent_id, kind, asset_ref, transform or Transform3D(), locked)
        self._nodes[node_id] = node
        return node

    def update_node(self, node_id: str, *, transform: Any = _UNSET, parent_id: Any = _UNSET,
                    asset_ref: Any = _UNSET) -> SceneNode:
        node = self.get_node(node_id)
        spatial = transform is not _UNSET or parent_id is not _UNSET
        if node_id == ROOT_ID and parent_id is not _UNSET:
            raise SceneStageError("SCENE_ROOT_PROTECTED", "root 不可重掛")
        self._require_unlocked(node_id, include_descendants=spatial)
        new_parent = node.parent_id
        if parent_id is not _UNSET:
            if parent_id not in self._nodes:
                raise SceneStageError("SCENE_PARENT_NOT_FOUND", f"父節點 {parent_id!r} 不存在")
            if parent_id == node_id or parent_id in self.descendants(node_id):
                raise SceneStageError("SCENE_CYCLE_DETECTED", f"把 {node_id!r} 掛到 {parent_id!r} 會形成環")
            self._require_unlocked(parent_id, include_descendants=False)
            new_parent = parent_id
        new = SceneNode(
            node_id, new_parent, node.kind,
            node.asset_ref if asset_ref is _UNSET else asset_ref,
            node.transform if transform is _UNSET else transform,
            node.locked,
        )
        self._nodes[node_id] = new
        return new

    def remove_node(self, node_id: str) -> List[str]:
        """移除節點與整個子樹；回傳被移除的 id（排序）。子樹含鎖定節點則整個拒絕。"""
        self.get_node(node_id)
        if node_id == ROOT_ID:
            raise SceneStageError("SCENE_ROOT_PROTECTED", "root 不可移除")
        self._require_unlocked(node_id, include_descendants=True)
        removed = [node_id] + self.descendants(node_id)
        for r in removed:
            del self._nodes[r]
        return sorted(removed)

    # ---- 世界座標 ----
    def compute_world_transform(self, node_id: str) -> WorldTransform:
        self.get_node(node_id)
        chain = list(reversed(self.ancestors(node_id))) + [node_id]
        m = _identity()
        for nid in chain:
            m = _matmul(m, _local_matrix(self._nodes[nid].transform))
        return _decompose(m)

    # ---- digest／序列化 ----
    def compute_stage_digest(self) -> str:
        return _sha256(self.to_dict())

    def to_dict(self) -> Dict[str, Any]:
        return {"schema_version": SCHEMA_VERSION, "nodes": [n.to_dict() for n in self.nodes()]}

    def to_json(self) -> str:
        return _canonical(self.to_dict())

    @classmethod
    def from_dict(cls, data: Any) -> "SceneStage":
        d = _only_keys(data, ("schema_version", "nodes"), "stage", "SCENE_SCHEMA_INVALID")
        if d["schema_version"] != SCHEMA_VERSION or isinstance(d["schema_version"], bool):
            raise SceneStageError("SCENE_SCHEMA_INVALID", f"不支援的 schema_version={d['schema_version']!r}")
        if not isinstance(d["nodes"], list) or len(d["nodes"]) > MAX_NODES:
            raise SceneStageError("SCENE_SCHEMA_INVALID", "nodes 必須是長度 <= MAX_NODES 的陣列")
        parsed: Dict[str, SceneNode] = {}
        for raw in d["nodes"]:
            n = SceneNode.from_dict(raw)
            if n.node_id in parsed:
                raise SceneStageError("SCENE_NODE_EXISTS", f"節點 {n.node_id!r} 重複")
            parsed[n.node_id] = n
        root = parsed.get(ROOT_ID)
        if root is None or root.kind != "root" or root.parent_id is not None:
            raise SceneStageError("SCENE_SCHEMA_INVALID", "必須有 parent_id=None 的 root 節點")
        for n in parsed.values():
            if n.node_id != ROOT_ID and (n.kind == "root" or n.parent_id is None):
                raise SceneStageError("SCENE_ROOT_PROTECTED", f"節點 {n.node_id!r} 不可為第二個 root")
            if n.parent_id is not None and n.parent_id not in parsed:
                raise SceneStageError("SCENE_PARENT_NOT_FOUND", f"節點 {n.node_id!r} 的父節點 {n.parent_id!r} 不存在")
        stage = cls()
        stage._nodes = parsed
        for nid in parsed:  # 防環（ancestors 內含偵測）
            stage.ancestors(nid)
        return stage

    @classmethod
    def from_json(cls, text: str) -> "SceneStage":
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise SceneStageError("SCENE_SCHEMA_INVALID", f"JSON 無法解析：{exc}") from None
        return cls.from_dict(data)


# ---------------------------------------------------------------------------
# LightingRig
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class LightSpec:
    light_id: str
    light_type: str
    intensity: float = 1.0
    color_temp_k: float = 5600.0
    position: Optional[Tuple[float, float, float]] = None
    enabled: bool = True
    locked: bool = False

    def __post_init__(self) -> None:
        _check_id(self.light_id, "light_id", "LIGHT_INVALID")
        if self.light_type not in LIGHT_TYPES:
            raise SceneStageError("LIGHT_INVALID", f"light_type 必須是 {LIGHT_TYPES}（得到 {self.light_type!r}）")
        object.__setattr__(self, "intensity", _num(self.intensity, "intensity", "LIGHT_INVALID",
                                                   lo=0.0, hi=LIGHT_MAX_INTENSITY))
        object.__setattr__(self, "color_temp_k", _num(self.color_temp_k, "color_temp_k", "LIGHT_INVALID",
                                                      lo=LIGHT_MIN_KELVIN, hi=LIGHT_MAX_KELVIN))
        if self.light_type == "ambient":
            if self.position is not None:
                raise SceneStageError("LIGHT_INVALID", "ambient 燈不可帶 position")
        else:
            if self.position is None:
                raise SceneStageError("LIGHT_INVALID", f"{self.light_type} 燈必須提供 position")
            object.__setattr__(self, "position", _vec3(self.position, "position", "LIGHT_INVALID",
                                                       lo=-MAX_ABS_POSITION, hi=MAX_ABS_POSITION))
        if not isinstance(self.enabled, bool) or not isinstance(self.locked, bool):
            raise SceneStageError("LIGHT_INVALID", "enabled／locked 必須是 bool")

    def to_dict(self) -> Dict[str, Any]:
        return {"light_id": self.light_id, "light_type": self.light_type, "intensity": self.intensity,
                "color_temp_k": self.color_temp_k,
                "position": None if self.position is None else list(self.position),
                "enabled": self.enabled, "locked": self.locked}

    @classmethod
    def from_dict(cls, data: Any) -> "LightSpec":
        d = _only_keys(data, ("light_id", "light_type", "intensity", "color_temp_k", "position", "enabled", "locked"),
                       "light", "LIGHT_INVALID")
        pos = d["position"]
        return cls(d["light_id"], d["light_type"], d["intensity"], d["color_temp_k"],
                   tuple(pos) if isinstance(pos, list) else pos, d["enabled"], d["locked"])


class LightingRig:
    def __init__(self) -> None:
        self._lights: Dict[str, LightSpec] = {}

    def get_light(self, light_id: str) -> LightSpec:
        light = self._lights.get(light_id) if isinstance(light_id, str) else None
        if light is None:
            raise SceneStageError("LIGHT_NOT_FOUND", f"燈光 {light_id!r} 不存在")
        return light

    def lights(self) -> List[LightSpec]:
        return [self._lights[k] for k in sorted(self._lights)]

    def add_light(self, light_id: str, light_type: str, *, intensity: float = 1.0, color_temp_k: float = 5600.0,
                  position: Optional[Tuple[float, float, float]] = None, enabled: bool = True,
                  locked: bool = False) -> LightSpec:
        light = LightSpec(light_id, light_type, intensity, color_temp_k, position, enabled, locked)
        if light_id in self._lights:
            raise SceneStageError("LIGHT_EXISTS", f"燈光 {light_id!r} 已存在")
        self._lights[light_id] = light
        return light

    def update_light(self, light_id: str, *, intensity: Any = _UNSET, color_temp_k: Any = _UNSET,
                     position: Any = _UNSET, enabled: Any = _UNSET) -> LightSpec:
        old = self.get_light(light_id)
        if old.locked:
            raise SceneStageError("LIGHT_LOCKED", f"燈光 {light_id!r} 已鎖定，拒絕覆寫")
        new = LightSpec(
            light_id, old.light_type,
            old.intensity if intensity is _UNSET else intensity,
            old.color_temp_k if color_temp_k is _UNSET else color_temp_k,
            old.position if position is _UNSET else position,
            old.enabled if enabled is _UNSET else enabled,
            old.locked,
        )
        self._lights[light_id] = new
        return new

    def remove_light(self, light_id: str) -> None:
        light = self.get_light(light_id)
        if light.locked:
            raise SceneStageError("LIGHT_LOCKED", f"燈光 {light_id!r} 已鎖定，拒絕移除")
        del self._lights[light_id]

    def set_locked(self, light_id: str, locked: bool) -> LightSpec:
        old = self.get_light(light_id)
        new = LightSpec(old.light_id, old.light_type, old.intensity, old.color_temp_k, old.position,
                        old.enabled, locked)
        self._lights[light_id] = new
        return new

    def to_dict(self) -> Dict[str, Any]:
        return {"schema_version": SCHEMA_VERSION, "lights": [l.to_dict() for l in self.lights()]}

    def compute_digest(self) -> str:
        return _sha256(self.to_dict())

    @classmethod
    def from_dict(cls, data: Any) -> "LightingRig":
        d = _only_keys(data, ("schema_version", "lights"), "lighting", "LIGHT_INVALID")
        if d["schema_version"] != SCHEMA_VERSION or not isinstance(d["lights"], list):
            raise SceneStageError("LIGHT_INVALID", "schema_version 或 lights 不合法")
        rig = cls()
        for raw in d["lights"]:
            light = LightSpec.from_dict(raw)
            if light.light_id in rig._lights:
                raise SceneStageError("LIGHT_EXISTS", f"燈光 {light.light_id!r} 重複")
            rig._lights[light.light_id] = light
        return rig


# ---------------------------------------------------------------------------
# MultiCamRig
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class CameraSpec:
    camera_id: str
    yaw: float = 25.0
    pitch: float = 20.0
    distance: float = 8.0
    fov: float = 50.0
    locked: bool = False

    def __post_init__(self) -> None:
        _check_id(self.camera_id, "camera_id", "CAMERA_INVALID")
        c = "CAMERA_INVALID"
        object.__setattr__(self, "yaw", _num(self.yaw, "yaw", c, lo=-CAMERA_MAX_ABS_YAW, hi=CAMERA_MAX_ABS_YAW))
        object.__setattr__(self, "pitch", _num(self.pitch, "pitch", c, lo=CAMERA_MIN_PITCH, hi=CAMERA_MAX_PITCH))
        object.__setattr__(self, "distance", _num(self.distance, "distance", c,
                                                  lo=CAMERA_MIN_DISTANCE, hi=CAMERA_MAX_DISTANCE))
        object.__setattr__(self, "fov", _num(self.fov, "fov", c, lo=CAMERA_MIN_FOV, hi=CAMERA_MAX_FOV))
        if not isinstance(self.locked, bool):
            raise SceneStageError(c, "locked 必須是 bool")

    def to_previs_dict(self) -> Dict[str, float]:
        return {"yaw": self.yaw, "pitch": self.pitch, "distance": self.distance, "fov": self.fov}

    def to_dict(self) -> Dict[str, Any]:
        return {"camera_id": self.camera_id, **self.to_previs_dict(), "locked": self.locked}

    @classmethod
    def from_dict(cls, data: Any) -> "CameraSpec":
        d = _only_keys(data, ("camera_id", "yaw", "pitch", "distance", "fov", "locked"), "camera", "CAMERA_INVALID")
        return cls(d["camera_id"], d["yaw"], d["pitch"], d["distance"], d["fov"], d["locked"])


class MultiCamRig:
    def __init__(self) -> None:
        self._cams: Dict[str, CameraSpec] = {}
        self._active: Optional[str] = None

    @property
    def active_camera_id(self) -> Optional[str]:
        return self._active

    def get_camera(self, camera_id: str) -> CameraSpec:
        cam = self._cams.get(camera_id) if isinstance(camera_id, str) else None
        if cam is None:
            raise SceneStageError("CAMERA_NOT_FOUND", f"機位 {camera_id!r} 不存在")
        return cam

    def cameras(self) -> List[CameraSpec]:
        return [self._cams[k] for k in sorted(self._cams)]

    def add_camera(self, camera_id: str, *, yaw: float = 25.0, pitch: float = 20.0, distance: float = 8.0,
                   fov: float = 50.0, locked: bool = False) -> CameraSpec:
        cam = CameraSpec(camera_id, yaw, pitch, distance, fov, locked)
        if camera_id in self._cams:
            raise SceneStageError("CAMERA_EXISTS", f"機位 {camera_id!r} 已存在")
        self._cams[camera_id] = cam
        if self._active is None:
            self._active = camera_id
        return cam

    def update_camera(self, camera_id: str, *, yaw: Any = _UNSET, pitch: Any = _UNSET, distance: Any = _UNSET,
                      fov: Any = _UNSET) -> CameraSpec:
        old = self.get_camera(camera_id)
        if old.locked:
            raise SceneStageError("CAMERA_LOCKED", f"機位 {camera_id!r} 已鎖定，拒絕覆寫")
        new = CameraSpec(
            camera_id,
            old.yaw if yaw is _UNSET else yaw,
            old.pitch if pitch is _UNSET else pitch,
            old.distance if distance is _UNSET else distance,
            old.fov if fov is _UNSET else fov,
            old.locked,
        )
        self._cams[camera_id] = new
        return new

    def remove_camera(self, camera_id: str) -> None:
        cam = self.get_camera(camera_id)
        if cam.locked:
            raise SceneStageError("CAMERA_LOCKED", f"機位 {camera_id!r} 已鎖定，拒絕移除")
        del self._cams[camera_id]
        if self._active == camera_id:
            self._active = sorted(self._cams)[0] if self._cams else None

    def set_locked(self, camera_id: str, locked: bool) -> CameraSpec:
        old = self.get_camera(camera_id)
        new = CameraSpec(old.camera_id, old.yaw, old.pitch, old.distance, old.fov, locked)
        self._cams[camera_id] = new
        return new

    def set_active(self, camera_id: str) -> CameraSpec:
        cam = self.get_camera(camera_id)  # CAMERA_NOT_FOUND
        self._active = camera_id
        return cam

    def export_previs_camera_dict(self, camera_id: Optional[str] = None) -> Dict[str, float]:
        """輸出 ``render_previs_3d`` 可消費的 ``{yaw, pitch, distance, fov}``。camera_id=None 取 active。"""
        target = self._active if camera_id is None else camera_id
        if target is None:
            raise SceneStageError("CAMERA_NOT_FOUND", "沒有 active 機位")
        return self.get_camera(target).to_previs_dict()

    def to_dict(self) -> Dict[str, Any]:
        return {"schema_version": SCHEMA_VERSION, "active_camera_id": self._active,
                "cameras": [c.to_dict() for c in self.cameras()]}

    def compute_digest(self) -> str:
        return _sha256(self.to_dict())

    @classmethod
    def from_dict(cls, data: Any) -> "MultiCamRig":
        d = _only_keys(data, ("schema_version", "active_camera_id", "cameras"), "cameras", "CAMERA_INVALID")
        if d["schema_version"] != SCHEMA_VERSION or not isinstance(d["cameras"], list):
            raise SceneStageError("CAMERA_INVALID", "schema_version 或 cameras 不合法")
        rig = cls()
        for raw in d["cameras"]:
            cam = CameraSpec.from_dict(raw)
            if cam.camera_id in rig._cams:
                raise SceneStageError("CAMERA_EXISTS", f"機位 {cam.camera_id!r} 重複")
            rig._cams[cam.camera_id] = cam
        active = d["active_camera_id"]
        if active is not None and active not in rig._cams:
            raise SceneStageError("CAMERA_NOT_FOUND", f"active_camera_id {active!r} 不存在")
        if active is None and rig._cams:
            raise SceneStageError("CAMERA_INVALID", "有機位但 active_camera_id 為 None")
        rig._active = active
        return rig


def export_previs_camera_dict(rig: MultiCamRig, camera_id: Optional[str] = None) -> Dict[str, float]:
    """模組級純函式版本（行為同 ``MultiCamRig.export_previs_camera_dict``）。"""
    return rig.export_previs_camera_dict(camera_id)


def compute_scene_digest(stage: SceneStage, lighting: LightingRig, cameras: MultiCamRig) -> str:
    """場景樹＋燈光＋機位的整體確定性指紋（64 hex）。"""
    return _sha256({"stage": stage.compute_stage_digest(), "lighting": lighting.compute_digest(),
                    "cameras": cameras.compute_digest()})


__all__ = [
    "SceneStageError", "Transform3D", "WorldTransform", "SceneNode", "SceneStage",
    "LightSpec", "LightingRig", "CameraSpec", "MultiCamRig",
    "export_previs_camera_dict", "compute_scene_digest",
    "ROOT_ID", "NODE_KINDS", "LIGHT_TYPES", "SCHEMA_VERSION",
]
