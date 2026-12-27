"""H3 S2 P3-2-B: POST /api/lora/rating-decisions (local-only form in front of the append-only writer)."""
from __future__ import annotations

import json

import httpx
import pytest
from fastapi import FastAPI

from app.api import lora_rating_decisions as api
from app.printfilm_studio import h3_model_inventory as inv
from app.services import h3_rating_decisions as w

ENV = "FILMPRINT_H3_RATING_DECISIONS"
SWAP_ID, COMBAT_ID = "h3s1-008", "h3s1-058"
URL = "/api/lora/rating-decisions"


def _sha(lora_id):
    return next((e["sha256"] for e in inv.load_h3_inventory()["entries"] if e["id"] == lora_id), "0" * 64)


def body(lora_id=SWAP_ID, **over):
    b = {"id": lora_id, "sha256": _sha(lora_id), "content_rating": "nsfw", "confirmer": "user",
         "rating_source": "operator_review", "rating_decision_id": "dec-001"}
    b.update(over)
    return {k: v for k, v in b.items() if v is not ...}


@pytest.fixture
def path(tmp_path, monkeypatch):
    p = tmp_path / "decisions.jsonl"
    monkeypatch.setenv(ENV, str(p))
    return p


def make_app():
    app = FastAPI()
    app.include_router(api.router, prefix="/api")
    return app


def client(host="127.0.0.1", app=None):
    transport = httpx.ASGITransport(app=app or make_app(), client=(host, 50000))
    return httpx.AsyncClient(transport=transport, base_url="http://test")


def lines(p):
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


async def post(payload, host="127.0.0.1", headers=None, content=None):
    async with client(host) as c:
        if content is not None:
            return await c.post(URL, content=content, headers=headers or {"content-type": "application/json"})
        return await c.post(URL, json=payload, headers=headers)


async def test_success_records_and_returns_the_contract_shape(path):
    r = await post(body())
    assert r.status_code == 200
    assert r.json() == {"status": "recorded", "id": SWAP_ID, "sha256": _sha(SWAP_ID), "content_rating": "nsfw"}
    [row] = lines(path)
    assert row["confirmer"] == "user" and row["rating_source"] == "operator_review" and row["rating_decision_id"] == "dec-001"
    assert row["decided_at"].endswith("Z")


@pytest.mark.parametrize("host", ["127.0.0.1", "::1", "localhost"])
async def test_local_sources_are_accepted(path, host):
    assert (await post(body(), host=host)).status_code == 200


@pytest.mark.parametrize("host", ["192.168.1.5", "10.0.0.1", "8.8.8.8", "0.0.0.0", "127.0.0.2", "127.0.0.1.evil.com", "evil-localhost", "", "LOCALHOST.evil"])
async def test_non_local_sources_get_local_only_and_nothing_is_written(path, host):
    r = await post(body(), host=host)
    assert r.status_code == 403 and r.json()["code"] == "LORA_LOCAL_ONLY" and "message" in r.json()
    assert not path.exists()


@pytest.mark.parametrize("hdr", ["x-forwarded-for", "x-real-ip", "forwarded", "x-forwarded-host"])
async def test_proxy_headers_mean_a_non_local_origin_is_possible_so_it_is_refused(path, hdr):
    r = await post(body(), headers={hdr: "203.0.113.9"})
    assert r.status_code == 403 and r.json()["code"] == "LORA_LOCAL_ONLY"
    assert not path.exists()


async def test_missing_client_address_is_refused(path):
    app = make_app()
    app.dependency_overrides[api.get_client_host] = lambda: None
    async with client(app=app) as c:
        r = await c.post(URL, json=body())
    assert r.status_code == 403 and r.json()["code"] == "LORA_LOCAL_ONLY"


async def test_source_is_injectable_for_tests_via_dependency(path):
    app = make_app()
    app.dependency_overrides[api.get_client_host] = lambda: "203.0.113.9"
    async with client(app=app) as c:
        assert (await c.post(URL, json=body())).json()["code"] == "LORA_LOCAL_ONLY"
    app.dependency_overrides[api.get_client_host] = lambda: "127.0.0.1"
    async with client(host="203.0.113.9", app=app) as c:
        assert (await c.post(URL, json=body())).status_code == 200


@pytest.mark.parametrize("bad", ["model", "User", "", None, 1, True, ["user"], " user"])
async def test_confirmer_must_be_exactly_user(path, bad):
    r = await post(body(confirmer=bad))
    assert r.status_code == 400 and r.json()["code"] == "LORA_INVALID_FLAG"
    assert not path.exists()


async def test_missing_confirmer_is_refused(path):
    r = await post(body(confirmer=...))
    assert r.status_code in (400, 422) and r.json()["code"] in ("LORA_INVALID_FLAG", "LORA_FIELD_INVALID")
    assert not path.exists()


@pytest.mark.parametrize("rating", ["whatever", "", None, "NSFW", 3, "restricted"])
async def test_content_rating_outside_the_enumeration_is_refused(path, rating):
    r = await post(body(content_rating=rating))
    assert r.status_code == 422 and r.json()["code"] == "LORA_RATING_INVALID"
    assert not path.exists()


async def test_writer_error_codes_map_one_to_one(path):
    r = await post(body(sha256="ab" * 32))
    assert r.status_code == 422 and r.json()["code"] == "LORA_SHA_MISMATCH"
    r = await post(body(lora_id="nope"))
    assert r.status_code == 404 and r.json()["code"] == "LORA_NOT_REGISTERED"
    r = await post(body(rating_decision_id=""))
    assert r.status_code == 422 and r.json()["code"] == "LORA_FIELD_INVALID"
    assert (await post(body())).status_code == 200
    r = await post(body(rating_decision_id="again"))
    assert r.status_code == 409 and r.json()["code"] == "LORA_DUPLICATE_ID"
    assert len(lines(path)) == 1


async def test_env_unset_is_refused_with_503(tmp_path, monkeypatch):
    monkeypatch.delenv(ENV, raising=False)
    monkeypatch.chdir(tmp_path)
    r = await post(body())
    assert r.status_code == 503 and r.json()["code"] == "LORA_DECISIONS_PATH_UNSET"
    assert list(tmp_path.iterdir()) == []


async def test_write_failure_is_reported_not_swallowed(tmp_path, monkeypatch):
    monkeypatch.setenv(ENV, str(tmp_path))                      # a directory
    r = await post(body())
    assert r.status_code == 500 and r.json()["code"] == "LORA_DECISIONS_WRITE_FAILED"


async def test_error_messages_are_generic_and_leak_no_paths(tmp_path, monkeypatch):
    monkeypatch.setenv(ENV, str(tmp_path))
    r = await post(body())
    assert str(tmp_path) not in r.text and "Traceback" not in r.text


@pytest.mark.parametrize("content", [b"", b"not json", b"[1,2]", b"null", b'"x"', b"5"])
async def test_non_object_or_invalid_json_is_field_invalid(path, content):
    r = await post(None, content=content)
    assert r.status_code == 422 and r.json()["code"] == "LORA_FIELD_INVALID"
    assert not path.exists()


@pytest.mark.parametrize("missing", ["id", "sha256", "content_rating", "rating_source", "rating_decision_id"])
async def test_each_required_field_is_required(path, missing):
    r = await post(body(**{missing: ...}))
    assert r.status_code == 422 and r.json()["code"] == "LORA_FIELD_INVALID"
    assert not path.exists()


@pytest.mark.parametrize("extra", ["decided_at", "who", "rating_source2", "__proto__"])
async def test_unknown_fields_are_refused_so_the_client_cannot_set_the_timestamp(path, extra):
    r = await post(body(**{extra: "2000-01-01T00:00:00Z"}))
    assert r.status_code == 422 and r.json()["code"] == "LORA_FIELD_INVALID"
    assert not path.exists()


async def test_local_check_runs_before_body_parsing(path):
    r = await post(None, host="8.8.8.8", content=b"not json")
    assert r.status_code == 403 and r.json()["code"] == "LORA_LOCAL_ONLY"


def test_the_router_is_mounted_in_main_under_api():
    # The real app's middleware needs a database, and route-table shapes differ across FastAPI versions,
    # so guard the wiring at source level: main.py must import and include this router with the /api prefix.
    from pathlib import Path
    text = (Path(__file__).resolve().parents[1] / "app" / "main.py").read_text(encoding="utf-8")
    assert "from app.api import lora_rating_decisions as _lora_rating_decisions" in text
    assert 'app.include_router(_lora_rating_decisions.router, prefix="/api")' in text
    assert api.router.prefix == "/lora" and any(r.path == "/lora/rating-decisions" for r in api.router.routes)


# ---------------------------------------------------------------- P3-2-A review P3: decided_at must be a full match
@pytest.mark.parametrize("bad", ["2026-12-28T05:00:00Z\n", "2026-12-28T05:00:00X", "2026-12-28T05:00:00Zz", "2026-12-28T05:00:00Z ",
                                 " 2026-12-28T05:00:00Z", "2026-12-28T05:00:00Z\r\n", "2026-12-28T05:00:00.Z", "2026-12-28T05:00:00.1234567Z",
                                 # fractional forms: strptime alone would NOT catch trailing junk here, only an anchored full match does
                                 "2026-12-28T05:00:00.123Z\n", "2026-12-28T05:00:00.123Zx", "2026-12-28T05:00:00.5Z\r"])
def test_decided_at_requires_a_full_match(tmp_path, monkeypatch, bad):
    monkeypatch.setenv(ENV, str(tmp_path / "d.jsonl"))
    with pytest.raises(w.RatingDecisionError) as e:
        w.record_rating_decision(lora_id=SWAP_ID, sha256=_sha(SWAP_ID), content_rating="nsfw",
                                 rating_decision_id="d", decided_at=bad)
    assert e.value.code == "LORA_FIELD_INVALID"
    assert not (tmp_path / "d.jsonl").exists()


def test_decided_at_valid_forms_still_pass(tmp_path, monkeypatch):
    monkeypatch.setenv(ENV, str(tmp_path / "d.jsonl"))
    for ok, lid in (("2026-12-28T05:00:00Z", SWAP_ID), ("2026-12-28T05:00:00.123456Z", COMBAT_ID)):
        out = w.record_rating_decision(lora_id=lid, sha256=_sha(lid), content_rating="nsfw", rating_decision_id="d", decided_at=ok)
        assert out["decided_at"] == ok
