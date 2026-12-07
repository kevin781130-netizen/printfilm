"""Authenticated model-library route and path-free catalog contract."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.printfilm_studio import model_library_routes as routes


def _scan():
    return {
        "schema_version": 1,
        "roots_scanned": ["/private/model-store"],
        "root_errors": [{"root": "/private/missing", "code": "ROOT_UNAVAILABLE",
                         "message": "configured model-pack root does not exist"}],
        "packs": [],
    }


@pytest.mark.asyncio
async def test_model_library_route_scans_only_configured_roots_and_returns_path_free_contract(monkeypatch):
    calls = []
    monkeypatch.setattr(routes, "ensure_enabled", lambda: None)
    monkeypatch.setattr(routes, "get_settings", lambda: SimpleNamespace(model_pack_roots=[Path("/private/model-store")]))
    monkeypatch.setattr(routes, "scan_model_pack_roots", lambda roots: calls.append(list(roots)) or _scan())

    result = await routes.read_model_library(user=SimpleNamespace(id=7))

    assert calls == [[Path("/private/model-store")]]
    assert result["discovery_enabled"] is True
    assert result["models"] == []
    assert "/private" not in json.dumps(result)


@pytest.mark.asyncio
async def test_model_library_route_reports_discovery_disabled_without_configured_roots(monkeypatch):
    monkeypatch.setattr(routes, "ensure_enabled", lambda: None)
    monkeypatch.setattr(routes, "get_settings", lambda: SimpleNamespace(model_pack_roots=[]))
    monkeypatch.setattr(routes, "scan_model_pack_roots", lambda roots: {"schema_version": 1, "roots_scanned": [], "root_errors": [], "packs": []})

    result = await routes.read_model_library(user=SimpleNamespace(id=7))

    assert result["discovery_enabled"] is False
    assert result["models"] == []
    assert result["loras"] == []


@pytest.mark.asyncio
async def test_model_library_route_respects_studio_feature_gate(monkeypatch):
    def disabled():
        raise HTTPException(status_code=404, detail="Printfilm Studio disabled")

    monkeypatch.setattr(routes, "ensure_enabled", disabled)
    monkeypatch.setattr(routes, "scan_model_pack_roots", lambda roots: pytest.fail("scan must not run while feature is disabled"))

    with pytest.raises(HTTPException) as error:
        await routes.read_model_library(user=SimpleNamespace(id=7))
    assert error.value.status_code == 404


def test_model_library_route_is_registered_on_printfilm_studio_router():
    assert any(route.path == "/printfilm-studio/model-library" for route in routes.router.routes)


def test_main_app_mounts_the_authenticated_model_library_endpoint():
    from app.main import app

    assert any(route.path == "/api/printfilm-studio/model-library" for route in app.routes)
