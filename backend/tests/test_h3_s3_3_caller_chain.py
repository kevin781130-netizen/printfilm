"""H3 S3-3: the caller chain (form fields -> studio_generation -> dispatch gate) types allow_restricted strictly; dispatch.py is untouched."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from app.printfilm_studio import h3_model_inventory as inv
from app.services import h3_rating_cards as cards
from app.services import studio_generation
from app.services.comfyui import dispatch
from app.services.h3_lora_grant import parse_lora_grant

ENV = "FILMPRINT_H3_RATING_DECISIONS"
SWAP, SWAP_ID = "h3_character_swap_v1.5.safetensors", "h3s1-008"
PDMD = "minimax_h3_pdmd_2nfe_comfyui.safetensors"          # h3s1-009, unrestricted
INVALID = "LORA_ALLOW_RESTRICTED_INVALID"


class _Route:
    protocol, upstream_model = "comfyui", "minimax-h3-image"


@pytest.fixture(autouse=True)
def _chain(tmp_path, monkeypatch):
    cards.reset_for_tests()
    monkeypatch.setenv(ENV, str(tmp_path / "decisions.jsonl"))
    by_id = {e["id"]: e["sha256"] for e in inv.load_h3_inventory()["entries"]}
    monkeypatch.setattr(dispatch, "resolve_loaded_lora_sha256", lambda ids: {i: by_id.get(i) for i in ids})
    real = dispatch.lora_dispatch_blocker
    monkeypatch.setattr(dispatch, "lora_dispatch_blocker", lambda kind, model_id, sel, **kw: real(kind, model_id, sel, route=_Route(), **kw))
    yield
    cards.reset_for_tests()


def _confirm():
    card = cards.open_card([SWAP_ID])
    return cards.confirm_card(card["card_id"], [{"id": SWAP_ID, "checked": True, "content_rating": "general"}])


def _validate(params, lora=SWAP):
    return studio_generation.validate_generation("t2i", "p", {"lora_selections": [{"lora": lora}], **params}, 0)


# ------------------------------------------------------------------ the type matrix (spec P2-2)
@pytest.mark.parametrize("flag", [1, 0, "true", "false", "True", None, [], {}, 1.0])
def test_non_bool_flag_is_refused_at_the_caller_with_the_spec_code(flag):
    with pytest.raises(ValueError, match=INVALID):
        _validate({"allow_restricted": flag, "restricted_ack_ids": [SWAP_ID]})


@pytest.mark.parametrize("flag", [1, 0, "true", None])
def test_non_bool_flag_is_refused_even_for_an_unrestricted_lora(flag):
    with pytest.raises(ValueError, match=INVALID):
        _validate({"allow_restricted": flag}, lora=PDMD)


def test_false_and_missing_are_legal_types_and_refuse_restricted_lora_by_policy():
    for params in ({"allow_restricted": False}, {}):
        with pytest.raises(ValueError, match="LORA_RESTRICTED"):
            _validate(params)


def test_true_is_a_legal_type_but_still_needs_the_ack_and_the_decision_record():
    with pytest.raises(ValueError, match="LORA_ACK_MISSING"):
        _validate({"allow_restricted": True})
    with pytest.raises(ValueError, match="LORA_ACK_MISSING"):
        _validate({"allow_restricted": True, "restricted_ack_ids": [SWAP_ID]})     # no decision record yet


def test_unrestricted_lora_needs_no_grant_at_all():
    assert isinstance(_validate({}, lora=PDMD), str)
    assert isinstance(_validate({"allow_restricted": False}, lora=PDMD), str)


def test_flag_is_not_inspected_when_no_lora_is_selected():
    assert isinstance(studio_generation.validate_generation("t2i", "p", {"allow_restricted": "junk"}, 0), str)


# ------------------------------------------------------------------ the whole chain, form string to gate
def test_confirmed_card_travels_form_to_generation():
    out = _confirm()
    form = {"allow_restricted": "true", "restricted_ack_ids": json.dumps(out["restricted_ack_ids"])}
    assert isinstance(_validate(parse_lora_grant(**form)), str)


@pytest.mark.parametrize("raw", ["True", "1", "yes", " true", "TRUE", "null"])
def test_form_parser_uses_the_spec_code_for_bad_flag_spellings(raw):
    with pytest.raises(ValueError, match=INVALID):
        parse_lora_grant(raw, "")


def test_cancelled_card_never_authorises():
    card = cards.open_card([SWAP_ID])
    cards.cancel_card(card["card_id"])
    with pytest.raises(ValueError, match="LORA_ACK_MISSING"):
        _validate(parse_lora_grant("true", json.dumps([SWAP_ID])))


def test_grant_for_one_request_does_not_leak_into_the_next():
    out = _confirm()
    assert isinstance(_validate({"allow_restricted": True, "restricted_ack_ids": out["restricted_ack_ids"]}), str)
    with pytest.raises(ValueError, match="LORA_RESTRICTED"):
        _validate({})                                                    # a later request without the grant is still refused


# ------------------------------------------------------------------ scope guards
@pytest.mark.skipif(
    not (Path(__file__).resolve().parents[2] / ".git").exists(),
    reason="dispatch history comparison requires Git metadata",
)
def test_dispatch_py_is_unchanged_from_the_s3_2_base():
    root = Path(__file__).resolve().parents[2]
    out = subprocess.run(["git", "diff", "--quiet", "2bb64d5", "HEAD", "--", "backend/app/services/comfyui/dispatch.py"], cwd=root)
    assert out.returncode == 0


def test_the_caller_checks_the_flag_before_the_dispatch_gate():
    src = Path(studio_generation.__file__).read_text(encoding="utf-8")
    assert src.index("check_allow_restricted(") < src.index("lora_dispatch_blocker(kind")


# ------------------------------------------------------------------ error MESSAGE text (not only the code)
def test_error_messages_are_pinned_not_just_codes():
    from app.services.h3_lora_grant import check_allow_restricted
    with pytest.raises(ValueError) as e1:
        check_allow_restricted(1)
    assert str(e1.value) == "LORA_ALLOW_RESTRICTED_INVALID: allow_restricted must be a bool"
    with pytest.raises(ValueError) as e2:
        parse_lora_grant("maybe", "")
    assert str(e2.value) == "LORA_ALLOW_RESTRICTED_INVALID: allow_restricted must be exactly 'true' or 'false'"
