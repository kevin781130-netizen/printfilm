"""H3 S2 P3-2: operator authorisation for restricted H3 LoRAs (allow_restricted + restricted_ack_ids + decisions file)."""
from __future__ import annotations

import json

import pytest

from app.printfilm_studio import h3_model_inventory as inv
from app.services.comfyui import dispatch
from app.services.comfyui.dispatch import h3_lora_gate, lora_dispatch_blocker

SWAP, SWAP_ID = "h3_character_swap_v1.5.safetensors", "h3s1-008"      # restricted
COMBAT, COMBAT_ID = "H3_Combat_V2.safetensors", "h3s1-058"            # restricted
PDMD, PDMD_ID = "minimax_h3_pdmd_2nfe_comfyui.safetensors", "h3s1-009"  # unrestricted
ENV = "FILMPRINT_H3_RATING_DECISIONS"


def _sha(lora_id):
    return next(e["sha256"] for e in inv.load_h3_inventory()["entries"] if e["id"] == lora_id)


def _rec(lora_id, **over):
    r = {"id": lora_id, "sha256": _sha(lora_id), "content_rating": "nsfw", "decided_at": "2026-12-28T05:00:00+08:00",
         "confirmer": "user"}
    r.update(over)
    return r


@pytest.fixture(autouse=True)
def _files_match_inventory(monkeypatch):
    by_id = {e["id"]: e["sha256"] for e in inv.load_h3_inventory()["entries"]}
    monkeypatch.setattr(dispatch, "resolve_loaded_lora_sha256", lambda ids: {i: by_id.get(i) for i in ids})


@pytest.fixture
def decisions(tmp_path, monkeypatch):
    path = tmp_path / "h3_lora_rating_decisions.jsonl"
    monkeypatch.setenv(ENV, str(path))

    def write(*records, raw=None):
        path.write_text(raw if raw is not None else "".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
        return path
    write.path = path
    return write


def gate(names, **kw):
    return h3_lora_gate(names, **kw)


def test_restricted_with_flag_but_without_ack_or_decisions_is_ack_missing(decisions):
    assert not decisions.path.exists()
    assert gate([SWAP], allow_restricted=True).startswith("LORA_ACK_MISSING")
    assert gate([SWAP], allow_restricted=True, restricted_ack_ids=[SWAP_ID]).startswith("LORA_ACK_MISSING")


def test_ack_and_matching_decision_record_authorise(decisions):
    decisions(_rec(SWAP_ID))
    assert gate([SWAP], allow_restricted=True, restricted_ack_ids=[SWAP_ID]) is None


def test_ack_alone_without_decision_record_is_refused(decisions):
    decisions(_rec(COMBAT_ID))                     # a record for a different LoRA only
    assert gate([SWAP], allow_restricted=True, restricted_ack_ids=[SWAP_ID]).startswith("LORA_ACK_MISSING")


def test_decision_record_alone_without_ack_is_refused(decisions):
    decisions(_rec(SWAP_ID))
    for ack in (None, [], [COMBAT_ID]):
        assert gate([SWAP], allow_restricted=True, restricted_ack_ids=ack).startswith("LORA_ACK_MISSING"), ack


@pytest.mark.parametrize("ack", ["h3s1-008", ("h3s1-008",), {"h3s1-008"}, [1], [None], [["h3s1-008"]], {"h3s1-008": 1}, 5, True, [SWAP_ID, 3]])
def test_ack_must_be_a_list_of_strings(decisions, ack):
    decisions(_rec(SWAP_ID))
    assert gate([SWAP], allow_restricted=True, restricted_ack_ids=ack).startswith("LORA_ACK_MISSING")


@pytest.mark.parametrize("bad", [
    {"sha256": "ab" * 32}, {"confirmer": "model"}, {"confirmer": "User"}, {"confirmer": None}, {"content_rating": ""},
    {"content_rating": 3}, {"decided_at": ""}, {"decided_at": None}, {"id": COMBAT_ID},
])
def test_invalid_decision_records_do_not_authorise(decisions, bad):
    decisions(_rec(SWAP_ID, **bad))
    assert gate([SWAP], allow_restricted=True, restricted_ack_ids=[SWAP_ID]).startswith("LORA_ACK_MISSING")


def test_missing_key_in_decision_record_does_not_authorise(decisions):
    for key in ("sha256", "content_rating", "decided_at", "confirmer", "id"):
        r = _rec(SWAP_ID)
        del r[key]
        decisions(r)
        assert gate([SWAP], allow_restricted=True, restricted_ack_ids=[SWAP_ID]).startswith("LORA_ACK_MISSING"), key


def test_garbage_lines_are_ignored_but_never_authorise(decisions):
    decisions(raw="not json\n[1,2]\n\n" + json.dumps(_rec(SWAP_ID)) + "\n{broken")
    assert gate([SWAP], allow_restricted=True, restricted_ack_ids=[SWAP_ID]) is None
    decisions(raw="not json\n[1,2]\n{broken")
    assert gate([SWAP], allow_restricted=True, restricted_ack_ids=[SWAP_ID]).startswith("LORA_ACK_MISSING")


def test_unreadable_decision_path_fails_closed(decisions, tmp_path, monkeypatch):
    monkeypatch.setenv(ENV, str(tmp_path))          # a directory
    assert gate([SWAP], allow_restricted=True, restricted_ack_ids=[SWAP_ID]).startswith("LORA_ACK_MISSING")
    monkeypatch.setenv(ENV, "")
    assert gate([SWAP], allow_restricted=True, restricted_ack_ids=[SWAP_ID]) is not None


def test_whole_batch_needs_every_restricted_id_acknowledged(decisions):
    decisions(_rec(SWAP_ID), _rec(COMBAT_ID))
    assert gate([SWAP, COMBAT], allow_restricted=True, restricted_ack_ids=[SWAP_ID, COMBAT_ID]) is None
    assert gate([SWAP, COMBAT], allow_restricted=True, restricted_ack_ids=[SWAP_ID]).startswith("LORA_ACK_MISSING")
    decisions(_rec(SWAP_ID))
    assert gate([SWAP, COMBAT], allow_restricted=True, restricted_ack_ids=[SWAP_ID, COMBAT_ID]).startswith("LORA_ACK_MISSING")


def test_extra_acknowledged_ids_are_harmless(decisions):
    decisions(_rec(SWAP_ID))
    assert gate([SWAP], allow_restricted=True, restricted_ack_ids=[SWAP_ID, "whatever"]) is None


def test_unrestricted_lora_never_needs_ack(decisions):
    assert gate([PDMD]) is None
    assert gate([PDMD], allow_restricted=True) is None
    assert gate([PDMD], restricted_ack_ids="junk") is None


def test_allow_restricted_stays_strictly_a_bool_and_false_still_refuses(decisions):
    decisions(_rec(SWAP_ID))
    assert gate([SWAP], restricted_ack_ids=[SWAP_ID]).startswith("LORA_RESTRICTED")
    assert gate([SWAP], allow_restricted=False, restricted_ack_ids=[SWAP_ID]).startswith("LORA_RESTRICTED")
    for flag in (1, 0, "true", "", None, [True], 1.0):
        assert gate([SWAP], allow_restricted=flag, restricted_ack_ids=[SWAP_ID]).startswith("LORA_INVALID_FLAG"), flag


def test_sha_binding_is_not_relaxed_by_a_valid_ack(decisions, monkeypatch):
    decisions(_rec(SWAP_ID))
    monkeypatch.setattr(dispatch, "resolve_loaded_lora_sha256", lambda ids: {i: "ab" * 32 for i in ids})
    assert gate([SWAP], allow_restricted=True, restricted_ack_ids=[SWAP_ID]).startswith("LORA_SHA_MISMATCH")
    monkeypatch.setattr(dispatch, "resolve_loaded_lora_sha256", lambda ids: {i: None for i in ids})
    assert gate([SWAP], allow_restricted=True, restricted_ack_ids=[SWAP_ID]).startswith("LORA_SHA_UNKNOWN")


class _Route:
    protocol, upstream_model = "comfyui", "minimax-h3-image"


def test_entry_point_lora_dispatch_blocker_forwards_the_ack(decisions):
    decisions(_rec(SWAP_ID))
    sel = [{"lora": SWAP}]
    kw = dict(route=_Route(), allow_restricted=True)
    assert lora_dispatch_blocker("image", "x", sel, **kw).startswith("LORA_ACK_MISSING")
    assert lora_dispatch_blocker("image", "x", sel, restricted_ack_ids=[SWAP_ID], **kw) is None


def test_env_name_constant_is_stable():
    assert dispatch.RATING_DECISIONS_ENV == ENV
    assert not hasattr(dispatch, "DEFAULT_RATING_DECISIONS_PATH")      # P3 fix: no hard-coded default location



def test_generation_entry_forwards_operator_authorisation_fields(monkeypatch):
    from app.services import studio_generation

    seen = {}

    def fake(kind, model_id, selections, **kw):
        seen.update(kw)
        return "STOP: captured"

    monkeypatch.setattr(dispatch, "lora_dispatch_blocker", fake)
    with pytest.raises(ValueError, match="STOP"):
        studio_generation.validate_generation(
            "t2i", "p", {"lora_selections": [{"lora": SWAP}], "allow_restricted": True, "restricted_ack_ids": [SWAP_ID]}, 0)
    assert seen["allow_restricted"] is True and seen["restricted_ack_ids"] == [SWAP_ID]
    seen.clear()
    with pytest.raises(ValueError, match="STOP"):
        studio_generation.validate_generation("t2i", "p", {"lora_selections": [{"lora": SWAP}]}, 0)
    assert seen["allow_restricted"] is False and seen["restricted_ack_ids"] is None


# ---------------------------------------------------------------- P3 fix: content_rating enumeration
@pytest.mark.parametrize("rating", ["general", "sensitive", "nsfw"])
def test_every_allowed_content_rating_authorises(decisions, rating):
    decisions(_rec(SWAP_ID, content_rating=rating))
    assert gate([SWAP], allow_restricted=True, restricted_ack_ids=[SWAP_ID]) is None


@pytest.mark.parametrize("rating", ["whatever", "", " ", "  \t", None, 0, True, [], {}, "NSFW", "General", "Sensitive", " nsfw", "nsfw ",
                                    "nsfw\n", "restricted", "adult", "nsfw,general"])
def test_content_rating_outside_the_enumeration_is_refused(decisions, rating):
    decisions(_rec(SWAP_ID, content_rating=rating))
    assert gate([SWAP], allow_restricted=True, restricted_ack_ids=[SWAP_ID]).startswith("LORA_ACK_MISSING")


def test_a_later_valid_record_still_wins_over_an_earlier_invalid_rating(decisions):
    decisions(_rec(SWAP_ID, content_rating="whatever"), _rec(SWAP_ID, content_rating="nsfw"))
    assert gate([SWAP], allow_restricted=True, restricted_ack_ids=[SWAP_ID]) is None


def test_an_invalid_rating_record_after_a_valid_one_does_not_revoke_nor_replace_it(decisions):
    decisions(_rec(SWAP_ID, content_rating="nsfw"), _rec(SWAP_ID, content_rating="whatever", sha256="ab" * 32))
    assert gate([SWAP], allow_restricted=True, restricted_ack_ids=[SWAP_ID]) is None


# ---------------------------------------------------------------- P3 fix: no default decision-file location
def test_unset_env_reads_no_file_even_if_the_old_default_or_cwd_file_exists(tmp_path, monkeypatch):
    monkeypatch.delenv(ENV, raising=False)
    monkeypatch.chdir(tmp_path)
    for name in ("h3_lora_rating_decisions.jsonl", "decisions.jsonl"):
        (tmp_path / name).write_text(json.dumps(_rec(SWAP_ID)) + "\n", encoding="utf-8")
    opened = []
    real_read_text = dispatch.Path.read_text

    def spy(self, *a, **k):
        opened.append(str(self))
        return real_read_text(self, *a, **k)

    monkeypatch.setattr(dispatch.Path, "read_text", spy)
    assert gate([SWAP], allow_restricted=True, restricted_ack_ids=[SWAP_ID]).startswith("LORA_ACK_MISSING")
    assert [p for p in opened if p.endswith(".jsonl")] == []      # the inventory json may be read; no decisions file


@pytest.mark.parametrize("value", ["", "   "])
def test_blank_env_is_treated_as_unset(tmp_path, monkeypatch, value):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "h3_lora_rating_decisions.jsonl").write_text(json.dumps(_rec(SWAP_ID)) + "\n", encoding="utf-8")
    monkeypatch.setenv(ENV, value)
    assert gate([SWAP], allow_restricted=True, restricted_ack_ids=[SWAP_ID]).startswith("LORA_ACK_MISSING")


def test_env_specified_file_is_the_only_source(decisions, tmp_path, monkeypatch):
    decisions(_rec(SWAP_ID))
    assert gate([SWAP], allow_restricted=True, restricted_ack_ids=[SWAP_ID]) is None
    monkeypatch.delenv(ENV)
    assert gate([SWAP], allow_restricted=True, restricted_ack_ids=[SWAP_ID]).startswith("LORA_ACK_MISSING")
