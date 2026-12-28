"""H3 S2 P3-2-C UI wiring: the confirm result travels as multipart form fields into studio_generation's h3 gate (fail-closed)."""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from app.printfilm_studio import h3_model_inventory as inv
from app.services import h3_rating_cards as cards
from app.services import studio_generation
from app.services.comfyui import dispatch

ENV = "FILMPRINT_H3_RATING_DECISIONS"
SWAP, SWAP_ID = "h3_character_swap_v1.5.safetensors", "h3s1-008"
COMBAT_ID = "h3s1-058"


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    cards.reset_for_tests()
    monkeypatch.setenv(ENV, str(tmp_path / "decisions.jsonl"))
    by_id = {e["id"]: e["sha256"] for e in inv.load_h3_inventory()["entries"]}
    monkeypatch.setattr(dispatch, "resolve_loaded_lora_sha256", lambda ids: {i: by_id.get(i) for i in ids})
    yield
    cards.reset_for_tests()


def _grant():
    from app.services.h3_lora_grant import parse_lora_grant
    return parse_lora_grant


def _form(out):
    """What frontend/src/api/tools.ts appends for a confirm result."""
    return {"allow_restricted": "true" if out["allow_restricted"] is True else "", "restricted_ack_ids": json.dumps(out["restricted_ack_ids"])}


# ------------------------------------------------------------------ parser
def test_absent_fields_add_nothing_so_the_gate_default_refuses():
    assert _grant()("", "") == {}


def test_true_and_false_are_the_only_flag_spellings():
    assert _grant()("true", "") == {"allow_restricted": True}
    assert _grant()("false", "") == {"allow_restricted": False}


@pytest.mark.parametrize("bad", ["True", "TRUE", "1", "yes", "on", " true", "true ", "null", "0"])
def test_any_other_flag_spelling_is_rejected(bad):
    with pytest.raises(ValueError, match="LORA_ALLOW_RESTRICTED_INVALID"):
        _grant()(bad, "")


def test_ack_ids_must_be_a_json_list_of_non_empty_strings():
    assert _grant()("", json.dumps([SWAP_ID])) == {"restricted_ack_ids": [SWAP_ID]}
    for bad in ["not json", "{}", '"h3s1-008"', "[1]", '[""]', "[null]", json.dumps([SWAP_ID] * 33), json.dumps(["x" * 65])]:
        with pytest.raises(ValueError, match="LORA_ACK_MISSING"):
            _grant()("", bad)


# ------------------------------------------------------------------ end to end into studio_generation
class _Route:
    protocol, upstream_model = "comfyui", "minimax-h3-image"


@pytest.fixture(autouse=True)
def _comfyui_route(monkeypatch):
    real = dispatch.lora_dispatch_blocker
    monkeypatch.setattr(dispatch, "lora_dispatch_blocker", lambda kind, model_id, sel, **kw: real(kind, model_id, sel, route=_Route(), **kw))


def _validate(params):
    return studio_generation.validate_generation("t2i", "p", {"lora_selections": [{"lora": SWAP}], **params}, 0)


def test_confirmed_card_authorises_generation_through_the_form_fields():
    card = cards.open_card([SWAP_ID])
    out = cards.confirm_card(card["card_id"], [{"id": SWAP_ID, "checked": True, "content_rating": "nsfw"}])
    form = _form(out)
    result = _validate(_grant()(form["allow_restricted"], form["restricted_ack_ids"]))   # raising ValueError would mean the gate refused
    assert isinstance(result, str) and not result.startswith("LORA_")


def test_without_a_grant_generation_is_refused():
    with pytest.raises(ValueError, match="LORA_RESTRICTED"):
        _validate(_grant()("", ""))


def test_flag_only_or_ack_only_is_refused():
    with pytest.raises(ValueError, match="LORA_ACK_MISSING"):
        _validate(_grant()("true", ""))
    with pytest.raises(ValueError):
        _validate(_grant()("", json.dumps([SWAP_ID])))


def test_cancelled_or_duplicate_cards_leave_the_gate_closed():
    card = cards.open_card([SWAP_ID])
    cards.cancel_card(card["card_id"])
    with pytest.raises(ValueError, match="LORA_ACK_MISSING"):
        _validate(_grant()("true", json.dumps([SWAP_ID])))
    c1 = cards.open_card([SWAP_ID])
    cards.confirm_card(c1["card_id"], [{"id": SWAP_ID, "checked": True, "content_rating": "nsfw"}])
    c2 = cards.open_card([SWAP_ID])
    with pytest.raises(cards.CardError) as e:
        cards.confirm_card(c2["card_id"], [{"id": SWAP_ID, "checked": True, "content_rating": "nsfw"}])
    assert e.value.code == "LORA_DUPLICATE_ID"


def test_ack_for_another_lora_does_not_cover_this_one():
    card = cards.open_card([COMBAT_ID])
    out = cards.confirm_card(card["card_id"], [{"id": COMBAT_ID, "checked": True, "content_rating": "nsfw"}])
    with pytest.raises(ValueError, match="LORA_ACK_MISSING"):
        _validate(_grant()("true", json.dumps(out["restricted_ack_ids"])))


# ------------------------------------------------------------------ route source guard (route tests need Postgres)
TOOLS = Path(__file__).resolve().parents[1] / "app" / "api" / "tools.py"


def test_run_route_declares_the_form_fields_and_applies_the_parser():
    src = TOOLS.read_text(encoding="utf-8")
    assert re.search(r"allow_restricted:\s*str\s*=\s*Form\(", src)
    assert re.search(r"restricted_ack_ids:\s*str\s*=\s*Form\(", src)
    assert "parse_lora_grant(allow_restricted, restricted_ack_ids)" in src
    window = src.split("parse_lora_grant(allow_restricted, restricted_ack_ids)")
    assert "params.update(" in window[0][-40:]
    assert "HTTPException(422" in window[1][:120]
