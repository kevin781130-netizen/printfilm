"""模型解耦 A｜超分階段介面（Protocol）與家族註冊表（純 stdlib）。

``h3_production_pipeline`` 不再綁死 ``SeedVR2UpscaleStage``：任何實作 ``run(...)`` 的物件皆可作為
超分階段；新家族以 :func:`register_upscale_family` 註冊工廠，即可由 slot／manifest 無痛替換。
"""
from __future__ import annotations

import re
import threading
from pathlib import Path
from typing import Any, Callable, Protocol, runtime_checkable

_FAMILY_RE = re.compile(r"^[a-z][a-z0-9_\-]{1,39}$")


@runtime_checkable
class UpscaleStage(Protocol):
    def run(
        self,
        input_path: str | Path,
        output_path: str | Path,
        *,
        source_width: int,
        source_height: int,
        target_width: int = 1920,
        target_height: int = 1080,
        fps: int = 24,
    ) -> Path: ...


def is_upscale_stage(obj: Any) -> bool:
    """物件（非類別）且具可呼叫的 ``run``。"""
    return (not isinstance(obj, type)) and callable(getattr(obj, "run", None))


class UpscaleRegistryError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


_LOCK = threading.RLock()
_FACTORIES: dict[str, Callable[..., Any]] = {}


def register_upscale_family(family: str, factory: Callable[..., Any], *, replace: bool = False) -> None:
    if type(family) is not str or not _FAMILY_RE.match(family):
        raise UpscaleRegistryError("UPSCALE_FAMILY_INVALID", "family must match ^[a-z][a-z0-9_-]{1,39}$")
    if not callable(factory):
        raise UpscaleRegistryError("UPSCALE_FACTORY_INVALID", "factory must be callable")
    with _LOCK:
        if family in _FACTORIES and not replace:
            raise UpscaleRegistryError("UPSCALE_FAMILY_EXISTS", f"{family} already registered")
        _FACTORIES[family] = factory


def unregister_upscale_family(family: str) -> None:
    with _LOCK:
        _FACTORIES.pop(family, None)


def registered_upscale_families() -> list[str]:
    _ensure_builtin()
    with _LOCK:
        return sorted(_FACTORIES)


def _ensure_builtin() -> None:
    with _LOCK:
        if "seedvr2" not in _FACTORIES:
            from app.services.cinema_post_pipeline import SeedVR2UpscaleStage  # 延後匯入避免循環

            _FACTORIES["seedvr2"] = SeedVR2UpscaleStage


def build_upscale_stage(family: str, models_index_path: str | Path, **kwargs: Any) -> Any:
    """依家族建立超分階段；未註冊家族或產物不符介面 → fail-closed。"""
    _ensure_builtin()
    with _LOCK:
        factory = _FACTORIES.get(family) if type(family) is str else None
    if factory is None:
        raise UpscaleRegistryError("UPSCALE_FAMILY_UNKNOWN", f"upscale family {family!r} is not registered")
    stage = factory(models_index_path, **kwargs)
    if not is_upscale_stage(stage):
        raise UpscaleRegistryError("UPSCALE_STAGE_INVALID", "factory result has no callable run()")
    return stage
