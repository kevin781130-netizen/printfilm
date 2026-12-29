"""W3894: FL2VA dispatch injects S2-gated LoRAs into the workflow LoRA node parameters.

Chain under test (no GPU, no network): preflight (manifest/policy/sha/restricted ack + user decision record)
-> channel must be the local ComfyUI video workflow -> S2 gate (lora_dispatch_blocker) -> submit with
``lora_selections`` -> adapter_submit exposes them to the ComfyUI provider via ``generation_options``.
Restricted LoRAs are fail-closed: no decisions file -> refused before submit.
"""
from __future__ import annotations

import json

import pytest

from app.printfilm_studio import h3_model_inventory as inv
from app.services.comfyui.options import current_generation_options
from app.services.engine_channels import LOCAL_COMFYUI_VIDEO_CHANNEL_ID
from app.services.fl2va_manifest import Fl2vaManifestRegistry

ENV = "FILMPRINT_H3_RATING_DECISIONS"
CLEARED, CLEARED2, SWAP = "h3s1-009", "h3s1-060", "h3s1-008"
SHOT = {"prompt": "rainy alley, courier turns", "duration": 5, "resolution": "480p", "aspect_ratio": "9:16",
        "model_id": "local-comfyui-video-model"}
COMFY = "minimax-h3-ref2va-comfyui"


def _by_id():
    return {e["id"]: e for e in inv.load_h3_inventory()["entries"]}


def mref(i, rating="general"):
    return {"id": i, "sha256": _by_id()[i]["sha256"], "content_rating": rating}


def jref(i):
    return {"id": i, "sha256": _by_id()[i]["sha256"]}


def row(route_id, engine=COMFY, manifest_id="m-a"):
    return {"route_id": route_id, "engine": engine, "manifest_id": manifest_id, "est_cost": 1.0, "est_available": True,
            "basis": "ESTIMATED", "source": "MOCK"}


def _decision_rec():
    return {"id": SWAP, "sha256": _by_id()[SWAP]["sha256"], "content_rating": "general", "decided_at": "2026-12-28T00:41:47Z",
            "confirmer": "user", "rating_source": "operator_review", "rating_decision_id": f"card-direct:{SWAP}"}


@pytest.fixture
def decisions(tmp_path, monkeypatch):
    p = tmp_path / "decisions.jsonl"
    p.write_text(json.dumps(_decision_rec()) + "\n", encoding="utf-8")
    monkeypatch.setenv(ENV, str(p))
    return p


@pytest.fixture
def reg(decisions):
    r = Fl2vaManifestRegistry()
    r.register({"manifest_id": "m-a", "lora_refs": [mref(CLEARED), mref(CLEARED2), mref(SWAP)]})
    return r


@pytest.fixture
def route_log(tmp_path):
    p = tmp_path / "route.log"
    p.write_text("route log\n", encoding="utf-8")
    return str(p)


@pytest.fixture
def submits():
    calls = []

    async def submit(*, channel_id, decision, shot, **kw):
        calls.append({"channel_id": channel_id, "shot": dict(shot), **kw})
        return "local-video-task-1"

    return calls, submit


@pytest.fixture
def gate():
    seen = []

    def lora_gate(kind, model_id, selections, **kw):
        seen.append({"kind": kind, "model_id": model_id, "selections": [dict(s) for s in selections], **kw})
        return None

    return seen, lora_gate


def job(route_log, **over):
    j = {"manifest_id": "m-a", "lora_refs": [], "route_log": route_log}
    j.update(over)
    return j


def _mod():
    from app.services import fl2va_dispatch
    return fl2va_dispatch


def _authz():
    return _mod().GpuAuthorization(granted_by="test-operator")


async def _err(coro):
    with pytest.raises(_mod().Fl2vaDispatchError) as e:
        await coro
    return e.value


def _sel(i):
    return {"lora": _by_id()[i]["name"], "strength_model": 1.0}


async def test_cleared_lora_refs_are_injected_as_workflow_lora_selections(reg, route_log, submits, gate):
    calls, submit = submits
    seen, lora_gate = gate
    out = await _mod()._dispatch_internal(job(route_log, lora_refs=[jref(CLEARED), jref(CLEARED2)]), shot=SHOT, registry=reg,
                                          authorization=_authz(), submit=submit, table=[row("r-a")], lora_gate=lora_gate)
    assert out["task_id"] == "local-video-task-1" and out["channel_id"] == LOCAL_COMFYUI_VIDEO_CHANNEL_ID
    assert len(calls) == 1 and calls[0]["lora_selections"] == [_sel(CLEARED), _sel(CLEARED2)]
    assert out["lora_injected"] == [CLEARED, CLEARED2]
    # the S2 gate saw exactly what gets injected, before submit
    assert seen == [{"kind": "video", "model_id": SHOT["model_id"], "selections": [_sel(CLEARED), _sel(CLEARED2)],
                     "allow_restricted": False, "restricted_ack_ids": None}]


async def test_restricted_lora_with_user_decision_is_injected(reg, route_log, submits, gate):
    calls, submit = submits
    seen, lora_gate = gate
    j = job(route_log, lora_refs=[jref(SWAP)], allow_restricted=True, restricted_ack_ids=[SWAP])
    await _mod()._dispatch_internal(j, shot=SHOT, registry=reg, authorization=_authz(), submit=submit, table=[row("r-a")],
                                    lora_gate=lora_gate)
    assert calls[0]["lora_selections"] == [_sel(SWAP)]
    assert seen[0]["allow_restricted"] is True and seen[0]["restricted_ack_ids"] == [SWAP]


@pytest.mark.parametrize("missing", ["env_unset", "file_absent", "file_empty"])
async def test_restricted_lora_without_decisions_file_is_refused(reg, route_log, submits, gate, monkeypatch, tmp_path, missing):
    calls, submit = submits
    seen, lora_gate = gate
    if missing == "env_unset":
        monkeypatch.delenv(ENV, raising=False)
    elif missing == "file_absent":
        monkeypatch.setenv(ENV, str(tmp_path / "nope.jsonl"))
    else:
        empty = tmp_path / "empty.jsonl"
        empty.write_text("", encoding="utf-8")
        monkeypatch.setenv(ENV, str(empty))
    j = job(route_log, lora_refs=[jref(SWAP)], allow_restricted=True, restricted_ack_ids=[SWAP])
    e = await _err(_mod()._dispatch_internal(j, shot=SHOT, registry=reg, authorization=_authz(), submit=submit,
                                             table=[row("r-a")], lora_gate=lora_gate))
    assert e.stage == "preflight" and e.cause == "LORA_ACK_MISSING"
    assert calls == [] and seen == []


async def test_restricted_lora_without_allow_flag_is_refused(reg, route_log, submits, gate):
    calls, submit = submits
    seen, lora_gate = gate
    e = await _err(_mod()._dispatch_internal(job(route_log, lora_refs=[jref(SWAP)]), shot=SHOT, registry=reg,
                                             authorization=_authz(), submit=submit, table=[row("r-a")], lora_gate=lora_gate))
    assert (e.stage, e.cause) == ("preflight", "LORA_RESTRICTED") and calls == [] and seen == []


async def test_s2_gate_refusal_stops_before_submit(reg, route_log, submits):
    calls, submit = submits

    def blocking_gate(*a, **k):
        return "LORA_COMPATIBILITY_UNVERIFIED: x 未列入 tpl 的相容清單"

    e = await _err(_mod()._dispatch_internal(job(route_log, lora_refs=[jref(CLEARED)]), shot=SHOT, registry=reg,
                                             authorization=_authz(), submit=submit, table=[row("r-a")], lora_gate=blocking_gate))
    assert (e.stage, e.cause) == ("lora_gate", "LORA_COMPATIBILITY_UNVERIFIED") and calls == []


async def test_lora_on_a_channel_without_workflow_injection_is_refused(reg, route_log, submits, gate):
    calls, submit = submits
    seen, lora_gate = gate
    e = await _err(_mod()._dispatch_internal(job(route_log, lora_refs=[jref(CLEARED)]), shot=SHOT, registry=reg,
                                             authorization=_authz(), submit=submit, table=[row("r-a", engine="minimax-h3-fl2va")],
                                             lora_gate=lora_gate))
    assert (e.stage, e.cause) == ("lora_gate", "LORA_CHANNEL_UNSUPPORTED") and calls == [] and seen == []


async def test_no_lora_keeps_baseline_submit_contract(reg, route_log, submits, gate):
    calls, submit = submits
    seen, lora_gate = gate
    out = await _mod()._dispatch_internal(job(route_log), shot=SHOT, registry=reg, authorization=_authz(), submit=submit,
                                          table=[row("r-a", engine="minimax-h3-fl2va")], lora_gate=lora_gate)
    assert "lora_selections" not in calls[0] and seen == [] and out["lora_injected"] == []


async def test_adapter_submit_exposes_selections_to_the_comfyui_provider_only_during_submit():
    seen = {}

    class FakeAdapter:
        def resolve_channel(self, model_id):
            return LOCAL_COMFYUI_VIDEO_CHANNEL_ID

        async def submit_video(self, **kw):
            seen["opts"] = current_generation_options()
            return "t-1"

    submit = _mod().adapter_submit(FakeAdapter())
    sel = [{"lora": "a.safetensors", "strength_model": 1.0}]
    assert await submit(channel_id=LOCAL_COMFYUI_VIDEO_CHANNEL_ID, decision={}, shot=SHOT, lora_selections=sel) == "t-1"
    assert seen["opts"] == {"lora_selections": sel}
    assert current_generation_options() == {}
    assert await submit(channel_id=LOCAL_COMFYUI_VIDEO_CHANNEL_ID, decision={}, shot=SHOT) == "t-1"
    assert seen["opts"] == {}


def test_default_lora_gate_is_the_comfyui_s2_gate():
    from app.services.comfyui.dispatch import lora_dispatch_blocker
    assert _mod()._default_lora_gate() is lora_dispatch_blocker
