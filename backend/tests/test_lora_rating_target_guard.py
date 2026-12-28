"""H3 S2 P3-2-C mount P3 fixes: POST /api/lora/rating-target sits behind the same local-only guard and validates its input strictly."""
from __future__ import annotations

import json

import httpx
import pytest
from fastapi import FastAPI

from app.api import lora_rating_decisions as api
from app.printfilm_studio import h3_model_inventory as inv

URL = "/api/lora/rating-target"
SWAP, SWAP_ID = "h3_character_swap_v1.5.safetensors", "h3s1-008"
JSON_HDR = {"content-type": "application/json"}


@pytest.fixture
def spy(monkeypatch):
    """Records any inventory read: a refused request must never get as far as resolving a target."""
    calls = []
    real = inv.load_h3_inventory
    monkeypatch.setattr(inv, "load_h3_inventory", lambda *a, **k: (calls.append(1), real(*a, **k))[1])
    return calls


def client(host="127.0.0.1", base="http://127.0.0.1:8000"):
    app = FastAPI()
    app.include_router(api.router, prefix="/api")
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=(host, 5000)), base_url=base)


async def post(headers=None, payload=None, host="127.0.0.1", base="http://127.0.0.1:8000"):
    async with client(host, base) as c:
        return await c.post(URL, content=json.dumps(payload if payload is not None else {"filename": SWAP}), headers=headers)


async def test_baseline_legitimate_request_resolves(spy):
    r = await post(JSON_HDR)
    assert r.status_code == 200 and r.json() == {"id": SWAP_ID, "restricted": True}
    assert spy


@pytest.mark.parametrize("headers", [
    {**JSON_HDR, "origin": "https://evil.example"},
    {**JSON_HDR, "origin": "http://evillocalhost"},
    {**JSON_HDR, "origin": "null"},
    {**JSON_HDR, "sec-fetch-site": "cross-site"},
    {**JSON_HDR, "sec-fetch-site": "same-site"},
    {**JSON_HDR, "x-forwarded-for": "203.0.113.9"},
    {**JSON_HDR, "forwarded": "for=203.0.113.9"},
    {**JSON_HDR, "x-real-ip": "203.0.113.9"},
])
async def test_browser_and_proxy_shapes_are_refused_before_any_lookup(spy, headers):
    r = await post(headers)
    assert r.status_code == 403 and r.json()["code"] == "LORA_LOCAL_ONLY"
    assert not spy


@pytest.mark.parametrize("ctype", ["text/plain", "text/plain;charset=UTF-8", "application/x-www-form-urlencoded", "multipart/form-data; boundary=x"])
async def test_non_json_content_type_is_415_even_with_evil_origin(spy, ctype):
    r = await post({"content-type": ctype})
    assert r.status_code == 415 and r.json()["code"] == "LORA_CONTENT_TYPE_INVALID"
    assert not spy
    r = await post({"content-type": ctype, "origin": "https://evil.example"})
    assert r.status_code == 403 and r.json()["code"] == "LORA_LOCAL_ONLY"
    assert not spy


async def test_missing_content_type_is_refused(spy):
    r = await post({})
    assert r.status_code == 415 and not spy


@pytest.mark.parametrize("base", ["http://attacker.example", "http://127.0.0.1.evil.com:8000", "http://evillocalhost"])
async def test_host_outside_the_whitelist_is_refused(spy, base):
    r = await post(JSON_HDR, base=base)
    assert r.status_code == 403 and r.json()["code"] == "LORA_LOCAL_ONLY"
    assert not spy


@pytest.mark.parametrize("peer", ["203.0.113.9", "127.0.0.2", "10.0.0.5"])
async def test_non_local_peer_is_refused(spy, peer):
    r = await post(JSON_HDR, host=peer)
    assert r.status_code == 403 and r.json()["code"] == "LORA_LOCAL_ONLY"
    assert not spy


# ------------------------------------------------------------------ kind and path-segment checks
@pytest.mark.parametrize("kind", ["checkpoints", "vae", "clip", "unet", "Loras", "lora", ""])
async def test_inventory_entry_of_another_kind_is_never_a_rating_target(monkeypatch, kind):
    row = {"id": SWAP_ID, "kind": kind, "rel_path": f"ComfyUI/models/{kind or 'x'}/{SWAP}", "sha256": "a" * 64}
    monkeypatch.setattr(inv, "load_h3_inventory", lambda: {"entries": [row]})
    r = await post(JSON_HDR)
    assert r.status_code == 404 and r.json()["code"] == "LORA_NOT_REGISTERED"
    assert "id" not in r.json() and "restricted" not in r.json()


@pytest.mark.parametrize("filename", [
    "../h3_character_swap_v1.5.safetensors", "..\\h3_character_swap_v1.5.safetensors", "a/../h3_character_swap_v1.5.safetensors",
    "/etc/passwd", "\\windows\\system32", "C:\\Windows\\x.safetensors", "C:/Windows/x.safetensors", "c:x.safetensors",
    "loras//x.safetensors", "./x.safetensors", "loras/./x.safetensors", "loras/", "/", "..", ".",
])
async def test_path_traversal_absolute_and_drive_filenames_are_refused_before_the_inventory_is_read(spy, filename):
    r = await post(JSON_HDR, {"filename": filename})
    assert r.status_code == 422 and r.json()["code"] == "LORA_FIELD_INVALID"
    assert not spy


@pytest.mark.parametrize("payload", [{"filename": ""}, {"filename": 1}, {"filename": None}, {"filename": ["x"]}, {}, {"filename": SWAP, "extra": 1},
                                     {"filename": "a\x00b"}, {"filename": "a\nb"}, {"filename": "x" * 513}])
async def test_malformed_bodies_are_refused(spy, payload):
    r = await post(JSON_HDR, payload)
    assert r.status_code == 422 and r.json()["code"] == "LORA_FIELD_INVALID"
    assert not spy
