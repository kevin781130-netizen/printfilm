"""H3 S3-5｜FL2VA auto 路由選擇（H3 S3b-2 起：生產預設為 manifest 驅動路線表）。

規格 V3 P3-4：實機成本／可用性數據入 backlog（負責人 STEP Chief，GPU 切片授權後）。本模組不讀實機／GPU
數據、不呼叫任何行程或網路，也不重寫閘門：每個候選路由都必須通過既有的 ``fl2va_generator.preflight``
（manifest 註冊、政策分級、sha、restricted ack），通不過就不選；全部通不過 → ``NO_ELIGIBLE_ROUTE``
（不提供預設路由）。路由從不啟用 GPU（preflight 不帶 GPU 欄位）。

H3 S3b-2：``select_route`` 的生產預設（不傳 ``table``）改由 **registry 已登錄的 fl2va/ref2va
manifest** 產生候選（``manifest_route_rows``）：availability＝是否登錄、est_cost＝manifest 宣告值
（目前沒有宣告 → null）；選擇先過濾 availability，再取非 null 最低 est_cost；全部 null 時用登錄順序
（fl2va 先登錄即優先）並在 ``cost_note`` 註明無成本資料。registry 沒有任何候選 → ``ROUTE_TABLE_EMPTY``
fail-closed，**不靜默回退 mock**。``MOCK_ROUTE_TABLE`` 僅留作 tests 的顯式 fixture。
"""
from __future__ import annotations

import copy
from math import isfinite
from typing import Any, Mapping

from app.services.fl2va_generator import Fl2vaPreflightError, preflight
from app.services.fl2va_manifest import Fl2vaManifestRegistry

KNOWN_ENGINES = frozenset({"minimax-h3-fl2va", "minimax-h3-ref2va-comfyui"})
BASIS, SOURCE = "ESTIMATED", "MOCK"
SOURCE_MANIFEST = "MANIFEST"
BACKLOG = "real cost/availability data is backlog: owner STEP Chief, after the GPU slice is authorised; nothing here is measured"
_ROW_KEYS = {"route_id", "engine", "manifest_id", "est_cost", "est_available", "basis", "source"}
_REQUEST_KEYS = {"lora_refs", "allow_restricted", "restricted_ack_ids"}      # 路由請求絕不帶 GPU／manifest 欄位

# 全部為示意用的 MOCK 數字（單位無意義），不得當成實測。僅供 tests 顯式傳入（H3 S3b-2）。
MOCK_ROUTE_TABLE: tuple[dict[str, Any], ...] = (
    {"route_id": "mock-fl2va-sdcpp", "engine": "minimax-h3-fl2va", "manifest_id": "mock-fl2va-sdcpp",
     "est_cost": 3.0, "est_available": True, "basis": BASIS, "source": SOURCE},
    {"route_id": "mock-ref2va-comfyui", "engine": "minimax-h3-ref2va-comfyui", "manifest_id": "mock-ref2va-comfyui",
     "est_cost": 5.0, "est_available": True, "basis": BASIS, "source": SOURCE},
)
_DEFAULT = object()


class Fl2vaRouteError(ValueError):
    def __init__(self, code: str, message: str, rejected: list[tuple[str, str]] | None = None) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.rejected = rejected or []


def _nonempty(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _validate_table(table: Any) -> list[dict[str, Any]]:
    if not isinstance(table, (list, tuple)) or not table:
        raise Fl2vaRouteError("ROUTE_TABLE_EMPTY", "the route table must be a non-empty list")
    seen: set[str] = set()
    for item in table:
        if not (isinstance(item, Mapping) and set(item) == _ROW_KEYS):
            raise Fl2vaRouteError("ROUTE_TABLE_INVALID", "each row must be exactly " + ", ".join(sorted(_ROW_KEYS)))
        cost = item["est_cost"]
        # H3 S3b-2: manifest-driven rows carry est_cost=None until a manifest declares a cost.
        cost_ok = cost is None or (type(cost) in (int, float) and isfinite(cost) and cost >= 0)
        if not (_nonempty(item["route_id"]) and _nonempty(item["engine"]) and _nonempty(item["manifest_id"])
                and cost_ok and type(item["est_available"]) is bool
                and item["basis"] == BASIS and item["source"] in (SOURCE, SOURCE_MANIFEST)):
            raise Fl2vaRouteError("ROUTE_TABLE_INVALID",
                                  "row values must be ESTIMATED basis, finite non-negative or null cost, bool availability, MOCK/MANIFEST source")
        if item["route_id"] in seen:
            raise Fl2vaRouteError("ROUTE_TABLE_INVALID", f"duplicate route_id {item['route_id']!r}")
        seen.add(item["route_id"])
    return [dict(item) for item in table]


def manifest_route_rows(registry: Any) -> list[dict[str, Any]]:
    """Manifest-driven candidate rows (H3 S3b-2 production default).

    Only fl2va/ref2va manifests already registered in ``registry`` become candidates:
    availability = registered; est_cost = the manifest-declared value (no manifest declares a
    cost today, so every row carries None). Rows keep registration order — with all-null costs
    the first registered route (fl2va when registered first) wins.
    """
    rows: list[dict[str, Any]] = []
    entries = registry.entries() if isinstance(registry, Fl2vaManifestRegistry) else {}
    for mid in entries:
        if mid not in KNOWN_ENGINES:
            continue
        rows.append({"route_id": mid, "engine": mid, "manifest_id": mid,
                     "est_cost": None, "est_available": registry.get(mid) is not None,
                     "basis": BASIS, "source": SOURCE_MANIFEST})
    return rows


def select_route(request: Any, *, registry: Any, table: Any = _DEFAULT, policy: Mapping[str, Mapping[str, Any]] | None = None,
                 decisions_path: Any = None, inventory_path: Any = None) -> dict[str, Any]:
    if not isinstance(registry, Fl2vaManifestRegistry):
        raise Fl2vaRouteError("ROUTE_REGISTRY_INVALID", "a Fl2vaManifestRegistry is required")
    if not (isinstance(request, dict) and "lora_refs" in request and set(request) <= _REQUEST_KEYS and isinstance(request["lora_refs"], list)):
        raise Fl2vaRouteError("ROUTE_REQUEST_INVALID", "request must be {lora_refs[, allow_restricted, restricted_ack_ids]}")
    # H3 S3b-2: production default = manifest-driven rows; empty registry fails closed (no mock fallback).
    if table is _DEFAULT:
        default_rows = manifest_route_rows(registry)
        if not default_rows:
            raise Fl2vaRouteError("ROUTE_TABLE_EMPTY",
                                  "no registered fl2va/ref2va manifest in the registry; refusing to fall back to the mock table")
        rows = _validate_table(default_rows)
    else:
        rows = _validate_table(table)

    rejected: list[tuple[str, str]] = []
    eligible: list[tuple[Any, str, dict[str, Any], dict[str, Any]]] = []
    for item in rows:
        if item["engine"] not in KNOWN_ENGINES:
            rejected.append((item["route_id"], "ENGINE_UNKNOWN"))
        elif not item["est_available"]:
            rejected.append((item["route_id"], "ESTIMATED_UNAVAILABLE"))
        else:
            try:
                result = preflight({"manifest_id": item["manifest_id"], **copy.deepcopy(request)}, registry=registry, policy=policy,
                                   decisions_path=decisions_path, inventory_path=inventory_path)
            except Fl2vaPreflightError as exc:
                rejected.append((item["route_id"], exc.code))
            else:
                eligible.append((item["est_cost"], item["route_id"], item, result))
    if not eligible:
        raise Fl2vaRouteError("NO_ELIGIBLE_ROUTE", "no route passed the estimated-availability and preflight checks", rejected)
    # H3 S3b-2: prefer the lowest non-null est_cost (tie -> route_id); with all-null costs the
    # registration order decides (manifest rows are built in registration order).
    costed = [entry for entry in eligible if entry[0] is not None]
    if costed:
        cost, route_id, item, result = min(costed, key=lambda entry: (entry[0], entry[1]))
    else:
        cost, route_id, item, result = eligible[0]
    return {"selected": route_id, "engine": item["engine"], "manifest_id": item["manifest_id"], "est_cost": cost,
            "estimated": True, "basis": item["basis"], "data_source": item["source"], "backlog": BACKLOG,
            "cost_note": (None if cost is not None
                          else "no cost data declared by the manifest; registration order applied"),
            "preflight": result, "rejected": rejected, "considered": len(rows)}
