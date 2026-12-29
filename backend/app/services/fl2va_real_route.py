"""Minimal REAL route registry (E2E one shot): routes registered in-process by trusted caller code only.

fail-closed: only RealRoute instances, known engine with a local video channel, finite non-negative cost,
an adapter implementing LocalVideoAdapter, unique route_id. Never reachable from a request payload.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from typing import Any


class RealRouteError(ValueError):
    pass


@dataclass(frozen=True)
class RealRoute:
    route_id: str
    engine: str
    manifest_id: str
    est_cost: float
    adapter: Any
    available: bool = True


_ROUTES: list[RealRoute] = []


def _nonempty(v: Any) -> bool:
    return isinstance(v, str) and bool(v.strip())


def register(route: Any) -> RealRoute:
    from app.services.engine_channels import LOCAL_VIDEO_CHANNEL_IDS
    from app.services.fl2va_dispatch import ENGINE_CHANNELS, LocalVideoAdapter

    if type(route) is not RealRoute:
        raise RealRouteError("only RealRoute instances can be registered")
    if not (_nonempty(route.route_id) and _nonempty(route.manifest_id)):
        raise RealRouteError("route_id and manifest_id must be non-empty")
    if ENGINE_CHANNELS.get(route.engine) not in LOCAL_VIDEO_CHANNEL_IDS:
        raise RealRouteError(f"engine {route.engine!r} has no local video channel")
    if not (type(route.est_cost) in (int, float) and isfinite(route.est_cost) and route.est_cost >= 0):
        raise RealRouteError("est_cost must be a finite non-negative number")
    if type(route.available) is not bool or not isinstance(route.adapter, LocalVideoAdapter):
        raise RealRouteError("available must be bool and adapter must implement LocalVideoAdapter")
    if any(r.route_id == route.route_id for r in _ROUTES):
        raise RealRouteError(f"duplicate route_id {route.route_id!r}")
    _ROUTES.append(route)
    return route


def registered() -> tuple[RealRoute, ...]:
    return tuple(_ROUTES)


def clear() -> None:
    _ROUTES.clear()
