"""H3 S3-1: every policy entry carries an explicit operator rating; missing/invalid -> LORA_RATING_MISSING (regardless of allow_restricted)."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from app.printfilm_studio import h3_model_inventory as inv
from app.services import h3_lora_adapter as ad

ENV = "FILMPRINT_H3_RATING_DECISIONS"
CLEARED, RESTRICTED = "h3s1-009", "h3s1-063"
# the operator's decisions written by W3471 (D:\AI\tmp\h3_lora_rating_decisions.jsonl)
DECIDED = {"h3s1-008": "general", "h3s1-057": "general", "h3s1-058": "sensitive", "h3s1-059": "sensitive", "h3s1-061": "general",
           "h3s1-062": "general", "h3s1-063": "nsfw", "h3s1-064": "nsfw", "h3s1-065": "nsfw", "h3s1-066": "general", "h3s1-067": "general"}
UNRESTRICTED = {"h3s1-009", "h3s1-060"}


def _by_id():
    return {e["id"]: e for e in inv.load_h3_inventory()["entries"]}


def _policy_for(lora_id):
    return ad.H3_LORA_POLICY[_by_id()[lora_id]["sha256"]]


def _custom(lora_id, **over):
    item = copy.deepcopy(dict(_policy_for(lora_id)))
    for k, v in over.items():
        if v is _DROP:
            item.pop(k, None)
        else:
            item[k] = v
    return {_by_id()[lora_id]["sha256"]: item}


_DROP = object()


def _code(excinfo):
    return excinfo.value.code


# ------------------------------------------------------------------ the shipped table
def test_every_shipped_entry_has_a_valid_rating_triple():
    for sha, item in ad.H3_LORA_POLICY.items():
        assert item["content_rating"] in {"general", "sensitive", "nsfw"}, sha
        assert item["rating_source"] == "operator_review", sha
        assert isinstance(item["rating_decision_id"], str) and item["rating_decision_id"].strip(), sha
        assert item["restricted"] is True or item["content_rating"] == "general", sha


def test_shipped_ratings_equal_the_operator_decisions_and_stay_restricted():
    by_id = _by_id()
    for lora_id, rating in DECIDED.items():
        item = _policy_for(lora_id)
        assert item["content_rating"] == rating and item["restricted"] is True, lora_id
        assert item["rating_decision_id"] == f"card-direct:{lora_id}"
    for lora_id in UNRESTRICTED:
        item = _policy_for(lora_id)
        assert item["content_rating"] == "general" and item["restricted"] is False
    assert len(ad.H3_LORA_POLICY) == len(DECIDED) + len(UNRESTRICTED) == 13 and by_id


def test_resolve_reports_the_rating():
    out = ad.resolve_h3_lora(RESTRICTED, allow_restricted=True)
    assert out["content_rating"] == "nsfw" and out["rating_decision_id"] == f"card-direct:{RESTRICTED}"
    assert ad.resolve_h3_lora(CLEARED)["content_rating"] == "general"


# ------------------------------------------------------------------ LORA_RATING_MISSING is unconditional
@pytest.mark.parametrize("lora_id", [CLEARED, RESTRICTED])
@pytest.mark.parametrize("allow", [True, False])
@pytest.mark.parametrize("over", [
    {"content_rating": _DROP}, {"content_rating": "whatever"}, {"content_rating": ""}, {"content_rating": None}, {"content_rating": "NSFW"},
    {"content_rating": " general"}, {"content_rating": 1}, {"content_rating": ["general"]}, {"content_rating": {"a": 1}},
    {"rating_source": _DROP}, {"rating_source": "model_card"}, {"rating_source": "Operator_Review"}, {"rating_source": None},
    {"rating_decision_id": _DROP}, {"rating_decision_id": ""}, {"rating_decision_id": "   "}, {"rating_decision_id": None}, {"rating_decision_id": 7},
])
def test_missing_or_invalid_rating_fields_are_refused_whatever_allow_restricted_says(lora_id, allow, over):
    # content_rating=None/[] etc. on the unrestricted entry must not be read as "general"
    pol = _custom(lora_id, **over)
    with pytest.raises(ad.LoraAdapterError) as ei:
        ad.resolve_h3_lora(lora_id, policy=pol, allow_restricted=allow)
    assert _code(ei) == "LORA_RATING_MISSING"


def test_a_rating_gap_in_one_entry_does_not_poison_the_others():
    pol = {**{s: dict(v) for s, v in ad.H3_LORA_POLICY.items()}}
    pol[_by_id()[RESTRICTED]["sha256"]] = {**pol[_by_id()[RESTRICTED]["sha256"]], "content_rating": "bogus"}
    assert ad.resolve_h3_lora(CLEARED, policy=pol)["id"] == CLEARED
    with pytest.raises(ad.LoraAdapterError) as ei:
        ad.resolve_h3_lora(RESTRICTED, policy=pol, allow_restricted=True)
    assert _code(ei) == "LORA_RATING_MISSING"


def test_a_batch_with_one_unrated_member_is_refused_whole():
    pol = _custom(RESTRICTED, content_rating=_DROP)
    pol.update(_custom(CLEARED))
    msg = ad.h3_lora_blocker([CLEARED, RESTRICTED], policy=pol, allow_restricted=True)
    assert msg and msg.startswith("LORA_RATING_MISSING")


# ------------------------------------------------------------------ restricted/rating consistency at load time
@pytest.mark.parametrize("rating", ["sensitive", "nsfw"])
def test_unrestricted_with_a_non_general_rating_makes_the_policy_invalid(rating):
    pol = _custom(CLEARED, content_rating=rating)
    with pytest.raises(ad.LoraAdapterError) as ei:
        ad.resolve_h3_lora(CLEARED, policy=pol)
    assert _code(ei) == "LORA_POLICY_INVALID"


def test_the_inconsistency_invalidates_the_whole_table_not_just_the_entry():
    pol = {s: dict(v) for s, v in ad.H3_LORA_POLICY.items()}
    pol[_by_id()[CLEARED]["sha256"]]["content_rating"] = "nsfw"
    with pytest.raises(ad.LoraAdapterError) as ei:
        ad.resolve_h3_lora("h3s1-060", policy=pol)           # an unrelated, valid entry
    assert _code(ei) == "LORA_POLICY_INVALID"


def test_consistent_combinations_load():
    for restricted, rating in [(True, "general"), (True, "sensitive"), (True, "nsfw"), (False, "general")]:
        pol = _custom(CLEARED, restricted=restricted, content_rating=rating)
        out = ad.resolve_h3_lora(CLEARED, policy=pol, allow_restricted=True)
        assert out["restricted"] is restricted and out["content_rating"] == rating


def test_restricted_entry_with_a_valid_rating_still_needs_the_flag():
    with pytest.raises(ad.LoraAdapterError) as ei:
        ad.resolve_h3_lora(RESTRICTED)
    assert _code(ei) == "LORA_RESTRICTED"


@pytest.mark.parametrize("extra", [{"content_rating_x": 1}, {"confirmer": "user"}, {"rating": "general"}])
def test_unknown_policy_keys_are_invalid(extra):
    pol = _custom(CLEARED, **extra)
    with pytest.raises(ad.LoraAdapterError) as ei:
        ad.resolve_h3_lora(CLEARED, policy=pol)
    assert _code(ei) == "LORA_POLICY_INVALID"


def test_restricted_and_reason_remain_mandatory():
    for drop in ("restricted", "reason"):
        with pytest.raises(ad.LoraAdapterError) as ei:
            ad.resolve_h3_lora(CLEARED, policy=_custom(CLEARED, **{drop: _DROP}))
        assert _code(ei) == "LORA_POLICY_INVALID"


# ------------------------------------------------------------------ decision-file audit (sha against the S1 inventory)
def _record(lora_id, **over):
    rec = {"id": lora_id, "sha256": _by_id()[lora_id]["sha256"], "content_rating": DECIDED[lora_id],
           "decided_at": "2026-12-28T00:41:47Z", "confirmer": "user", "rating_source": "operator_review",
           "rating_decision_id": f"card-direct:{lora_id}"}
    rec.update(over)
    return rec


def _write(tmp_path, rows, newline="\r\n"):
    p = tmp_path / "decisions.jsonl"
    p.write_bytes((newline.join(json.dumps(r) for r in rows) + newline).encode())
    return p


def test_audit_passes_for_a_complete_matching_file_including_crlf(tmp_path):
    for nl in ("\n", "\r\n"):
        assert ad.audit_policy_against_decisions(_write(tmp_path, [_record(i) for i in DECIDED], nl)) == []


def test_audit_reads_the_env_path_when_none_is_given(tmp_path, monkeypatch):
    monkeypatch.setenv(ENV, str(_write(tmp_path, [_record(i) for i in DECIDED])))
    assert ad.audit_policy_against_decisions() == []


def test_audit_without_any_path_reports_instead_of_passing(monkeypatch):
    monkeypatch.delenv(ENV, raising=False)
    assert ad.audit_policy_against_decisions() != []
    assert ad.audit_policy_against_decisions("") != []


def test_audit_reports_a_missing_file(tmp_path):
    assert ad.audit_policy_against_decisions(tmp_path / "nope.jsonl") != []


@pytest.mark.parametrize("what", ["missing_record", "sha", "rating", "decision_id", "confirmer"])
def test_audit_flags_every_kind_of_drift(tmp_path, what):
    rows = [_record(i) for i in DECIDED]
    if what == "missing_record":
        rows = [r for r in rows if r["id"] != RESTRICTED]
    elif what == "sha":
        rows[0] = _record("h3s1-008", sha256="0" * 64)
    elif what == "rating":
        rows[0] = _record("h3s1-008", content_rating="nsfw")
    elif what == "decision_id":
        rows[0] = _record("h3s1-008", rating_decision_id="card-direct:other")
    elif what == "confirmer":
        rows[0] = _record("h3s1-008", confirmer="bot")
    issues = ad.audit_policy_against_decisions(_write(tmp_path, rows))
    assert issues and all(isinstance(i, str) for i in issues)


def test_audit_ignores_garbage_lines_but_does_not_accept_them_as_records(tmp_path):
    p = _write(tmp_path, [_record(i) for i in DECIDED if i != RESTRICTED])
    p.write_bytes(p.read_bytes() + b"not json\r\n[1,2]\r\n")
    assert any(RESTRICTED in i for i in ad.audit_policy_against_decisions(p))


def test_audit_does_not_require_a_decision_for_unrestricted_entries(tmp_path):
    assert not any(x in i for i in ad.audit_policy_against_decisions(_write(tmp_path, [_record(i) for i in DECIDED])) for x in UNRESTRICTED)


def test_the_audit_never_writes(tmp_path):
    p = _write(tmp_path, [_record(i) for i in DECIDED])
    before = p.read_bytes()
    ad.audit_policy_against_decisions(p)
    assert p.read_bytes() == before and Path(p).exists()
