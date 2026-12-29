"""H3 S3-5: auto route selection over a MOCK cost/availability table. Every number is ESTIMATED; preflight stays the gate; zero GPU."""
from __future__ import annotations

import copy
import json
import socket
import subprocess
from pathlib import Path

import pytest

from app.printfilm_studio import h3_model_inventory as inv
from app.services import fl2va_auto_route as route_mod
from app.services.fl2va_auto_route import MOCK_ROUTE_TABLE, Fl2vaRouteError, select_route
from app.services.fl2va_manifest import Fl2vaManifestRegistry

ENV = "FILMPRINT_H3_RATING_DECISIONS"
CLEARED, CLEARED2, SWAP, MYSTIC = "h3s1-009", "h3s1-060", "h3s1-008", "h3s1-063"
DECIDED = {"h3s1-008": "general", "h3s1-057": "general", "h3s1-058": "sensitive", "h3s1-059": "sensitive", "h3s1-061": "general",
           "h3s1-062": "general", "h3s1-063": "nsfw", "h3s1-064": "nsfw", "h3s1-065": "nsfw", "h3s1-066": "general", "h3s1-067": "general"}


def _by_id():
    return {e["id"]: e for e in inv.load_h3_inventory()["entries"]}


def mref(i):
    return {"id": i, "sha256": _by_id()[i]["sha256"], "content_rating": DECIDED.get(i, "general")}


def jref(i, **over):
    r = {"id": i, "sha256": _by_id()[i]["sha256"]}
    r.update(over)
    return r


def row(route_id, engine="minimax-h3-fl2va", manifest_id="m-a", cost=1.0, available=True, **over):
    r = {"route_id": route_id, "engine": engine, "manifest_id": manifest_id, "est_cost": cost, "est_available": available,
         "basis": "ESTIMATED", "source": "MOCK"}
    r.update(over)
    return r


@pytest.fixture
def decisions(tmp_path, monkeypatch):
    rows = [{"id": i, "sha256": _by_id()[i]["sha256"], "content_rating": r, "decided_at": "2026-12-28T00:41:47Z", "confirmer": "user",
             "rating_source": "operator_review", "rating_decision_id": f"card-direct:{i}"} for i, r in DECIDED.items()]
    p = tmp_path / "decisions.jsonl"
    p.write_bytes(("\r\n".join(json.dumps(r) for r in rows) + "\r\n").encode())
    monkeypatch.setenv(ENV, str(p))
    return p


@pytest.fixture
def reg(decisions):
    r = Fl2vaManifestRegistry()
    for mid in ("m-a", "m-b", "m-c"):
        r.register({"manifest_id": mid, "lora_refs": [mref(CLEARED), mref(CLEARED2), mref(SWAP)]})
    return r


@pytest.fixture
def gpu_spy(monkeypatch):
    calls = []

    def boom(name):
        def f(*a, **k):
            calls.append(name)
            raise AssertionError(f"GPU/process call attempted: {name}")
        return f
    monkeypatch.setattr(subprocess, "Popen", boom("Popen"))
    monkeypatch.setattr(subprocess, "run", boom("run"))
    monkeypatch.setattr("os.system", boom("system"))
    monkeypatch.setattr(socket, "create_connection", boom("connect"))
    return calls


def req(refs=None, **over):
    r = {"lora_refs": [jref(CLEARED)] if refs is None else refs}
    r.update(over)
    return r


def code(fn):
    with pytest.raises(Fl2vaRouteError) as e:
        fn()
    return e.value


# ------------------------------------------------------------------ selection
def test_cheapest_available_registered_route_wins(reg):
    table = [row("r1", cost=5.0), row("r2", cost=2.0, manifest_id="m-b"), row("r3", cost=3.0, manifest_id="m-c")]
    out = select_route(req(), table=table, registry=reg)
    assert out["selected"] == "r2" and out["manifest_id"] == "m-b" and out["est_cost"] == 2.0


def test_equal_cost_ties_break_by_route_id_deterministically(reg):
    table = [row("r-b", cost=1.0, manifest_id="m-b"), row("r-a", cost=1.0, manifest_id="m-a")]
    assert select_route(req(), table=table, registry=reg)["selected"] == "r-a"
    assert select_route(req(), table=list(reversed(table)), registry=reg)["selected"] == "r-a"


def test_zero_cost_is_a_legal_estimate(reg):
    assert select_route(req(), table=[row("r1", cost=0)], registry=reg)["est_cost"] == 0


def test_unavailable_routes_are_skipped(reg):
    table = [row("cheap", cost=1.0, available=False), row("dear", cost=9.0, manifest_id="m-b")]
    out = select_route(req(), table=table, registry=reg)
    assert out["selected"] == "dear" and ("cheap", "ESTIMATED_UNAVAILABLE") in [tuple(x) for x in out["rejected"]]


def test_unregistered_manifest_is_never_selected(reg):
    table = [row("cheap", cost=1.0, manifest_id="m-unregistered"), row("dear", cost=9.0)]
    out = select_route(req(), table=table, registry=reg)
    assert out["selected"] == "dear" and ("cheap", "MANIFEST_NOT_REGISTERED") in [tuple(x) for x in out["rejected"]]


def test_unknown_engine_is_rejected_not_selected(reg):
    table = [row("cheap", engine="cloud-mystery", cost=1.0), row("dear", cost=9.0)]
    out = select_route(req(), table=table, registry=reg)
    assert out["selected"] == "dear" and ("cheap", "ENGINE_UNKNOWN") in [tuple(x) for x in out["rejected"]]


def test_all_candidates_rejected_is_an_error_not_a_default(reg):
    e = code(lambda: select_route(req(), table=[row("a", available=False), row("b", engine="x", manifest_id="m-b")], registry=reg))
    assert e.code == "NO_ELIGIBLE_ROUTE" and {r for _, r in e.rejected} == {"ESTIMATED_UNAVAILABLE", "ENGINE_UNKNOWN"}


# ------------------------------------------------------------------ ESTIMATED markers
def test_result_marks_everything_estimated_and_mock(reg):
    out = select_route(req(), table=[row("r1")], registry=reg)
    assert out["estimated"] is True and out["basis"] == "ESTIMATED" and out["data_source"] == "MOCK"
    assert "STEP Chief" in out["backlog"] and "GPU" in out["backlog"]


def test_default_mock_table_is_valid_and_fully_estimated():
    assert len(MOCK_ROUTE_TABLE) >= 2
    for r in MOCK_ROUTE_TABLE:
        assert r["basis"] == "ESTIMATED" and r["source"] == "MOCK"


def test_default_table_is_manifest_driven_and_fails_closed_without_engine_manifests(decisions):
    # H3 S3b-2: the production default no longer falls back to MOCK_ROUTE_TABLE. Registering the
    # mock fixture ids (not engine manifests) must yield ROUTE_TABLE_EMPTY, not a mock selection.
    r = Fl2vaManifestRegistry()
    for item in MOCK_ROUTE_TABLE:
        if item["manifest_id"] not in r.entries():
            r.register({"manifest_id": item["manifest_id"], "lora_refs": [mref(CLEARED)]})
    e = code(lambda: select_route(req(), registry=r))
    assert e.code == "ROUTE_TABLE_EMPTY"


# ------------------------------------------------------------------ preflight / grading stays fail-closed
def test_restricted_lora_without_ack_selects_nothing(reg):
    e = code(lambda: select_route(req([jref(SWAP)]), table=[row("r1"), row("r2", manifest_id="m-b")], registry=reg))
    assert e.code == "NO_ELIGIBLE_ROUTE" and {r for _, r in e.rejected} == {"LORA_RESTRICTED"}


def test_restricted_lora_with_flag_but_no_ack_selects_nothing(reg):
    e = code(lambda: select_route(req([jref(SWAP)], allow_restricted=True), table=[row("r1")], registry=reg))
    assert {r for _, r in e.rejected} == {"LORA_ACK_MISSING"}


def test_restricted_lora_with_flag_ack_and_decision_is_routable(reg):
    out = select_route(req([jref(SWAP)], allow_restricted=True, restricted_ack_ids=[SWAP]), table=[row("r1")], registry=reg)
    assert out["selected"] == "r1" and out["preflight"]["requires_restricted_ack"] is True


def test_wrong_sha_selects_nothing(reg):
    bad = [jref(CLEARED, sha256=_by_id()[CLEARED2]["sha256"])]
    e = code(lambda: select_route(req(bad), table=[row("r1")], registry=reg))
    assert {r for _, r in e.rejected} == {"LORA_SHA_MISMATCH"}


def test_lora_outside_the_candidate_manifest_selects_nothing(reg):
    e = code(lambda: select_route(req([jref(MYSTIC)], allow_restricted=True, restricted_ack_ids=[MYSTIC]), table=[row("r1")], registry=reg))
    assert {r for _, r in e.rejected} == {"LORA_REF_NOT_IN_MANIFEST"}


def test_cheapest_route_is_not_chosen_when_it_fails_preflight(reg):
    r2 = Fl2vaManifestRegistry()
    r2.register({"manifest_id": "m-only-unrestricted", "lora_refs": [mref(CLEARED)]})
    r2.register({"manifest_id": "m-full", "lora_refs": [mref(CLEARED), mref(SWAP)]})
    table = [row("cheap", manifest_id="m-only-unrestricted", cost=1.0), row("dear", manifest_id="m-full", cost=9.0)]
    out = select_route(req([jref(CLEARED), jref(SWAP)], allow_restricted=True, restricted_ack_ids=[SWAP]), table=table, registry=r2)
    assert out["selected"] == "dear" and ("cheap", "LORA_REF_NOT_IN_MANIFEST") in [tuple(x) for x in out["rejected"]]


def test_preflight_is_what_gates_each_candidate(reg, monkeypatch):
    seen = []
    real = route_mod.preflight
    monkeypatch.setattr(route_mod, "preflight", lambda job, **kw: (seen.append(job["manifest_id"]), real(job, **kw))[1])
    select_route(req(), table=[row("r1"), row("r2", manifest_id="m-b"), row("r3", available=False, manifest_id="m-c")], registry=reg)
    assert sorted(seen) == ["m-a", "m-b"]                       # the unavailable candidate is never even considered


# ------------------------------------------------------------------ table / request validation
@pytest.mark.parametrize("bad", [None, [], (), {}, "x", 5])
def test_empty_or_non_list_table_is_refused(reg, bad):
    assert code(lambda: select_route(req(), table=bad, registry=reg)).code == "ROUTE_TABLE_EMPTY"


@pytest.mark.parametrize("mutate", [
    lambda r: r.pop("est_cost"), lambda r: r.pop("basis"), lambda r: r.pop("source"), lambda r: r.update(extra=1),
    lambda r: r.update(basis="MEASURED"), lambda r: r.update(basis="estimated"), lambda r: r.update(source="PROD"),
    lambda r: r.update(est_cost=True), lambda r: r.update(est_cost="1"), lambda r: r.update(est_cost=-1),
    lambda r: r.update(est_cost=float("nan")), lambda r: r.update(est_cost=float("inf")),
    lambda r: r.update(est_available=1), lambda r: r.update(est_available=None),
    lambda r: r.update(route_id=""), lambda r: r.update(route_id=3), lambda r: r.update(manifest_id=None), lambda r: r.update(engine=7),
])
def test_malformed_rows_invalidate_the_whole_table(reg, mutate):
    bad = row("bad")
    mutate(bad)
    assert code(lambda: select_route(req(), table=[row("ok"), bad], registry=reg)).code == "ROUTE_TABLE_INVALID"


def test_non_dict_row_and_duplicate_route_id_invalidate_the_table(reg):
    assert code(lambda: select_route(req(), table=[row("a"), "x"], registry=reg)).code == "ROUTE_TABLE_INVALID"
    assert code(lambda: select_route(req(), table=[row("a"), row("a", manifest_id="m-b")], registry=reg)).code == "ROUTE_TABLE_INVALID"


@pytest.mark.parametrize("bad", [None, "x", [], {}, {"lora_refs": "x"}, {"lora_refs": [], "gpu_authorized": True},
                                 {"lora_refs": [], "route_log": "x"}, {"lora_refs": [], "manifest_id": "m-a"}, {"lora_refs": [], "extra": 1}])
def test_request_may_not_carry_gpu_or_manifest_fields(reg, bad):
    assert code(lambda: select_route(bad, table=[row("r1")], registry=reg)).code == "ROUTE_REQUEST_INVALID"


def test_registry_is_required(reg):
    assert code(lambda: select_route(req(), table=[row("r1")], registry=None)).code == "ROUTE_REGISTRY_INVALID"


# ------------------------------------------------------------------ zero GPU, purity, scope
def test_routing_makes_zero_gpu_or_process_calls(reg, gpu_spy):
    for table, request in [([row("r1")], req()), ([row("r1", available=False)], req()), ([row("r1", engine="x")], req()),
                           ([row("r1")], req([jref(SWAP)])), ([row("r1")], req([jref(SWAP)], allow_restricted=True, restricted_ack_ids=[SWAP]))]:
        try:
            select_route(request, table=table, registry=reg)
        except Fl2vaRouteError:
            pass
    assert gpu_spy == []


def test_gpu_is_never_enabled_by_routing(reg):
    assert select_route(req(), table=[row("r1")], registry=reg)["preflight"]["gpu_enabled"] is False


def test_inputs_and_registry_are_not_mutated_and_results_are_copies(reg):
    table, request = [row("r1"), row("r2", manifest_id="m-b")], req()
    snap = json.dumps([table, request], sort_keys=True)
    entries = reg.entries()
    out = select_route(request, table=table, registry=reg)
    out["preflight"]["lora_refs"][0]["id"] = "changed"
    out["rejected"].append(("x", "y"))
    assert json.dumps([table, request], sort_keys=True) == snap and reg.entries() == entries
    assert copy.deepcopy(MOCK_ROUTE_TABLE) == MOCK_ROUTE_TABLE


@pytest.mark.skipif(
    not (Path(__file__).resolve().parents[2] / ".git").exists(),
    reason="dispatch history comparison requires Git metadata",
)
def test_dispatch_py_is_unchanged_from_the_s3_4_base():
    root = Path(__file__).resolve().parents[2]
    assert subprocess.run(["git", "diff", "--quiet", "da74b35", "HEAD", "--", "backend/app/services/comfyui/dispatch.py"], cwd=root).returncode == 0


# ------------------------------------------------------------------ error MESSAGE text (not only the code)
def test_error_messages_are_pinned_not_just_codes(reg):
    msg = lambda fn: str(code(fn))   # noqa: E731
    assert msg(lambda: select_route(req(), table=[], registry=reg)) == "ROUTE_TABLE_EMPTY: the route table must be a non-empty list"
    assert msg(lambda: select_route(req(), table=[row("a"), "x"], registry=reg)) == (
        "ROUTE_TABLE_INVALID: each row must be exactly " + ", ".join(sorted(route_mod._ROW_KEYS)))
    # W3752: the row-value message now covers manifest-driven rows (null cost, MANIFEST source).
    assert msg(lambda: select_route(req(), table=[row("a", basis="MEASURED")], registry=reg)) == (
        "ROUTE_TABLE_INVALID: row values must be ESTIMATED basis, finite non-negative or null cost, bool availability, MOCK/MANIFEST source")
    assert msg(lambda: select_route(req(), table=[row("a"), row("a", manifest_id="m-b")], registry=reg)) == (
        "ROUTE_TABLE_INVALID: duplicate route_id 'a'")
    assert msg(lambda: select_route(req(), table=[row("r1")], registry=None)) == (
        "ROUTE_REGISTRY_INVALID: a Fl2vaManifestRegistry is required")
    assert msg(lambda: select_route(None, table=[row("r1")], registry=reg)) == (
        "ROUTE_REQUEST_INVALID: request must be {lora_refs[, allow_restricted, restricted_ack_ids]}")
    assert msg(lambda: select_route(req(), table=[row("r1", available=False)], registry=reg)) == (
        "NO_ELIGIBLE_ROUTE: no route passed the estimated-availability and preflight checks")


def test_duplicate_route_id_message_names_the_offending_id(reg):
    e = code(lambda: select_route(req(), table=[row("x1"), row("zz-9"), row("zz-9", manifest_id="m-b")], registry=reg))
    assert e.code == "ROUTE_TABLE_INVALID" and "duplicate route_id 'zz-9'" in str(e) and "x1" not in str(e)
