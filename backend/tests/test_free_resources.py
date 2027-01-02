"""W-fusion: free-resources registry endpoint (read-only)."""
import json
import os

import pytest
from fastapi import HTTPException

from app.api.free_resources import get_registry, registry_path


def test_registry_path_env_override(tmp_path, monkeypatch):
    monkeypatch.setenv("FREEVR_REGISTRY", str(tmp_path / "r.json"))
    assert registry_path() == tmp_path / "r.json"


def test_get_registry_reads_file(tmp_path, monkeypatch):
    p = tmp_path / "r.json"
    p.write_text(json.dumps({"sources": [{"id": "x"}]}), encoding="utf-8")
    monkeypatch.setenv("FREEVR_REGISTRY", str(p))
    assert get_registry() == {"sources": [{"id": "x"}]}


def test_get_registry_missing_file(monkeypatch, tmp_path):
    monkeypatch.setenv("FREEVR_REGISTRY", str(tmp_path / "no.json"))
    with pytest.raises(HTTPException) as exc:
        get_registry()
    assert exc.value.status_code == 404


def test_default_registry_categories():
    os.environ.pop("FREEVR_REGISTRY", None)
    path = registry_path()
    if not path.exists():
        pytest.skip("registry not built on this machine")
    data = get_registry()
    cats = {s.get("category") for s in data.get("sources", [])}
    assert cats <= {"music", "sfx", "font"}
    assert len(data.get("guides", [])) == 16
    assert data["meta"]["itemsTotal"] == 141
