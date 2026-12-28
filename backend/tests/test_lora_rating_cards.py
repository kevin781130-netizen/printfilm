"""H3 S2 P3-2-C: confirmation-card flow (open -> tick every item + explicit rating -> confirm | cancel) in front of the writer."""
from __future__ import annotations

import json

import httpx
import pytest
from fastapi import FastAPI

from app.api import lora_rating_decisions as api
from app.printfilm_studio import h3_model_inventory as inv
from app.services import h3_rating_cards as cards
from app.services.comfyui import dispatch
from app.services.comfyui.dispatch import h3_lora_gate

ENV = "FILMPRINT_H3_RATING_DECISIONS"
SWAP, SWAP_ID = "h3_character_swap_v1.5.safetensors", "h3s1-008"
COMBAT, COMBAT_ID = "H3_Combat_V2.safetensors", "h3s1-058"
PDMD_ID = "h3s1-009"                                   # unrestricted
OPEN, JSON_HDR = "/api/lora/rating-cards", {"content-type": "application/json"}


def _sha(lora_id):
    return next((e["sha256"] for e in inv.load_h3_inventory()["entries"] if e["id"] == lora_id), "0" * 64)


@pytest.fixture(autouse=True)
def _fresh_store():
    cards.reset_for_tests()
    yield
    cards.reset_for_tests()


@pytest.fixture
def path(tmp_path, monkeypatch):
    p = tmp_path / "decisions.jsonl"
    monkeypatch.setenv(ENV, str(p))
    return p


def lines(p):
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


def items(*ids, rating="nsfw", checked=True):
    return [{"id": i, "checked": checked, "content_rating": rating} for i in ids]


def code(fn):
    with pytest.raises(cards.CardError) as e:
        fn()
    return e.value.code


# ------------------------------------------------------------------ service layer
def test_open_shows_id_name_sha_and_the_rating_choices_for_each_restricted_lora():
    card = cards.open_card([SWAP_ID, COMBAT_ID])
    assert card["state"] == "pending" and len(card["card_id"]) == 32
    assert [i["id"] for i in card["items"]] == [SWAP_ID, COMBAT_ID]
    first = card["items"][0]
    assert first["name"] == SWAP and first["sha256"] == _sha(SWAP_ID) and first["rating_choices"] == ["general", "nsfw", "sensitive"]


@pytest.mark.parametrize("ids", [[], None, "h3s1-008", [SWAP_ID, SWAP_ID], [PDMD_ID], ["nope"], [5], [SWAP_ID] * 40, {"h3s1-008"}])
def test_open_refuses_empty_duplicate_unrestricted_or_unknown_ids(ids):
    assert code(lambda: cards.open_card(ids)) in {"LORA_FIELD_INVALID", "LORA_NOT_REGISTERED"}


def test_confirm_writes_exactly_one_audited_line_per_item_and_returns_the_gate_inputs(path):
    card = cards.open_card([SWAP_ID])
    out = cards.confirm_card(card["card_id"], items(SWAP_ID, rating="sensitive"))
    assert out["state"] == "confirmed" and out["allow_restricted"] is True and out["restricted_ack_ids"] == [SWAP_ID]
    [row] = lines(path)
    assert set(row) == {"id", "sha256", "content_rating", "decided_at", "confirmer", "rating_source", "rating_decision_id"}
    assert row["id"] == SWAP_ID and row["sha256"] == _sha(SWAP_ID) and row["content_rating"] == "sensitive"
    assert row["confirmer"] == "user" and row["rating_source"] == "operator_review"
    assert row["decided_at"].endswith("Z") and row["rating_decision_id"] == f"card-{card['card_id']}:{SWAP_ID}"
    assert out["recorded"][0]["rating_decision_id"] == row["rating_decision_id"]


def test_confirm_output_authorises_the_dispatch_gate(path, monkeypatch):
    by_id = {e["id"]: e["sha256"] for e in inv.load_h3_inventory()["entries"]}
    monkeypatch.setattr(dispatch, "resolve_loaded_lora_sha256", lambda ids: {i: by_id.get(i) for i in ids})
    assert h3_lora_gate([SWAP, COMBAT], allow_restricted=True, restricted_ack_ids=[SWAP_ID, COMBAT_ID]).startswith("LORA_ACK_MISSING")
    card = cards.open_card([SWAP_ID, COMBAT_ID])
    out = cards.confirm_card(card["card_id"], items(SWAP_ID, COMBAT_ID))
    assert h3_lora_gate([SWAP, COMBAT], allow_restricted=out["allow_restricted"], restricted_ack_ids=out["restricted_ack_ids"]) is None
    assert len(lines(path)) == 2


def test_cancel_writes_nothing_and_closes_the_card(path):
    card = cards.open_card([SWAP_ID])
    assert cards.cancel_card(card["card_id"])["state"] == "cancelled"
    assert not path.exists()
    assert code(lambda: cards.confirm_card(card["card_id"], items(SWAP_ID))) == "LORA_CARD_CLOSED"
    assert not path.exists()


def test_a_confirmed_card_is_single_use(path):
    card = cards.open_card([SWAP_ID])
    cards.confirm_card(card["card_id"], items(SWAP_ID))
    assert code(lambda: cards.confirm_card(card["card_id"], items(SWAP_ID))) == "LORA_CARD_CLOSED"
    assert code(lambda: cards.cancel_card(card["card_id"])) == "LORA_CARD_CLOSED"
    assert len(lines(path)) == 1


@pytest.mark.parametrize("bad_items", [
    [],                                                        # nothing ticked
    items(SWAP_ID, checked=False),                             # unticked
    [{"id": SWAP_ID, "checked": "true", "content_rating": "nsfw"}],
    [{"id": SWAP_ID, "checked": 1, "content_rating": "nsfw"}],
    [{"id": SWAP_ID, "checked": None, "content_rating": "nsfw"}],
    [{"id": SWAP_ID, "content_rating": "nsfw"}],               # no checked field
    [{"id": SWAP_ID, "checked": True}],                        # no explicit rating
    items(SWAP_ID, rating="whatever"), items(SWAP_ID, rating=""), items(SWAP_ID, rating=None), items(SWAP_ID, rating="NSFW"),
    items(SWAP_ID, COMBAT_ID),                                 # an id that is not on the card
    items(SWAP_ID, SWAP_ID),                                   # duplicate
    "x", None, [None], [["a"]], {"id": SWAP_ID},
    [{"id": SWAP_ID, "checked": True, "content_rating": "nsfw", "extra": 1}],
])
def test_unticked_or_incomplete_confirmation_is_refused_and_writes_nothing(path, bad_items):
    card = cards.open_card([SWAP_ID])
    assert code(lambda: cards.confirm_card(card["card_id"], bad_items)) == "LORA_ACK_MISSING"
    assert not path.exists()
    # the card stays open so the user can fix the form
    assert cards.confirm_card(card["card_id"], items(SWAP_ID))["state"] == "confirmed"


def test_every_item_on_the_card_must_be_ticked(path):
    card = cards.open_card([SWAP_ID, COMBAT_ID])
    assert code(lambda: cards.confirm_card(card["card_id"], items(SWAP_ID))) == "LORA_ACK_MISSING"
    mixed = items(SWAP_ID) + items(COMBAT_ID, checked=False)
    assert code(lambda: cards.confirm_card(card["card_id"], mixed)) == "LORA_ACK_MISSING"
    assert not path.exists()


@pytest.mark.parametrize("value", [None, "", "   "])
def test_env_unset_confirmation_fails_closed_and_writes_no_default_file(tmp_path, monkeypatch, value):
    monkeypatch.chdir(tmp_path)
    if value is None:
        monkeypatch.delenv(ENV, raising=False)
    else:
        monkeypatch.setenv(ENV, value)
    card = cards.open_card([SWAP_ID])
    assert code(lambda: cards.confirm_card(card["card_id"], items(SWAP_ID))) == "LORA_DECISIONS_PATH_UNSET"
    assert list(tmp_path.iterdir()) == []


def test_existing_decision_blocks_the_whole_confirmation_before_any_line_is_written(path):
    first = cards.open_card([SWAP_ID])
    cards.confirm_card(first["card_id"], items(SWAP_ID, rating="general"))
    before = path.read_bytes()
    second = cards.open_card([COMBAT_ID, SWAP_ID])
    assert code(lambda: cards.confirm_card(second["card_id"], items(COMBAT_ID, SWAP_ID))) == "LORA_DUPLICATE_ID"
    assert path.read_bytes() == before                           # COMBAT was not half-written


def test_unknown_malformed_or_expired_cards_are_refused(path, monkeypatch):
    for bad in ("0" * 32, "nope", "", None, 5, "../x"):
        assert code(lambda: cards.confirm_card(bad, items(SWAP_ID))) == "LORA_CARD_NOT_FOUND"
        assert code(lambda: cards.cancel_card(bad)) == "LORA_CARD_NOT_FOUND"
    card = cards.open_card([SWAP_ID])
    monkeypatch.setattr(cards, "CARD_TTL_SECONDS", -1)
    assert code(lambda: cards.confirm_card(card["card_id"], items(SWAP_ID))) == "LORA_CARD_CLOSED"
    assert not path.exists()


def test_the_card_store_is_bounded():
    for _ in range(cards.MAX_OPEN_CARDS):
        cards.open_card([SWAP_ID])
    assert code(lambda: cards.open_card([SWAP_ID])) == "LORA_TOO_MANY_CARDS"


# ------------------------------------------------------------------ HTTP layer (same guards as the form)
def make_app():
    app = FastAPI()
    app.include_router(api.router, prefix="/api")
    return app


def client(host="127.0.0.1"):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=make_app(), client=(host, 5000)), base_url="http://127.0.0.1:8000")


async def open_http(ids):
    async with client() as c:
        return await c.post(OPEN, json={"ids": ids})


async def test_http_open_confirm_cancel_roundtrip(path):
    r = await open_http([SWAP_ID])
    assert r.status_code == 200 and r.json()["state"] == "pending"
    cid = r.json()["card_id"]
    async with client() as c:
        r = await c.post(f"{OPEN}/{cid}/confirm", json={"items": items(SWAP_ID, rating="nsfw")})
    assert r.status_code == 200 and r.json()["restricted_ack_ids"] == [SWAP_ID] and r.json()["allow_restricted"] is True
    assert len(lines(path)) == 1
    r2 = await open_http([COMBAT_ID])
    cid2 = r2.json()["card_id"]
    async with client() as c:
        r = await c.post(f"{OPEN}/{cid2}/cancel", json={})
    assert r.status_code == 200 and r.json()["state"] == "cancelled"
    assert len(lines(path)) == 1


async def test_http_unticked_confirm_is_422_and_cancelled_card_is_409(path):
    cid = (await open_http([SWAP_ID])).json()["card_id"]
    async with client() as c:
        r = await c.post(f"{OPEN}/{cid}/confirm", json={"items": items(SWAP_ID, checked=False)})
        assert r.status_code == 422 and r.json()["code"] == "LORA_ACK_MISSING"
        await c.post(f"{OPEN}/{cid}/cancel", json={})
        r = await c.post(f"{OPEN}/{cid}/confirm", json={"items": items(SWAP_ID)})
        assert r.status_code == 409 and r.json()["code"] == "LORA_CARD_CLOSED"
    assert not path.exists()


async def test_http_env_unset_is_503_and_unknown_card_404(tmp_path, monkeypatch):
    monkeypatch.delenv(ENV, raising=False)
    monkeypatch.chdir(tmp_path)
    cid = (await open_http([SWAP_ID])).json()["card_id"]
    async with client() as c:
        r = await c.post(f"{OPEN}/{cid}/confirm", json={"items": items(SWAP_ID)})
        assert r.status_code == 503 and r.json()["code"] == "LORA_DECISIONS_PATH_UNSET"
        r = await c.post(f"{OPEN}/{'0' * 32}/confirm", json={"items": items(SWAP_ID)})
        assert r.status_code == 404 and r.json()["code"] == "LORA_CARD_NOT_FOUND"
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("suffix,payload", [("", {"ids": [SWAP_ID]}), ("/{cid}/confirm", {"items": []}), ("/{cid}/cancel", {})])
async def test_p2_browser_guards_apply_to_every_card_endpoint(path, suffix, payload):
    cid = cards.open_card([SWAP_ID])["card_id"]
    url = OPEN + suffix.format(cid=cid)
    async with client("8.8.8.8") as c:
        assert (await c.post(url, json=payload)).json()["code"] == "LORA_LOCAL_ONLY"
    async with client() as c:
        for hdrs in ({"origin": "https://evil.example"}, {"host": "attacker.example"}, {"sec-fetch-site": "cross-site"}, {"x-forwarded-for": "1.2.3.4"}):
            r = await c.post(url, content=json.dumps(payload), headers={**JSON_HDR, **hdrs})
            assert r.status_code == 403 and r.json()["code"] == "LORA_LOCAL_ONLY", hdrs
        r = await c.post(url, content=json.dumps(payload), headers={"content-type": "text/plain"})
        assert r.status_code == 415 and r.json()["code"] == "LORA_CONTENT_TYPE_INVALID"
    assert not path.exists()
    assert cards.cancel_card(cid)["state"] == "cancelled"        # nothing above touched the card


async def test_http_open_validation_and_body_shape(path):
    for body in ({"ids": []}, {"ids": [PDMD_ID]}, {"ids": [SWAP_ID], "x": 1}, {}, [], {"ids": "h3s1-008"}):
        async with client() as c:
            r = await c.post(OPEN, json=body)
        assert r.status_code in (404, 422) and "code" in r.json(), body
    async with client() as c:
        r = await c.post(OPEN, content=b"not json", headers=JSON_HDR)
    assert r.status_code == 422 and r.json()["code"] == "LORA_FIELD_INVALID"


def test_the_existing_single_record_endpoint_is_still_there():
    assert any(r.path == "/lora/rating-decisions" for r in api.router.routes)


def test_frontend_client_urls_match_the_backend_routes_and_stay_out_of_feature_dirs():
    import re
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    src = (root / "frontend/src/api/loraRatingCards.ts").read_bytes().decode("utf-8")
    assert b"\r" not in src.encode()
    base = re.search(r"const BASE = '([^']+)'", src).group(1)
    assert base == OPEN
    assert "/confirm`" in src and "/cancel`" in src
    paths = {r.path for r in api.router.routes}
    assert {"/lora/rating-cards", "/lora/rating-cards/{card_id}/confirm", "/lora/rating-cards/{card_id}/cancel"} <= paths
    assert not list((root / "frontend/src/features").rglob("loraRatingCards*"))


async def test_rating_target_uses_inventory_and_existing_policy():
    async with client() as c:
        r = await c.post("/api/lora/rating-target", json={"filename": SWAP})
        assert r.status_code == 200
        assert r.json() == {"id": SWAP_ID, "restricted": True}
        row = next(e for e in inv.load_h3_inventory()["entries"] if e["id"] == PDMD_ID)
        r = await c.post("/api/lora/rating-target", json={"filename": row["name"]})
        assert r.status_code == 200
        assert r.json() == {"id": PDMD_ID, "restricted": False}


@pytest.mark.parametrize(("scenario", "status", "code"), [
    ("missing", 404, "LORA_NOT_REGISTERED"),
    ("duplicate", 409, "LORA_AMBIGUOUS"),
    ("missing-sha", 422, "LORA_SHA_UNKNOWN"),
])
async def test_rating_target_fails_closed(monkeypatch, scenario, status, code):
    row = {"id": SWAP_ID, "kind": "loras", "rel_path": f"ComfyUI/models/loras/{SWAP}"}
    rows = [] if scenario == "missing" else [row]
    if scenario == "duplicate":
        rows.append({**row, "id": COMBAT_ID})
    monkeypatch.setattr(inv, "load_h3_inventory", lambda: {"entries": rows})
    async with client() as c:
        r = await c.post("/api/lora/rating-target", json={"filename": SWAP})
    assert r.status_code == status
    assert r.json()["code"] == code
    assert "id" not in r.json() and "restricted" not in r.json()
