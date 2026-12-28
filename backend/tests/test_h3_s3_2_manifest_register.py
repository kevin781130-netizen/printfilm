"""H3 S3-2: FL2VA manifest registration cross-checks the manifest's LoRA ratings against the policy table and the operator decision file."""
from __future__ import annotations

import copy
import json

import pytest

from app.printfilm_studio import h3_model_inventory as inv
from app.services import h3_lora_adapter as ad
from app.services.fl2va_manifest import Fl2vaManifestError, Fl2vaManifestRegistry

ENV = "FILMPRINT_H3_RATING_DECISIONS"
CLEARED, CLEARED2 = "h3s1-009", "h3s1-060"
SWAP, COMBAT, MYSTIC = "h3s1-008", "h3s1-058", "h3s1-063"
DECIDED = {"h3s1-008": "general", "h3s1-057": "general", "h3s1-058": "sensitive", "h3s1-059": "sensitive", "h3s1-061": "general",
           "h3s1-062": "general", "h3s1-063": "nsfw", "h3s1-064": "nsfw", "h3s1-065": "nsfw", "h3s1-066": "general", "h3s1-067": "general"}


def _by_id():
    return {e["id"]: e for e in inv.load_h3_inventory()["entries"]}


def ref(lora_id, **over):
    rating = DECIDED.get(lora_id, "general")
    r = {"id": lora_id, "sha256": _by_id()[lora_id]["sha256"], "content_rating": rating}
    r.update(over)
    return r


def entry(*refs, manifest_id="fl2va-a", **over):
    e = {"manifest_id": manifest_id, "lora_refs": list(refs)}
    e.update(over)
    return e


@pytest.fixture
def decisions(tmp_path, monkeypatch):
    rows = [{"id": i, "sha256": _by_id()[i]["sha256"], "content_rating": r, "decided_at": "2026-12-28T00:41:47Z", "confirmer": "user",
             "rating_source": "operator_review", "rating_decision_id": f"card-direct:{i}"} for i, r in DECIDED.items()]
    p = tmp_path / "decisions.jsonl"
    p.write_bytes(("\r\n".join(json.dumps(r) for r in rows) + "\r\n").encode())
    monkeypatch.setenv(ENV, str(p))
    return p


@pytest.fixture
def reg():
    return Fl2vaManifestRegistry()


def code(fn):
    with pytest.raises(Fl2vaManifestError) as e:
        fn()
    return e.value.code


# ------------------------------------------------------------------ happy paths
def test_matching_unrestricted_entry_registers_and_derives_no_ack(reg, decisions):
    out = reg.register(entry(ref(CLEARED), ref(CLEARED2)))
    assert out["requires_restricted_ack"] is False and reg.get("fl2va-a") == out


def test_entry_with_a_restricted_lora_derives_requires_ack_true(reg, decisions):
    out = reg.register(entry(ref(CLEARED), ref(MYSTIC)))
    assert out["requires_restricted_ack"] is True
    assert [r["content_rating"] for r in out["lora_refs"]] == ["general", "nsfw"]


def test_empty_lora_list_is_legal(reg, decisions):
    assert reg.register(entry())["requires_restricted_ack"] is False


def test_hand_filled_flag_is_accepted_only_when_it_equals_the_derived_value(reg, decisions):
    assert reg.register(entry(ref(MYSTIC), requires_restricted_ack=True, manifest_id="a"))["requires_restricted_ack"] is True
    assert reg.register(entry(ref(CLEARED), requires_restricted_ack=False, manifest_id="b"))["requires_restricted_ack"] is False


# ------------------------------------------------------------------ rating mismatch vs the policy table
@pytest.mark.parametrize("lora_id", [CLEARED, MYSTIC, COMBAT])
def test_manifest_rating_that_differs_from_the_policy_is_refused(reg, decisions, lora_id):
    truth = DECIDED.get(lora_id, "general")
    wrong = [r for r in ("general", "sensitive", "nsfw") if r != truth]
    assert len(wrong) == 2
    for bad in wrong:
        assert code(lambda: reg.register(entry(ref(lora_id, content_rating=bad)))) == "MANIFEST_RATING_MISMATCH"
        assert reg.get("fl2va-a") is None


@pytest.mark.parametrize("bad", [None, "", "NSFW", " nsfw", 1, ["nsfw"], "restricted"])
def test_missing_or_malformed_manifest_rating_is_a_mismatch(reg, decisions, bad):
    r = ref(MYSTIC, content_rating=bad)
    assert code(lambda: reg.register(entry(r))) == "MANIFEST_RATING_MISMATCH"


def test_manifest_rating_key_absent_is_a_mismatch(reg, decisions):
    r = ref(MYSTIC)
    del r["content_rating"]
    assert code(lambda: reg.register(entry(r))) == "MANIFEST_RATING_MISMATCH"


def test_a_policy_entry_without_a_rating_is_a_mismatch_not_a_pass(reg, decisions):
    pol = {s: dict(v) for s, v in ad.H3_LORA_POLICY.items()}
    sha = _by_id()[CLEARED]["sha256"]
    pol[sha] = {k: v for k, v in pol[sha].items() if k != "content_rating"}
    assert code(lambda: reg.register(entry(ref(CLEARED)), policy=pol)) == "MANIFEST_RATING_MISMATCH"


# ------------------------------------------------------------------ derived flag may not be forged
@pytest.mark.parametrize("flag", [False, 0, "false", None, "true", 1])
def test_hand_filled_flag_that_disagrees_with_a_restricted_ref_is_refused(reg, decisions, flag):
    assert code(lambda: reg.register(entry(ref(MYSTIC), requires_restricted_ack=flag))) == "MANIFEST_RATING_MISMATCH"
    assert reg.get("fl2va-a") is None


def test_hand_filled_true_on_an_unrestricted_only_entry_is_also_refused(reg, decisions):
    assert code(lambda: reg.register(entry(ref(CLEARED), requires_restricted_ack=True))) == "MANIFEST_RATING_MISMATCH"


# ------------------------------------------------------------------ decision file cross-check
def test_restricted_ref_without_a_decision_file_is_refused(reg, monkeypatch):
    monkeypatch.delenv(ENV, raising=False)
    assert code(lambda: reg.register(entry(ref(MYSTIC)))) == "MANIFEST_RATING_MISMATCH"


def test_unrestricted_only_entry_does_not_need_a_decision_file(reg, monkeypatch):
    monkeypatch.delenv(ENV, raising=False)
    assert reg.register(entry(ref(CLEARED)))["requires_restricted_ack"] is False


def _rewrite(path, mutate):
    rows = [json.loads(x) for x in path.read_bytes().decode().splitlines() if x.strip()]
    rows = mutate(rows)
    path.write_bytes(("\r\n".join(json.dumps(r) for r in rows) + "\r\n").encode())


@pytest.mark.parametrize("what", ["rating", "sha", "confirmer", "missing"])
def test_decision_file_disagreement_is_refused(reg, decisions, what):
    def mutate(rows):
        for r in rows:
            if r["id"] == MYSTIC:
                if what == "rating":
                    r["content_rating"] = "general"
                elif what == "sha":
                    r["sha256"] = "0" * 64
                elif what == "confirmer":
                    r["confirmer"] = "bot"
        return [r for r in rows if not (what == "missing" and r["id"] == MYSTIC)]
    _rewrite(decisions, mutate)
    assert code(lambda: reg.register(entry(ref(MYSTIC)))) == "MANIFEST_RATING_MISMATCH"


def test_explicit_decisions_path_overrides_the_environment(reg, decisions, tmp_path, monkeypatch):
    monkeypatch.delenv(ENV, raising=False)
    assert reg.register(entry(ref(MYSTIC)), decisions_path=decisions)["requires_restricted_ack"] is True


def test_unreadable_decision_file_is_refused(reg, tmp_path):
    assert code(lambda: reg.register(entry(ref(MYSTIC)), decisions_path=tmp_path / "nope.jsonl")) == "MANIFEST_RATING_MISMATCH"


# ------------------------------------------------------------------ fail-closed: nothing is registered on any failure
def test_one_bad_ref_rejects_the_whole_entry_and_leaves_the_registry_untouched(reg, decisions):
    reg.register(entry(ref(CLEARED), manifest_id="ok"))
    before = (reg.entries(), reg.loras())
    assert code(lambda: reg.register(entry(ref(CLEARED2), ref(MYSTIC, content_rating="general"), manifest_id="bad"))) == "MANIFEST_RATING_MISMATCH"
    assert (reg.entries(), reg.loras()) == before


# ------------------------------------------------------------------ structure, limits, sha normalisation, dedupe
def test_nine_refs_are_refused_and_eight_are_fine(reg, decisions):
    eight = [ref(i) for i in list(DECIDED)[:8]]
    assert reg.register(entry(*eight, manifest_id="eight"))["requires_restricted_ack"] is True
    nine = [ref(i) for i in list(DECIDED)[:9]]
    assert code(lambda: reg.register(entry(*nine, manifest_id="nine"))) == "LORA_TOO_MANY"


def test_same_id_or_same_sha_twice_in_one_entry_is_refused(reg, decisions):
    assert code(lambda: reg.register(entry(ref(CLEARED), ref(CLEARED)))) == "LORA_DUPLICATE"
    upper = ref(CLEARED, sha256=_by_id()[CLEARED]["sha256"].upper())
    assert code(lambda: reg.register(entry(ref(CLEARED), upper))) in {"LORA_DUPLICATE", "LORA_SHA_DUPLICATE"}


def test_same_sha_under_two_ids_is_reported_as_a_duplicate_sha(reg, decisions):
    sha = _by_id()[CLEARED]["sha256"]
    assert code(lambda: reg.register(entry(ref(CLEARED), ref(CLEARED2, sha256=sha)))) == "LORA_SHA_DUPLICATE"


@pytest.mark.parametrize("sha", ["0" * 63, "g" * 64, "", None, 5, "0" * 65])
def test_malformed_sha_is_refused(reg, decisions, sha):
    assert code(lambda: reg.register(entry(ref(CLEARED, sha256=sha)))) == "LORA_SHA256_INVALID"


def test_sha_is_normalised_by_strip_and_lowercase_but_never_trusted_blindly(reg, decisions):
    sha = _by_id()[CLEARED]["sha256"]
    assert reg.register(entry(ref(CLEARED, sha256=f"  {sha.upper()} \n")))["lora_refs"][0]["sha256"] == sha
    assert code(lambda: reg.register(entry(ref(CLEARED2, sha256=sha), manifest_id="x"))) == "LORA_SHA256_MISMATCH"


def test_unknown_id_is_refused(reg, decisions):
    assert code(lambda: reg.register(entry(ref(CLEARED, id="h3s1-999")))) == "LORA_NOT_REGISTERED"


def test_the_same_lora_in_two_manifests_is_registered_once(reg, decisions):
    reg.register(entry(ref(MYSTIC), manifest_id="pack-1"))
    reg.register(entry(ref(MYSTIC), ref(CLEARED), manifest_id="pack-2"))
    assert sorted(reg.loras()) == sorted([_by_id()[MYSTIC]["sha256"], _by_id()[CLEARED]["sha256"]])
    assert len(reg.entries()) == 2


def test_duplicate_manifest_id_is_refused_and_does_not_overwrite(reg, decisions):
    first = reg.register(entry(ref(CLEARED), manifest_id="dup"))
    assert code(lambda: reg.register(entry(ref(MYSTIC), manifest_id="dup"))) == "MANIFEST_DUPLICATE"
    assert reg.get("dup") == first


@pytest.mark.parametrize("bad", [None, "x", 1, [], {"lora_refs": "x"}, {"manifest_id": "", "lora_refs": []}, {"manifest_id": "a"},
                                 {"manifest_id": "a", "lora_refs": [], "extra": 1}, {"manifest_id": 3, "lora_refs": []},
                                 {"manifest_id": "a", "lora_refs": [{"id": "h3s1-009"}]}, {"manifest_id": "a", "lora_refs": ["h3s1-009"]},
                                 {"manifest_id": "a", "lora_refs": [{"id": "h3s1-009", "sha256": "x", "content_rating": "general", "x": 1}]}])
def test_malformed_entries_are_refused(reg, decisions, bad):
    with pytest.raises(Fl2vaManifestError):
        reg.register(bad)
    assert reg.entries() == {}


def test_registered_entries_are_immutable_copies(reg, decisions):
    src = entry(ref(CLEARED))
    out = reg.register(src)
    src["lora_refs"][0]["content_rating"] = "nsfw"
    out["lora_refs"][0]["content_rating"] = "nsfw"
    assert reg.get("fl2va-a")["lora_refs"][0]["content_rating"] == "general"


def test_registration_never_writes_the_decision_file(reg, decisions):
    before = decisions.read_bytes()
    reg.register(entry(ref(MYSTIC)))
    assert decisions.read_bytes() == before
