"""Shared in-memory model-library request cache for the Studio workspace."""
from __future__ import annotations

from time import monotonic

from .api import ModelLibraryCatalog, printfilmStudioApi

_CACHE_SECONDS = 30.0
_cached: ModelLibraryCatalog | None = None
_cached_at = 0.0
_pending = None


async def getModelLibraryCatalog(force: bool = False) -> ModelLibraryCatalog:
    """Reuse a recent inventory so opening a composer does not rehash model weights."""
    global _cached, _cached_at, _pending
    if not force and _cached is not None and monotonic() - _cached_at < _CACHE_SECONDS:
        return _cached
    if not force and _pending is not None:
        return await _pending
    request = printfilmStudioApi.modelLibrary()
    _pending = request
    try:
        result = await request
        _cached = result
        _cached_at = monotonic()
        return result
    finally:
        if _pending is request:
            _pending = None


def invalidateModelLibraryCatalog() -> None:
    global _cached, _cached_at
    _cached = None
    _cached_at = 0.0
