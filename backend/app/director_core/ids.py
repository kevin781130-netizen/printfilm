"""KNIFE 01 — 統一 ID 規範（KNIFE_01_PLAN §3 / KNIFE 01-C）。

新物件 ID: ``<type>_<32 lowercase hex>``，type 見 ``ID_TYPES``。
舊 int 主鍵以 ``legacy:<table>:<id>`` 包裝，可原樣還原且結果穩定。
character_id 沿用既有 32-hex（uuid4().hex），本模組不改寫既有值。

不依賴 ORM；可獨立以 importlib 載入。
"""

from __future__ import annotations

import re
import uuid
from typing import Any, Dict, Optional

ID_TYPES = (
    "project",
    "series",
    "episode",
    "scene",
    "sequence",
    "shot",
    "character",
    "asset",
    "job",
    "revision",
)

_TYPE_SET = frozenset(ID_TYPES)
_NEW_RE = re.compile(r"^([a-z]+)_([0-9a-f]{32})\Z")
_LEGACY_RE = re.compile(r"^legacy:([A-Za-z0-9_]+):(0|[1-9][0-9]*)\Z")
_HEX32_RE = re.compile(r"^[0-9a-f]{32}\Z")


class IDError(ValueError):
    """ID 格式或語意錯誤。"""


def new_id(type: str) -> str:  # noqa: A002 - 工單指定的參數名
    """產生新物件 ID：``<type>_<32hex>``。type 不在白名單時拋 IDError。"""
    if type not in _TYPE_SET:
        raise IDError(f"unknown id type: {type!r}; allowed: {sorted(_TYPE_SET)}")
    return f"{type}_{uuid.uuid4().hex}"


def is_valid(value: Any, expected_type: Optional[str] = None) -> bool:
    """檢查 ID 是否合法。

    - ``<type>_<32hex>``：type 必須在白名單；若給 expected_type 則必須相符。
    - ``legacy:<table>:<int>``：table 為英數/底線、int 無前導零（"0" 本身合法）。
    - 裸 32-hex（既有 character_id）視為合法 legacy 形式。
    """
    if not isinstance(value, str) or not value:
        return False
    m = _NEW_RE.match(value)
    if m:
        id_type = m.group(1)
        if id_type not in _TYPE_SET:
            return False
        if expected_type is not None and expected_type != id_type:
            return False
        return True
    if _LEGACY_RE.match(value):
        return expected_type is None
    if _HEX32_RE.match(value):
        return expected_type in (None, "character")
    return False


def wrap_legacy(table: str, int_id: Any) -> str:
    """把舊 int 主鍵包成 ``legacy:<table>:<id>``。table 必須是英數/底線。"""
    if not isinstance(table, str) or not re.fullmatch(r"[A-Za-z0-9_]+", table):
        raise IDError(f"invalid legacy table name: {table!r}")
    try:
        n = int(int_id)
    except (TypeError, ValueError):
        raise IDError(f"legacy id must be an integer, got {int_id!r}") from None
    if n < 0:
        raise IDError(f"legacy id must be >= 0, got {n}")
    return f"legacy:{table}:{n}"


def parse(value: str) -> Dict[str, Any]:
    """解析 ID 為 dict：

    - 新式：``{"kind": "new", "type": <type>, "hex": <32hex>, "raw": value}``
    - legacy：``{"kind": "legacy", "table": <table>, "id": <int>, "raw": value}``
    - 既有 character 32-hex：``{"kind": "legacy_hex", "type": "character", "hex": <32hex>, "raw": value}``

    無法解析時拋 IDError。
    """
    if not isinstance(value, str) or not value:
        raise IDError("id must be a non-empty string")
    m = _NEW_RE.match(value)
    if m:
        id_type = m.group(1)
        if id_type not in _TYPE_SET:
            raise IDError(f"unknown id type: {id_type!r}")
        return {"kind": "new", "type": id_type, "hex": m.group(2), "raw": value}
    m = _LEGACY_RE.match(value)
    if m:
        return {"kind": "legacy", "table": m.group(1), "id": int(m.group(2)), "raw": value}
    if _HEX32_RE.match(value):
        return {"kind": "legacy_hex", "type": "character", "hex": value, "raw": value}
    raise IDError(f"unparseable id: {value!r}")
