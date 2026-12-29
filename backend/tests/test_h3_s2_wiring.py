"""H3 S2 wiring: the H3 LoRA adapter gate runs inside comfyui.dispatch before any H3 dispatch."""
from __future__ import annotations

import pytest

from app.printfilm_studio.model_library_catalog import public_model_library_catalog
from app.services.comfyui import dispatch
from app.services.comfyui.dispatch import lora_dispatch_blocker

PDMD = "minimax_h3_pdmd_2nfe_comfyui.safetensors"       # h3s1-009 unrestricted
SWAP = "h3_character_swap_v1.5.safetensors"              # h3s1-008 restricted
PDMD_SHA = "5feaeef13df31f98f36364a95e7ce9e8ff0afd71570d1c53d7c3be599e3a0f22"
SWAP_SHA = "8f2c3c3eba161df8d0c6099598b4730f641f5ce01e04cd16d2427cff8a35218f"


@pytest.fixture(autouse=True)
def _loaded_files_match_inventory(monkeypatch):
    """P3-1b: these tests exercise the other gates; simulate files whose on-disk sha256 equals the S1 inventory."""
    from app.printfilm_studio import h3_model_inventory as inventory
    from app.services.comfyui import dispatch as _dispatch

    by_id = {e["id"]: e["sha256"] for e in inventory.load_h3_inventory()["entries"]}
    monkeypatch.setattr(_dispatch, "resolve_loaded_lora_sha256", lambda ids: {i: by_id.get(i) for i in ids})


class _Route:
    def __init__(self, protocol="comfyui", upstream="minimax-h3-image"):
        self.protocol, self.upstream_model = protocol, upstream


def gate(sel, **kw):
    return lora_dispatch_blocker("image", "x", sel, route=_Route(), **kw)


def test_unrestricted_h3_lora_dispatches():
    assert gate([{"lora": PDMD}]) is None
    assert gate([{"lora": f"comfyui-lora:{PDMD}", "strength_model": 0.5}]) is None


def _authorise(tmp_path, monkeypatch, lora_id="h3s1-008"):
    """P3-2: a restricted LoRA needs an operator decision record; write one for this test."""
    import json
    from app.printfilm_studio import h3_model_inventory as _inv
    sha = next(e["sha256"] for e in _inv.load_h3_inventory()["entries"] if e["id"] == lora_id)
    f = tmp_path / "decisions.jsonl"
    f.write_text(json.dumps({"id": lora_id, "sha256": sha, "content_rating": "nsfw",
                             "decided_at": "2026-12-28T05:00:00+08:00", "confirmer": "user"}) + "\n", encoding="utf-8")
    monkeypatch.setenv("FILMPRINT_H3_RATING_DECISIONS", str(f))
    return [lora_id]


def test_restricted_h3_lora_rejected_by_default_and_needs_real_bool(tmp_path, monkeypatch):
    ack = _authorise(tmp_path, monkeypatch)
    assert gate([{"lora": SWAP}]).startswith("LORA_RESTRICTED")
    assert gate([{"lora": SWAP}], allow_restricted=True).startswith("LORA_ACK_MISSING")  # P3-2: flag alone is not enough
    assert gate([{"lora": SWAP}], allow_restricted=True, restricted_ack_ids=ack) is None
    for flag in (1, "true", None, [True]):
        assert gate([{"lora": SWAP}], allow_restricted=flag).startswith("LORA_INVALID_FLAG")


def test_whole_batch_rejected_when_any_h3_lora_fails():
    assert gate([{"lora": PDMD}, {"lora": SWAP}]).startswith("LORA_RESTRICTED")
    assert gate([{"lora": SWAP}, {"lora": PDMD}]).startswith("LORA_RESTRICTED")


def test_disabled_restricted_lora_is_not_gated():
    assert gate([{"lora": PDMD}, {"lora": SWAP, "enabled": False}]) is None


def test_h3_template_lora_must_be_in_inventory(monkeypatch):
    from app.services.comfyui import workflow_registry

    real = workflow_registry.get_workflow_registry().select

    class _Tpl:
        def __init__(self, t):
            self.key, self.data = t.key, {**t.data, "lora_policy": {"mode": "declared",
                                                                       "compatible_loras": [PDMD, "rogue.safetensors"]}}

    class _Reg:
        def select(self, *a, **k):
            return _Tpl(real(*a, **k))

    monkeypatch.setattr(dispatch, "get_workflow_registry", lambda: _Reg())
    assert gate([{"lora": "rogue.safetensors"}]).startswith("LORA_NOT_REGISTERED")
    assert gate([{"lora": PDMD}]) is None


def test_non_h3_template_is_not_routed_through_h3_gate(monkeypatch):
    from app.services.comfyui import workflow_registry

    real = workflow_registry.get_workflow_registry().select

    class _Tpl:
        def __init__(self, t):
            self.key = t.key
            self.data = {**t.data, "model_family": "other", "lora_policy": {"mode": "declared", "compatible_loras": [SWAP]}}

    class _Reg:
        def select(self, *a, **k):
            return _Tpl(real(*a, **k))

    monkeypatch.setattr(dispatch, "get_workflow_registry", lambda: _Reg())
    assert gate([{"lora": SWAP}]) is None


def test_bad_inventory_fails_closed(monkeypatch):
    from app.printfilm_studio import h3_model_inventory as inv

    def boom(*a, **k):
        raise inv.InventoryError("broken")

    monkeypatch.setattr(inv, "load_h3_inventory", boom)
    assert gate([{"lora": PDMD}]).startswith("LORA_INVENTORY_INVALID")


def test_not_implemented_marker_is_gone_from_backend_gates():
    assert not hasattr(dispatch, "NOT_IMPLEMENTED")
    sel = [{"lora": PDMD}]
    assert lora_dispatch_blocker("image", "x", sel, route=_Route("openai")).startswith("LORA_ENGINE_NO_INJECTION")
    assert lora_dispatch_blocker("audio", "x", sel, route=_Route()).startswith("LORA_UNSUPPORTED_KIND")


def _scan(sha, dispatchable_runtime="VERIFIED"):
    return {"packs": [{"model": {"id": "h3", "name": "H3", "capabilities": ["image"]}, "status": "DISCOVERED",
                       "adapter_status": "REGISTERED", "runtime_compatibility": dispatchable_runtime,
                       "components": [{"id": "lora1", "kind": "lora", "status": "PRESENT", "size_bytes": 1,
                                       "sha256": sha}]}]}


def test_catalog_h3_lora_uses_adapter_gate():
    ok = public_model_library_catalog(_scan(PDMD_SHA), discovery_enabled=True)["loras"][0]
    assert ok["dispatchable"] is True and ok["dispatch_blocker"] is None and ok["h3_gate"] == "PASS"
    restricted = public_model_library_catalog(_scan(SWAP_SHA), discovery_enabled=True)["loras"][0]
    assert restricted["dispatchable"] is False and restricted["dispatch_blocker"] == "LORA_RESTRICTED"
    pending = public_model_library_catalog(_scan(PDMD_SHA, "NOT_VERIFIED"), discovery_enabled=True)["loras"][0]
    assert pending["dispatchable"] is False and pending["dispatch_blocker"] == "RUNTIME_NOT_VERIFIED"
    other = public_model_library_catalog(_scan("c" * 64), discovery_enabled=True)["loras"][0]
    assert other["dispatchable"] is False and other["dispatch_blocker"] == "LORA_ENGINE_NO_INJECTION"
    assert "h3_gate" not in other


def test_duplicate_inventory_name_is_ambiguous(monkeypatch):
    from app.printfilm_studio import h3_model_inventory as inv

    real = inv.load_h3_inventory()
    dup = dict(next(e for e in real["entries"] if e["kind"] == "loras" and e["name"] == PDMD))
    dup["id"] = "h3s1-dup-test"
    fake = dict(real, entries=list(real["entries"]) + [dup])
    monkeypatch.setattr(inv, "load_h3_inventory", lambda *a, **k: fake)
    for flag in (False, True):
        msg = gate([{"lora": PDMD}], allow_restricted=flag)
        assert msg is not None and msg.startswith("LORA_AMBIGUOUS"), msg
        assert PDMD in msg
    # 只有重名項目觸發；其他 LoRA 仍照常判定
    assert gate([{"lora": SWAP}]).startswith("LORA_RESTRICTED")
