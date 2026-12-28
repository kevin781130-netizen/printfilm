"""H3 S3-4: fl2va_generator.preflight() — checkpoint 4. Re-checks policy (1) and manifest registration (2), the job's grant and sha, and keeps the GPU off."""
from __future__ import annotations

import json
import socket
import subprocess
from pathlib import Path

import pytest

from app.printfilm_studio import h3_model_inventory as inv
from app.services import h3_lora_adapter as ad
from app.services.fl2va_generator import Fl2vaPreflightError, preflight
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
    r.register({"manifest_id": "m-mixed", "lora_refs": [mref(CLEARED), mref(SWAP), mref(MYSTIC)]})
    r.register({"manifest_id": "m-clear", "lora_refs": [mref(CLEARED), mref(CLEARED2)]})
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


def job(manifest_id="m-mixed", refs=None, **over):
    j = {"manifest_id": manifest_id, "lora_refs": [jref(CLEARED)] if refs is None else refs}
    j.update(over)
    return j


def code(fn):
    with pytest.raises(Fl2vaPreflightError) as e:
        fn()
    return e.value.code


# ------------------------------------------------------------------ happy paths
def test_unrestricted_job_passes_and_gpu_stays_off_by_default(reg):
    out = preflight(job(), registry=reg)
    assert out["ok"] is True and out["gpu_enabled"] is False and out["requires_restricted_ack"] is False
    assert [r["id"] for r in out["lora_refs"]] == [CLEARED]


def test_restricted_job_with_flag_ack_and_decision_passes(reg):
    out = preflight(job(refs=[jref(SWAP), jref(MYSTIC)], allow_restricted=True, restricted_ack_ids=[SWAP, MYSTIC]), registry=reg)
    assert out["requires_restricted_ack"] is True and out["gpu_enabled"] is False


def test_job_may_use_only_the_unrestricted_part_of_a_mixed_manifest_without_any_grant(reg):
    assert preflight(job(refs=[jref(CLEARED)]), registry=reg)["requires_restricted_ack"] is False


def test_empty_lora_list_is_legal(reg):
    assert preflight(job(refs=[]), registry=reg)["lora_refs"] == []


def test_extra_ack_ids_are_harmless(reg):
    assert preflight(job(refs=[jref(SWAP)], allow_restricted=True, restricted_ack_ids=[SWAP, MYSTIC, "zzz"]), registry=reg)["ok"] is True


# ------------------------------------------------------------------ checkpoint 2: manifest registration
@pytest.mark.parametrize("mid", ["unknown", "", "M-MIXED", " m-mixed"])
def test_unregistered_manifest_is_refused(reg, mid):
    assert code(lambda: preflight(job(manifest_id=mid), registry=reg)) == "MANIFEST_NOT_REGISTERED"


@pytest.mark.parametrize("mid", [None, 1, ["m-mixed"], {"a": 1}])
def test_non_string_manifest_id_is_a_job_error(reg, mid):
    assert code(lambda: preflight(job(manifest_id=mid), registry=reg)) == "PREFLIGHT_JOB_INVALID"


def test_empty_registry_refuses_everything(decisions):
    assert code(lambda: preflight(job(), registry=Fl2vaManifestRegistry())) == "MANIFEST_NOT_REGISTERED"


def test_job_ref_outside_the_manifest_is_refused(reg):
    assert code(lambda: preflight(job(manifest_id="m-clear", refs=[jref(MYSTIC)], allow_restricted=True, restricted_ack_ids=[MYSTIC]), registry=reg)) == "LORA_REF_NOT_IN_MANIFEST"


# ------------------------------------------------------------------ checkpoint 1: policy re-check
def _policy(**changes):
    pol = {s: dict(v) for s, v in ad.H3_LORA_POLICY.items()}
    for lora_id, over in changes.items():
        sha = _by_id()[lora_id]["sha256"]
        pol[sha] = {k: v for k, v in {**pol[sha], **over}.items() if v is not None}
    return pol


def test_policy_rating_drift_after_registration_is_refused(reg):
    pol = _policy(**{CLEARED: {"content_rating": "sensitive", "restricted": True}})
    assert code(lambda: preflight(job(), registry=reg, policy=pol)) == "MANIFEST_RATING_MISMATCH"


def test_policy_that_lost_a_rating_is_refused(reg):
    pol = _policy(**{CLEARED: {"content_rating": None}})
    assert code(lambda: preflight(job(), registry=reg, policy=pol)) == "MANIFEST_RATING_MISMATCH"


def test_policy_that_became_restricted_changes_the_derived_flag_and_is_refused(reg):
    pol = _policy(**{CLEARED: {"restricted": True}})
    assert code(lambda: preflight(job(manifest_id="m-clear"), registry=reg, policy=pol)) == "MANIFEST_RATING_MISMATCH"


def test_invalid_policy_table_is_refused(reg):
    pol = _policy(**{CLEARED: {"restricted": False, "content_rating": "nsfw"}})
    assert code(lambda: preflight(job(), registry=reg, policy=pol)) == "LORA_POLICY_INVALID"


# ------------------------------------------------------------------ job sha
def test_job_sha_that_differs_from_the_policy_inventory_is_refused(reg):
    other = _by_id()[CLEARED2]["sha256"]
    assert code(lambda: preflight(job(refs=[jref(CLEARED, sha256=other)]), registry=reg)) == "LORA_SHA_MISMATCH"
    assert code(lambda: preflight(job(refs=[jref(CLEARED, sha256="0" * 64)]), registry=reg)) == "LORA_SHA_MISMATCH"


def test_job_sha_is_normalised_but_malformed_ones_are_refused(reg):
    sha = _by_id()[CLEARED]["sha256"]
    assert preflight(job(refs=[jref(CLEARED, sha256=f" {sha.upper()}\n")]), registry=reg)["lora_refs"][0]["sha256"] == sha
    for bad in ["0" * 63, "g" * 64, "", None, 5]:
        assert code(lambda: preflight(job(refs=[jref(CLEARED, sha256=bad)]), registry=reg)) == "LORA_SHA256_INVALID"


def test_sha_mismatch_blocks_even_a_fully_granted_restricted_job(reg):
    bad = [jref(MYSTIC, sha256=_by_id()[SWAP]["sha256"])]
    assert code(lambda: preflight(job(refs=bad, allow_restricted=True, restricted_ack_ids=[MYSTIC]), registry=reg)) == "LORA_SHA_MISMATCH"


# ------------------------------------------------------------------ job grant
def test_restricted_without_the_flag_is_refused(reg):
    for extra in ({}, {"allow_restricted": False, "restricted_ack_ids": [MYSTIC]}):
        assert code(lambda: preflight(job(refs=[jref(MYSTIC)], **extra), registry=reg)) == "LORA_RESTRICTED"


@pytest.mark.parametrize("flag", [1, 0, "true", None, [], 1.0])
def test_non_bool_flag_is_refused(reg, flag):
    assert code(lambda: preflight(job(refs=[jref(MYSTIC)], allow_restricted=flag, restricted_ack_ids=[MYSTIC]), registry=reg)) == "LORA_ALLOW_RESTRICTED_INVALID"


@pytest.mark.parametrize("acks", [None, [], [SWAP], ["h3s1-999"], MYSTIC, [MYSTIC, 1], [None], {MYSTIC: True}, (MYSTIC,)])
def test_ack_must_cover_every_restricted_id(reg, acks):
    kw = {"allow_restricted": True}
    if acks is not None:
        kw["restricted_ack_ids"] = acks
    assert code(lambda: preflight(job(refs=[jref(MYSTIC)], **kw), registry=reg)) == "LORA_ACK_MISSING"


def test_one_uncovered_restricted_id_blocks_the_whole_job(reg):
    assert code(lambda: preflight(job(refs=[jref(SWAP), jref(MYSTIC)], allow_restricted=True, restricted_ack_ids=[SWAP]), registry=reg)) == "LORA_ACK_MISSING"


def _rewrite(path, mutate):
    rows = [json.loads(x) for x in path.read_bytes().decode().splitlines() if x.strip()]
    path.write_bytes(("\r\n".join(json.dumps(r) for r in mutate(rows)) + "\r\n").encode())


@pytest.mark.parametrize("what", ["deleted", "sha", "confirmer", "rating"])
def test_decision_record_that_vanished_or_drifted_after_registration_blocks_the_ack(reg, decisions, what):
    def mutate(rows):
        out = []
        for r in rows:
            if r["id"] == MYSTIC:
                if what == "deleted":
                    continue
                r[{"sha": "sha256", "confirmer": "confirmer", "rating": "content_rating"}[what]] = {"sha": "0" * 64, "confirmer": "bot", "rating": "general"}[what]
            out.append(r)
        return out
    _rewrite(decisions, mutate)
    assert code(lambda: preflight(job(refs=[jref(MYSTIC)], allow_restricted=True, restricted_ack_ids=[MYSTIC]), registry=reg)) == "LORA_ACK_MISSING"


def test_decision_file_path_can_be_injected(reg, decisions, monkeypatch):
    monkeypatch.delenv(ENV, raising=False)
    assert code(lambda: preflight(job(refs=[jref(MYSTIC)], allow_restricted=True, restricted_ack_ids=[MYSTIC]), registry=reg)) == "LORA_ACK_MISSING"
    assert preflight(job(refs=[jref(MYSTIC)], allow_restricted=True, restricted_ack_ids=[MYSTIC]), registry=reg, decisions_path=decisions)["ok"] is True


# ------------------------------------------------------------------ job structure
@pytest.mark.parametrize("bad", [None, "x", [], 1, {}, {"manifest_id": "m-mixed"}, {"lora_refs": []}, {"manifest_id": "m-mixed", "lora_refs": "x"},
                                 {"manifest_id": "m-mixed", "lora_refs": [], "extra": 1}, {"manifest_id": "m-mixed", "lora_refs": ["h3s1-009"]},
                                 {"manifest_id": "m-mixed", "lora_refs": [{"id": "h3s1-009"}]},
                                 {"manifest_id": "m-mixed", "lora_refs": [{"id": "h3s1-009", "sha256": "x", "content_rating": "general"}]}])
def test_malformed_jobs_are_refused(reg, bad):
    with pytest.raises(Fl2vaPreflightError):
        preflight(bad, registry=reg)


def test_nine_refs_and_duplicates_are_refused(reg, decisions):
    big = Fl2vaManifestRegistry()
    ids = list(DECIDED)[:8] + [CLEARED]
    big.register({"manifest_id": "big", "lora_refs": [mref(i) for i in ids[:8]]})
    assert code(lambda: preflight(job("big", [jref(i) for i in ids]), registry=big)) == "LORA_TOO_MANY"
    assert code(lambda: preflight(job(refs=[jref(CLEARED), jref(CLEARED)]), registry=reg)) == "LORA_DUPLICATE"


def test_registry_must_be_a_registry(reg):
    with pytest.raises(Fl2vaPreflightError):
        preflight(job(), registry=None)


# ------------------------------------------------------------------ P2-1: gpu_enabled invariant
@pytest.fixture
def route_log(tmp_path):
    p = tmp_path / "route.log"
    p.write_text("route decision logged\n", encoding="utf-8")
    return p


def test_gpu_enabled_needs_registration_route_log_and_the_user_flag(reg, route_log, tmp_path):
    base = dict(registry=reg)
    assert preflight(job(gpu_authorized=True, route_log=str(route_log)), **base)["gpu_enabled"] is True
    assert preflight(job(gpu_authorized=True), **base)["gpu_enabled"] is False                              # no route log
    assert preflight(job(gpu_authorized=False, route_log=str(route_log)), **base)["gpu_enabled"] is False  # no user authorisation
    assert preflight(job(route_log=str(route_log)), **base)["gpu_enabled"] is False                        # flag absent
    assert preflight(job(gpu_authorized=True, route_log=str(tmp_path / "missing.log")), **base)["gpu_enabled"] is False
    assert preflight(job(gpu_authorized=True, route_log=str(tmp_path)), **base)["gpu_enabled"] is False    # a directory is not a log


@pytest.mark.parametrize("flag", [1, "true", None, "yes", [True]])
def test_gpu_authorisation_flag_must_be_a_real_bool(reg, route_log, flag):
    assert code(lambda: preflight(job(gpu_authorized=flag, route_log=str(route_log)), registry=reg)) == "PREFLIGHT_JOB_INVALID"


@pytest.mark.parametrize("log", [1, ["x"], {"a": 1}, True])
def test_route_log_must_be_a_path_string(reg, log):
    assert code(lambda: preflight(job(gpu_authorized=True, route_log=log), registry=reg)) == "PREFLIGHT_JOB_INVALID"


def test_gpu_is_never_enabled_when_any_check_fails(reg, route_log):
    for bad in (job(manifest_id="nope", gpu_authorized=True, route_log=str(route_log)),
                job(refs=[jref(MYSTIC)], gpu_authorized=True, route_log=str(route_log)),
                job(refs=[jref(CLEARED, sha256="0" * 64)], gpu_authorized=True, route_log=str(route_log))):
        with pytest.raises(Fl2vaPreflightError):
            preflight(bad, registry=reg)


def test_preflight_makes_zero_gpu_or_process_calls_across_every_outcome(reg, route_log, gpu_spy):
    jobs = [job(), job(gpu_authorized=True, route_log=str(route_log)), job(manifest_id="nope"), job(refs=[jref(MYSTIC)]),
            job(refs=[jref(CLEARED, sha256="0" * 64)]),
            job(refs=[jref(MYSTIC)], allow_restricted=True, restricted_ack_ids=[MYSTIC], gpu_authorized=True, route_log=str(route_log))]
    for j in jobs:
        try:
            preflight(j, registry=reg)
        except Fl2vaPreflightError:
            pass
    assert gpu_spy == []


# ------------------------------------------------------------------ purity and scope
def test_preflight_does_not_mutate_inputs_registry_or_decision_file(reg, decisions, route_log):
    j = job(refs=[jref(MYSTIC)], allow_restricted=True, restricted_ack_ids=[MYSTIC], gpu_authorized=True, route_log=str(route_log))
    snapshot, entries, raw = json.dumps(j, sort_keys=True), reg.entries(), decisions.read_bytes()
    out = preflight(j, registry=reg)
    out["lora_refs"][0]["id"] = "changed"
    assert json.dumps(j, sort_keys=True) == snapshot and reg.entries() == entries and decisions.read_bytes() == raw


@pytest.mark.skipif(
    not (Path(__file__).resolve().parents[2] / ".git").exists(),
    reason="dispatch history comparison requires Git metadata",
)
def test_dispatch_py_is_unchanged_from_the_s3_3_base():
    root = Path(__file__).resolve().parents[2]
    assert subprocess.run(["git", "diff", "--quiet", "60c0a92", "HEAD", "--", "backend/app/services/comfyui/dispatch.py"], cwd=root).returncode == 0
