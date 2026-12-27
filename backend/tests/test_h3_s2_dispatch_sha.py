"""H3 S2 P3-1b: the dispatch gate hashes the file actually on disk and binds it to the S1 sha256 (fail-closed)."""
from __future__ import annotations

import hashlib

import pytest

from app.printfilm_studio import h3_model_inventory as inv
from app.services.comfyui import dispatch
from app.services.comfyui.dispatch import lora_dispatch_blocker

PDMD = "minimax_h3_pdmd_2nfe_comfyui.safetensors"   # h3s1-009 unrestricted
PDMD_ID = "h3s1-009"
SWAP = "h3_character_swap_v1.5.safetensors"          # h3s1-008 restricted
SWAP_ID = "h3s1-008"
ENV = "FILMPRINT_H3_LORA_ROOT"


class _Route:
    protocol, upstream_model = "comfyui", "minimax-h3-image"


def gate(sel, **kw):
    return lora_dispatch_blocker("image", "x", sel, route=_Route(), **kw)


def _entry(lora_id):
    return next(e for e in inv.load_h3_inventory()["entries"] if e["id"] == lora_id)


def _place(root, lora_id, content=b"not the real lora"):
    path = root / _entry(lora_id)["rel_path"]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def _inventory_sha(ids):
    return {i: _entry(i)["sha256"] for i in ids}


def test_same_name_swapped_file_on_disk_is_rejected(tmp_path, monkeypatch):
    monkeypatch.setenv(ENV, str(tmp_path))
    _place(tmp_path, PDMD_ID)
    assert gate([{"lora": PDMD}]).startswith("LORA_SHA_MISMATCH")


def test_missing_file_or_unset_root_is_unknown(tmp_path, monkeypatch):
    monkeypatch.setenv(ENV, str(tmp_path))
    assert gate([{"lora": PDMD}]).startswith("LORA_SHA_UNKNOWN")
    monkeypatch.delenv(ENV)
    assert gate([{"lora": PDMD}]).startswith("LORA_SHA_UNKNOWN")


def test_matching_sha_dispatches(monkeypatch):
    monkeypatch.setattr(dispatch, "resolve_loaded_lora_sha256", lambda ids: _inventory_sha(ids))
    assert gate([{"lora": PDMD}]) is None


def test_resolver_returning_none_or_garbage_is_unknown(monkeypatch):
    for bad in ({PDMD_ID: None}, {}, {PDMD_ID: "zz"}):
        monkeypatch.setattr(dispatch, "resolve_loaded_lora_sha256", lambda ids, bad=bad: bad)
        assert gate([{"lora": PDMD}]).startswith("LORA_SHA_UNKNOWN")


def _authorise(tmp_path, monkeypatch, lora_id="h3s1-008"):
    """P3-2: a restricted LoRA needs an operator decision record; write one for this test."""
    import json
    from app.printfilm_studio import h3_model_inventory as _inv
    sha = next(e["sha256"] for e in _inv.load_h3_inventory()["entries"] if e["id"] == lora_id)
    f = tmp_path / "decisions.jsonl"
    f.write_text(json.dumps({"id": lora_id, "sha256": sha, "content_rating": "restricted",
                             "decided_at": "2026-12-28T05:00:00+08:00", "confirmer": "user"}) + "\n", encoding="utf-8")
    monkeypatch.setenv("FILMPRINT_H3_RATING_DECISIONS", str(f))
    return [lora_id]


def test_allow_restricted_behaviour_is_unchanged(tmp_path, monkeypatch):
    ack = _authorise(tmp_path, monkeypatch)
    monkeypatch.setattr(dispatch, "resolve_loaded_lora_sha256", lambda ids: _inventory_sha(ids))
    assert gate([{"lora": SWAP}]).startswith("LORA_RESTRICTED")
    assert gate([{"lora": SWAP}], allow_restricted=True, restricted_ack_ids=ack) is None
    for flag in (1, "true", None):
        assert gate([{"lora": SWAP}], allow_restricted=flag).startswith("LORA_INVALID_FLAG")


def test_restricted_allowed_but_swapped_file_still_rejected(tmp_path, monkeypatch):
    ack = _authorise(tmp_path, monkeypatch)
    monkeypatch.setattr(dispatch, "resolve_loaded_lora_sha256", lambda ids: {i: "ab" * 32 for i in ids})
    assert gate([{"lora": SWAP}], allow_restricted=True, restricted_ack_ids=ack).startswith("LORA_SHA_MISMATCH")


def test_one_swapped_file_rejects_whole_batch(tmp_path, monkeypatch):
    ack = _authorise(tmp_path, monkeypatch)
    def loaded(ids):
        out = _inventory_sha(ids)
        out[SWAP_ID] = "cd" * 32
        return out

    monkeypatch.setattr(dispatch, "resolve_loaded_lora_sha256", loaded)
    assert gate([{"lora": PDMD}, {"lora": SWAP}], allow_restricted=True, restricted_ack_ids=ack).startswith("LORA_SHA_MISMATCH")


def test_resolver_hashes_real_file_content(tmp_path, monkeypatch):
    monkeypatch.setenv(ENV, str(tmp_path))
    data = b"abc" * 100000
    _place(tmp_path, PDMD_ID, data)
    assert dispatch.resolve_loaded_lora_sha256([PDMD_ID]) == {PDMD_ID: hashlib.sha256(data).hexdigest()}


def test_resolver_rejects_path_escape(tmp_path, monkeypatch):
    root = tmp_path / "root"
    root.mkdir()
    (tmp_path / "evil.safetensors").write_bytes(b"x")
    monkeypatch.setenv(ENV, str(root))
    real = inv.load_h3_inventory()

    def forged(path=None):
        doc = dict(real)
        doc["entries"] = [dict(e, rel_path="../evil.safetensors") if e["id"] == PDMD_ID else e for e in real["entries"]]
        return doc

    monkeypatch.setattr(inv, "load_h3_inventory", forged)
    assert dispatch.resolve_loaded_lora_sha256([PDMD_ID]) == {PDMD_ID: None}


def test_resolver_unknown_id_or_directory_is_none(tmp_path, monkeypatch):
    monkeypatch.setenv(ENV, str(tmp_path))
    (tmp_path / _entry(PDMD_ID)["rel_path"]).mkdir(parents=True)
    assert dispatch.resolve_loaded_lora_sha256([PDMD_ID, "nope"]) == {PDMD_ID: None, "nope": None}


def test_catalog_sha_match_is_required_for_dispatchable():
    from app.printfilm_studio.model_library_catalog import public_model_library_catalog

    def scan(sha):
        return {"packs": [{"model": {"id": "m", "name": "M", "capabilities": ["video"]}, "status": "DISCOVERED",
                           "adapter_status": "REGISTERED", "runtime_compatibility": "VERIFIED",
                           "components": [{"id": "l", "kind": "lora", "status": "PRESENT", "sha256": sha}]}]}

    good = public_model_library_catalog(scan(_entry(PDMD_ID)["sha256"]), discovery_enabled=True)["loras"][0]
    assert good["sha_match"] is True and good["dispatchable"] is True
    bad = public_model_library_catalog(scan("ab" * 32), discovery_enabled=True)["loras"][0]
    assert bad["sha_match"] is False and bad["dispatchable"] is False


def test_unset_root_never_falls_back_to_cwd(tmp_path, monkeypatch):
    _place(tmp_path, PDMD_ID)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv(ENV, raising=False)
    assert dispatch.resolve_loaded_lora_sha256([PDMD_ID]) == {PDMD_ID: None}
