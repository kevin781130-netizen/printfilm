"""H3 S2: LoRA runtime adapter + restricted binding, fail-closed."""
from __future__ import annotations

import copy
import json

import pytest

from app.services import h3_lora_adapter as ad
from app.printfilm_studio import h3_model_inventory as inv

CLEARED = "h3s1-009"      # minimax_h3_pdmd_2nfe (distill, cleared)
CLEARED2 = "h3s1-060"     # dmad distill (cleared)
RESTRICTED = "h3s1-063"   # MysticXXX_MMH3-V1 (NSFW)
CHECKPOINT = "h3s1-001"   # kind != loras


def _entries():
    return {e["id"]: e for e in inv.load_h3_inventory()["entries"]}


def _code(excinfo):
    return excinfo.value.code


def test_cleared_lora_dispatches():
    out = ad.resolve_h3_lora(CLEARED)
    e = _entries()[CLEARED]
    assert out["id"] == CLEARED and out["restricted"] is False
    assert out["sha256"] == e["sha256"] and out["size_bytes"] == e["size_bytes"] and out["name"] == e["name"]
    assert ad.resolve_h3_lora({"id": CLEARED2, "sha256": _entries()[CLEARED2]["sha256"]})["id"] == CLEARED2


def test_restricted_lora_rejected_by_default_and_allowed_only_with_true():
    with pytest.raises(ad.LoraAdapterError) as ei:
        ad.resolve_h3_lora(RESTRICTED)
    assert _code(ei) == "LORA_RESTRICTED"
    with pytest.raises(ad.LoraAdapterError) as ei:
        ad.resolve_h3_lora(RESTRICTED, allow_restricted=False)
    assert _code(ei) == "LORA_RESTRICTED"
    out = ad.resolve_h3_lora(RESTRICTED, allow_restricted=True)
    assert out["restricted"] is True and out["id"] == RESTRICTED


@pytest.mark.parametrize("flag", [1, "yes", "true", None, [], 0])
def test_allow_restricted_must_be_a_real_bool(flag):
    with pytest.raises(ad.LoraAdapterError) as ei:
        ad.resolve_h3_lora(RESTRICTED, allow_restricted=flag)
    assert _code(ei) == "LORA_INVALID_FLAG"


def test_every_lora_is_restricted_by_default_except_the_two_cleared():
    ok = []
    for e in inv.load_h3_inventory()["entries"]:
        if e["kind"] != "loras":
            continue
        try:
            ad.resolve_h3_lora(e["id"])
            ok.append(e["id"])
        except ad.LoraAdapterError as exc:
            assert exc.code == "LORA_RESTRICTED"
        assert ad.resolve_h3_lora(e["id"], allow_restricted=True)["id"] == e["id"]
    assert sorted(ok) == [CLEARED, CLEARED2]


def test_policy_covers_exactly_the_13_inventory_loras_by_sha256():
    loras = [e for e in inv.load_h3_inventory()["entries"] if e["kind"] == "loras"]
    assert len(loras) == 13
    assert {e["sha256"] for e in loras} == set(ad.H3_LORA_POLICY)
    assert sum(1 for v in ad.H3_LORA_POLICY.values() if not v["restricted"]) == 2


@pytest.mark.parametrize("sha", ["xyz", "", "A" * 64, "g" * 64, "a" * 63, "a" * 65, 5, None])
def test_bad_sha256_format_rejected(sha):
    with pytest.raises(ad.LoraAdapterError) as ei:
        ad.resolve_h3_lora({"id": CLEARED, "sha256": sha})
    assert _code(ei) == "LORA_SHA256_INVALID"


def test_wrong_but_well_formed_sha256_rejected():
    with pytest.raises(ad.LoraAdapterError) as ei:
        ad.resolve_h3_lora({"id": CLEARED, "sha256": "0" * 64})
    assert _code(ei) == "LORA_SHA256_MISMATCH"


@pytest.mark.parametrize("ref", ["h3s1-999", "", "unknown", "H3S1-009", " h3s1-009"])
def test_unregistered_lora_rejected(ref):
    with pytest.raises(ad.LoraAdapterError) as ei:
        ad.resolve_h3_lora(ref)
    assert _code(ei) == "LORA_NOT_REGISTERED"


def test_non_lora_entry_rejected_even_when_registered():
    with pytest.raises(ad.LoraAdapterError) as ei:
        ad.resolve_h3_lora(CHECKPOINT)
    assert _code(ei) == "LORA_KIND_MISMATCH"


@pytest.mark.parametrize("ref", [None, 5, True, [], {"sha256": "a" * 64}, {"id": 5}, {"id": CLEARED, "extra": 1}, b"h3s1-009"])
def test_malformed_refs_rejected(ref):
    with pytest.raises(ad.LoraAdapterError) as ei:
        ad.resolve_h3_lora(ref)
    assert _code(ei) == "LORA_REF_INVALID"


def _tampered(tmp_path, mutate):
    doc = copy.deepcopy(json.loads(inv.DEFAULT_PATH.read_text(encoding="utf-8")))
    mutate(doc)
    p = tmp_path / "inv.json"
    p.write_text(json.dumps(doc), encoding="utf-8")
    return p


def test_tampered_inventory_fails_closed(tmp_path):
    p = _tampered(tmp_path, lambda d: d["entries"][8].__setitem__("sha256", "zz"))
    with pytest.raises(ad.LoraAdapterError) as ei:
        ad.resolve_h3_lora(CLEARED, inventory_path=p)
    assert _code(ei) == "LORA_INVENTORY_INVALID"
    with pytest.raises(ad.LoraAdapterError) as ei:
        ad.resolve_h3_lora(CLEARED, inventory_path=tmp_path / "missing.json")
    assert _code(ei) == "LORA_INVENTORY_INVALID"


def test_lora_with_changed_sha_has_no_policy_and_is_rejected(tmp_path):
    def mutate(d):
        d["entries"][8]["sha256"] = "1" * 64
    p = _tampered(tmp_path, mutate)
    with pytest.raises(ad.LoraAdapterError) as ei:
        ad.resolve_h3_lora(CLEARED, inventory_path=p, allow_restricted=True)
    assert _code(ei) == "LORA_POLICY_MISSING"


def test_policy_shape_is_validated():
    for bad in ({"restricted": "no", "reason": "x"}, {"restricted": False}, {"restricted": False, "reason": ""},
                {"restricted": False, "reason": "x", "extra": 1}):
        pol = {_entries()[CLEARED]["sha256"]: bad}
        with pytest.raises(ad.LoraAdapterError) as ei:
            ad.resolve_h3_lora(CLEARED, policy=pol)
        assert _code(ei) == "LORA_POLICY_INVALID"


def test_result_is_path_free_except_inventory_relative_binding():
    out = ad.resolve_h3_lora(CLEARED)
    assert set(out) == {"id", "name", "source", "sha256", "size_bytes", "restricted", "rel_path", "content_rating", "rating_decision_id"}
    assert not out["rel_path"].startswith("/") and ":" not in out["rel_path"]


def test_blocker_helper_returns_none_or_code():
    assert ad.h3_lora_blocker([CLEARED, CLEARED2]) is None
    assert ad.h3_lora_blocker([]) is None
    assert ad.h3_lora_blocker([CLEARED, RESTRICTED]).startswith("LORA_RESTRICTED")
    assert ad.h3_lora_blocker([CLEARED, RESTRICTED], allow_restricted=True) is None
    assert ad.h3_lora_blocker(["nope"]).startswith("LORA_NOT_REGISTERED")
    assert ad.h3_lora_blocker(None).startswith("LORA_REF_INVALID")
    assert ad.h3_lora_blocker("h3s1-009").startswith("LORA_REF_INVALID")


def test_batch_limits_and_duplicates():
    with pytest.raises(ad.LoraAdapterError) as ei:
        ad.resolve_h3_loras([CLEARED, CLEARED])
    assert _code(ei) == "LORA_DUPLICATE"
    with pytest.raises(ad.LoraAdapterError) as ei:
        ad.resolve_h3_loras([CLEARED, {"id": CLEARED, "sha256": _entries()[CLEARED]["sha256"]}])
    assert _code(ei) == "LORA_DUPLICATE"
    ids = [e["id"] for e in inv.load_h3_inventory()["entries"] if e["kind"] == "loras"][:9]
    with pytest.raises(ad.LoraAdapterError) as ei:
        ad.resolve_h3_loras(ids, allow_restricted=True)
    assert _code(ei) == "LORA_TOO_MANY"
    assert [o["id"] for o in ad.resolve_h3_loras([CLEARED, RESTRICTED], allow_restricted=True)] == [CLEARED, RESTRICTED]


def test_one_restricted_in_batch_rejects_whole_batch():
    with pytest.raises(ad.LoraAdapterError) as ei:
        ad.resolve_h3_loras([CLEARED, RESTRICTED])
    assert _code(ei) == "LORA_RESTRICTED"
