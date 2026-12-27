"""H3 S2 P3-1: dispatch-time sha256 binding (catalog side). Same-name file swap must not bypass the policy."""
from __future__ import annotations

import pytest

from app.printfilm_studio import model_library_catalog as cat
from app.printfilm_studio.model_library_catalog import h3_lora_sha_binding, public_model_library_catalog

PDMD_ID, PDMD_SHA = "h3s1-009", "5feaeef13df31f98f36364a95e7ce9e8ff0afd71570d1c53d7c3be599e3a0f22"
DMAD_ID, DMAD_SHA = "h3s1-060", "4d4ea608992d72303e4971f78728f587f43ecb72490f365a042ed82e37a907ce"
OTHER = "ab" * 32


def ref(i, sha):
    return {"id": i, "sha256": sha}


def test_same_sha_passes_and_reports_binding():
    out = h3_lora_sha_binding([ref(PDMD_ID, PDMD_SHA)], {PDMD_ID: PDMD_SHA})
    assert out["blocker"] is None
    assert out["lora_refs"] == [{"id": PDMD_ID, "sha256": PDMD_SHA, "loaded_file_sha256": PDMD_SHA, "sha_match": True}]


def test_same_name_swapped_file_is_rejected_as_mismatch():
    out = h3_lora_sha_binding([ref(PDMD_ID, PDMD_SHA)], {PDMD_ID: OTHER})
    assert out["blocker"] == "LORA_SHA_MISMATCH"
    assert out["lora_refs"][0]["sha_match"] is False


def test_ref_claiming_a_different_sha_is_rejected_as_mismatch():
    assert h3_lora_sha_binding([ref(PDMD_ID, OTHER)], {PDMD_ID: PDMD_SHA})["blocker"] == "LORA_SHA_MISMATCH"


@pytest.mark.parametrize("loaded", [{}, {PDMD_ID: None}, {PDMD_ID: ""}, {PDMD_ID: "abc"}, {PDMD_ID: PDMD_SHA.upper()}, {PDMD_ID: 5}])
def test_missing_or_malformed_loaded_sha_is_unknown(loaded):
    assert h3_lora_sha_binding([ref(PDMD_ID, PDMD_SHA)], loaded)["blocker"] == "LORA_SHA_UNKNOWN"


@pytest.mark.parametrize("bad", [{"id": PDMD_ID}, {"id": "no-such-id", "sha256": PDMD_SHA}, {"sha256": PDMD_SHA}, "h3s1-009", None])
def test_ref_without_sha_or_not_in_inventory_is_unknown(bad):
    assert h3_lora_sha_binding([bad], {PDMD_ID: PDMD_SHA})["blocker"] == "LORA_SHA_UNKNOWN"


def test_one_bad_ref_rejects_the_whole_batch():
    out = h3_lora_sha_binding([ref(PDMD_ID, PDMD_SHA), ref(DMAD_ID, DMAD_SHA)], {PDMD_ID: PDMD_SHA, DMAD_ID: OTHER})
    assert out["blocker"] == "LORA_SHA_MISMATCH"
    assert [r["sha_match"] for r in out["lora_refs"]] == [True, False]


def test_mismatch_outranks_unknown_in_a_mixed_batch():
    out = h3_lora_sha_binding([ref(PDMD_ID, PDMD_SHA), ref(DMAD_ID, DMAD_SHA)], {PDMD_ID: OTHER})
    assert out["blocker"] == "LORA_SHA_MISMATCH"


@pytest.mark.parametrize("refs", [None, "x", [], {}])
def test_non_list_or_empty_refs_fail_closed(refs):
    assert h3_lora_sha_binding(refs, {PDMD_ID: PDMD_SHA})["blocker"] == "LORA_SHA_UNKNOWN"


def test_non_mapping_loaded_fails_closed():
    assert h3_lora_sha_binding([ref(PDMD_ID, PDMD_SHA)], None)["blocker"] == "LORA_SHA_UNKNOWN"


def test_inventory_failure_fails_closed(monkeypatch):
    from app.printfilm_studio import h3_model_inventory as inv

    def boom():
        raise inv.InventoryError("x")

    monkeypatch.setattr(inv, "load_h3_inventory", boom)
    assert h3_lora_sha_binding([ref(PDMD_ID, PDMD_SHA)], {PDMD_ID: PDMD_SHA})["blocker"] == "LORA_SHA_UNKNOWN"


def _scan(sha):
    return {"packs": [{"model": {"id": "m", "name": "M", "capabilities": ["video"]}, "status": "DISCOVERED",
                       "adapter_status": "REGISTERED", "runtime_compatibility": "VERIFIED",
                       "components": [{"id": "l", "kind": "lora", "status": "PRESENT", "sha256": sha}]}]}


def test_catalog_entry_exposes_sha_match_and_swapped_file_is_not_dispatchable():
    ok = public_model_library_catalog(_scan(PDMD_SHA), discovery_enabled=True)["loras"][0]
    assert ok["dispatchable"] is True and ok["sha_match"] is True and ok["loaded_file_sha256"] == PDMD_SHA
    swapped = public_model_library_catalog(_scan(OTHER), discovery_enabled=True)["loras"][0]
    assert swapped["dispatchable"] is False and swapped["sha_match"] is False
    assert swapped["dispatch_blocker"] == "LORA_ENGINE_NO_INJECTION"


def test_catalog_entry_without_sha_is_blocked_with_sha_unknown():
    e = public_model_library_catalog(_scan(None), discovery_enabled=True)["loras"][0]
    assert e["dispatchable"] is False and e["sha_match"] is False and e["dispatch_blocker"] == "LORA_SHA_UNKNOWN"
