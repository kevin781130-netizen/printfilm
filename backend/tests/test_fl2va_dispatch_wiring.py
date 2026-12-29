"""Launch cut 2: FL2VA dispatch caller chain.

_dispatch_internal(job) -> preflight (fail-closed) -> route decision via fl2va_auto_route.select_route
-> engine -> local video channel -> existing ArkGateway local-video submit path.
Every failure stops before submit; nothing downgrades to a default route. LoRA injection is covered in test_fl2va_lora_inject.py;
no PointFlux, no real GPU.
"""
from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from app.printfilm_studio import h3_model_inventory as inv
from app.services.engine_channels import LOCAL_COMFYUI_VIDEO_CHANNEL_ID, LOCAL_VIDEO_CHANNEL_ID
from app.services.fl2va_manifest import Fl2vaManifestRegistry

APP = Path(__file__).resolve().parents[1] / "app"
ENV = "FILMPRINT_H3_RATING_DECISIONS"
CLEARED, CLEARED2, SWAP = "h3s1-009", "h3s1-060", "h3s1-008"
SHOT = {"prompt": "rainy alley, courier turns", "duration": 5, "resolution": "480p", "aspect_ratio": "9:16", "model_id": "local-video-model"}


def _by_id():
    return {e["id"]: e for e in inv.load_h3_inventory()["entries"]}


def mref(i, rating="general"):
    return {"id": i, "sha256": _by_id()[i]["sha256"], "content_rating": rating}


def jref(i):
    return {"id": i, "sha256": _by_id()[i]["sha256"]}


def row(route_id, engine="minimax-h3-fl2va", manifest_id="m-a", cost=1.0, available=True):
    return {"route_id": route_id, "engine": engine, "manifest_id": manifest_id, "est_cost": cost, "est_available": available,
            "basis": "ESTIMATED", "source": "MOCK"}


@pytest.fixture
def decisions(tmp_path, monkeypatch):
    p = tmp_path / "decisions.jsonl"
    rec = {"id": SWAP, "sha256": _by_id()[SWAP]["sha256"], "content_rating": "general", "decided_at": "2026-12-28T00:41:47Z",
           "confirmer": "user", "rating_source": "operator_review", "rating_decision_id": f"card-direct:{SWAP}"}
    p.write_text(json.dumps(rec) + "\n", encoding="utf-8")
    monkeypatch.setenv(ENV, str(p))
    return p


@pytest.fixture
def reg(decisions):
    r = Fl2vaManifestRegistry()
    r.register({"manifest_id": "m-a", "lora_refs": [mref(CLEARED), mref(CLEARED2), mref(SWAP)]})
    r.register({"manifest_id": "m-b", "lora_refs": [mref(CLEARED)]})
    return r


@pytest.fixture
def route_log(tmp_path):
    p = tmp_path / "route.log"
    p.write_text("route log\n", encoding="utf-8")
    return str(p)


@pytest.fixture
def submits():
    calls = []

    async def submit(*, channel_id, decision, shot):
        calls.append({"channel_id": channel_id, "decision": decision, "shot": dict(shot)})
        return "local-video-task-1"

    return calls, submit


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
    mod = _mod()
    with pytest.raises(mod.Fl2vaDispatchError) as e:
        await coro
    return e.value


# ------------------------------------------------------------------ red evidence: a consumer must exist
def _importers(module: str) -> set[str]:
    hits = set()
    for path in APP.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module] + [f"{node.module}.{a.name}" for a in node.names]
            elif isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            if module in names:
                hits.add(path.relative_to(APP).as_posix())
    return hits


def test_auto_route_has_a_dispatch_consumer():
    assert "services/fl2va_dispatch.py" in _importers("app.services.fl2va_auto_route")


def test_dispatch_consumer_also_calls_preflight_directly():
    assert "services/fl2va_dispatch.py" in _importers("app.services.fl2va_generator")


# ------------------------------------------------------------------ happy path
async def test_dispatch_runs_preflight_then_route_then_local_video_submit(reg, route_log, submits):
    calls, submit = submits
    out = await _mod()._dispatch_internal(job(route_log), shot=SHOT, registry=reg, authorization=_authz(), submit=submit,
                                      table=[row("r-a", cost=2.0), row("r-other", manifest_id="m-b", cost=0.5)])
    assert out["task_id"] == "local-video-task-1"
    assert out["channel_id"] == LOCAL_VIDEO_CHANNEL_ID and out["route_id"] == "r-a" and out["manifest_id"] == "m-a"
    assert out["estimated"] is True and out["basis"] == "ESTIMATED" and out["data_source"] == "MOCK"
    assert len(calls) == 1 and calls[0]["channel_id"] == LOCAL_VIDEO_CHANNEL_ID and calls[0]["shot"] == SHOT
    assert calls[0]["decision"]["selected"] == "r-a"          # the cheaper m-b route is not this job's manifest


async def test_ref2va_comfyui_engine_maps_to_the_comfyui_video_channel(reg, route_log, submits):
    calls, submit = submits
    out = await _mod()._dispatch_internal(job(route_log), shot=SHOT, registry=reg, authorization=_authz(), submit=submit,
                                      table=[row("r-c", engine="minimax-h3-ref2va-comfyui")])
    assert out["channel_id"] == LOCAL_COMFYUI_VIDEO_CHANNEL_ID and calls[0]["channel_id"] == LOCAL_COMFYUI_VIDEO_CHANNEL_ID


# ------------------------------------------------------------------ fail-closed: nothing reaches submit
@pytest.mark.parametrize("over, stage, cause", [
    ({"manifest_id": "nope"}, "preflight", "MANIFEST_NOT_REGISTERED"),
    ({"lora_refs": [{"id": CLEARED, "sha256": "0" * 64}]}, "preflight", "LORA_SHA_MISMATCH"),
    ({"allow_restricted": 1}, "preflight", "LORA_ALLOW_RESTRICTED_INVALID"),
    ({"gpu_authorized": "true"}, "request", "JOB_SELF_AUTHORIZATION"),
    ({"gpu_authorized": True}, "request", "JOB_SELF_AUTHORIZATION"),
])
async def test_preflight_failure_stops_before_routing_and_submit(reg, route_log, submits, monkeypatch, over, stage, cause):
    calls, submit = submits
    mod = _mod()
    routed = []
    monkeypatch.setattr(mod, "select_route", lambda *a, **k: routed.append(1))
    e = await _err(mod._dispatch_internal(job(route_log, **over), shot=SHOT, registry=reg, authorization=_authz(), submit=submit, table=[row("r-a")]))
    assert (e.code, e.stage, e.cause) == ("DISPATCH_REFUSED", stage, cause)
    assert calls == [] and routed == []


async def test_restricted_lora_without_grant_is_refused_by_preflight(reg, route_log, submits):
    calls, submit = submits
    e = await _err(_mod()._dispatch_internal(job(route_log, lora_refs=[jref(SWAP)]), shot=SHOT, registry=reg, authorization=_authz(), submit=submit,
                                         table=[row("r-a")]))
    assert (e.stage, e.cause) == ("preflight", "LORA_RESTRICTED") and calls == []


@pytest.mark.parametrize("authz", [None, True, {"granted_by": "x"}, "yes", "AUTHZ"])
async def test_gpu_not_enabled_without_a_caller_authorization_object(reg, route_log, submits, authz):
    calls, submit = submits
    mod = _mod()
    a = mod.GpuAuthorization(granted_by="  ") if authz == "AUTHZ" else authz
    e = await _err(mod._dispatch_internal(job(route_log), shot=SHOT, registry=reg, authorization=a, submit=submit,
                                          table=[row("r-a")]))
    assert (e.stage, e.cause) == ("preflight", "GPU_NOT_ENABLED") and calls == []


async def test_route_log_missing_from_job_refuses_dispatch(reg, route_log, submits):
    calls, submit = submits
    j = job(route_log)
    j.pop("route_log")
    e = await _err(_mod()._dispatch_internal(j, shot=SHOT, registry=reg, authorization=_authz(), submit=submit, table=[row("r-a")]))
    assert (e.stage, e.cause) == ("preflight", "GPU_NOT_ENABLED") and calls == []


async def test_missing_route_log_file_refuses_dispatch(reg, route_log, submits):
    calls, submit = submits
    e = await _err(_mod()._dispatch_internal(job(route_log + ".missing"), shot=SHOT, registry=reg, authorization=_authz(), submit=submit, table=[row("r-a")]))
    assert (e.stage, e.cause) == ("preflight", "GPU_NOT_ENABLED") and calls == []


@pytest.mark.parametrize("table, cause", [
    ([row("r-a", available=False)], "NO_ELIGIBLE_ROUTE"),
    ([row("r-a", engine="mystery-engine")], "NO_ELIGIBLE_ROUTE"),
    ([row("r-other", manifest_id="m-b")], "ROUTE_TABLE_EMPTY"),        # no route serves this job's manifest: never borrow another
    ([row("r-a", cost=float("nan"))], "ROUTE_TABLE_INVALID"),
])
async def test_route_failure_never_downgrades_and_never_submits(reg, route_log, submits, table, cause):
    calls, submit = submits
    e = await _err(_mod()._dispatch_internal(job(route_log), shot=SHOT, registry=reg, authorization=_authz(), submit=submit, table=table))
    assert (e.code, e.stage, e.cause) == ("DISPATCH_REFUSED", "route", cause) and calls == []


@pytest.mark.parametrize("mapping", [{}, {"minimax-h3-fl2va": "ark-cloud"}, {"minimax-h3-fl2va": None}])
async def test_engine_without_a_local_video_channel_is_refused(reg, route_log, submits, monkeypatch, mapping):
    calls, submit = submits
    mod = _mod()
    monkeypatch.setattr(mod, "ENGINE_CHANNELS", mapping)
    e = await _err(mod._dispatch_internal(job(route_log), shot=SHOT, registry=reg, authorization=_authz(), submit=submit, table=[row("r-a")]))
    assert (e.stage, e.cause) == ("route", "CHANNEL_UNSUPPORTED") and calls == []


async def test_default_route_table_is_manifest_driven_and_refuses_without_registered_manifests(reg, route_log, submits):
    # H3 S3b-2: default = manifest-driven rows; an empty registry fails closed (ROUTE_TABLE_EMPTY),
    # no silent mock fallback. Assertions below stay generic: route-stage refusal, nothing submitted.
    calls, submit = submits
    e = await _err(_mod()._dispatch_internal(job(route_log), shot=SHOT, registry=reg, authorization=_authz(), submit=submit))
    assert e.stage == "route" and calls == []


async def test_lora_refs_on_a_channel_without_workflow_lora_anchor_are_refused(reg, route_log, submits):
    # W3894: LoRA injection is wired for the local ComfyUI video workflow only; the plain local-video engine refuses.
    calls, submit = submits
    e = await _err(_mod()._dispatch_internal(job(route_log, lora_refs=[jref(CLEARED)]), shot=SHOT, registry=reg, authorization=_authz(), submit=submit,
                                         table=[row("r-a")]))
    assert (e.stage, e.cause) == ("lora_gate", "LORA_CHANNEL_UNSUPPORTED") and calls == []


@pytest.mark.parametrize("bad", [
    None, {}, {**SHOT, "prompt": "  "}, {**SHOT, "duration": 0}, {**SHOT, "duration": True}, {**SHOT, "duration": 16},
    {**SHOT, "extra": 1}, {k: v for k, v in SHOT.items() if k != "model_id"},
])
async def test_bad_shot_is_refused_before_anything_runs(reg, route_log, submits, bad):
    calls, submit = submits
    e = await _err(_mod()._dispatch_internal(job(route_log), shot=bad, registry=reg, authorization=_authz(), submit=submit, table=[row("r-a")]))
    assert (e.stage, e.cause) == ("request", "SHOT_INVALID") and calls == []


async def test_unknown_submit_exception_is_unconfirmed_not_retry_safe(reg, route_log):
    boom = RuntimeError("engine down")

    async def submit(**_):
        raise boom
    e = await _err(_mod()._dispatch_internal(job(route_log), shot=SHOT, registry=reg, authorization=_authz(), submit=submit, table=[row("r-a")]))
    assert (e.stage, e.cause, e.retry_safe) == ("submit", "SUBMIT_UNCONFIRMED", False) and e.__cause__ is boom


def _rejected():
    from app.services.local_video_provider import UpstreamRequestRejected
    return UpstreamRequestRejected(422, "HTTP 422")


@pytest.mark.parametrize("make", [lambda: ValueError("bad params"), _rejected])
async def test_definitely_not_sent_is_submit_failed_retry_safe_with_cause(reg, route_log, make):
    exc = make()

    async def submit(**_):
        raise exc
    e = await _err(_mod()._dispatch_internal(job(route_log), shot=SHOT, registry=reg, authorization=_authz(), submit=submit, table=[row("r-a")]))
    assert (e.stage, e.cause, e.retry_safe) == ("submit", "SUBMIT_FAILED", True) and e.__cause__ is exc


@pytest.mark.parametrize("task_id", ["", None, 5])
async def test_submit_without_a_task_id_is_not_success(reg, route_log, task_id):
    async def submit(**_):
        return task_id
    e = await _err(_mod()._dispatch_internal(job(route_log), shot=SHOT, registry=reg, authorization=_authz(), submit=submit, table=[row("r-a")]))
    assert (e.stage, e.cause, e.retry_safe) == ("submit", "SUBMIT_NO_TASK_ID", False)


# ------------------------------------------------------------------ default submit = existing ArkGateway local-video path
class _Route:
    def __init__(self, channel_id):
        self.channel_id = channel_id


class _FakeArk:
    def __init__(self, channel_id):
        self.channel_id, self.resolved, self.submitted = channel_id, [], []

    def _resolve_ark_route(self, capability, model_id):
        self.resolved.append((capability, model_id))
        return _Route(self.channel_id) if self.channel_id else None

    async def _local_video_submit(self, route, **kw):
        self.submitted.append((route.channel_id, kw))
        return "local-video:abc"


def _ark_submit(fake):
    mod = _mod()
    return mod.adapter_submit(mod.ArkLocalVideoAdapter(fake))


async def test_ark_adapter_submits_on_the_decided_channel(reg, route_log):
    fake = _FakeArk(LOCAL_VIDEO_CHANNEL_ID)
    out = await _mod()._dispatch_internal(job(route_log), shot=SHOT, registry=reg, authorization=_authz(),
                                          submit=_ark_submit(fake), table=[row("r-a")])
    assert out["task_id"] == "local-video:abc"
    assert fake.resolved == [("video", "local-video-model")]
    assert fake.submitted == [(LOCAL_VIDEO_CHANNEL_ID, {"prompt": SHOT["prompt"], "duration": 5, "resolution": "480p", "aspect_ratio": "9:16"})]


@pytest.mark.parametrize("resolved", [None, "ark-cloud", LOCAL_COMFYUI_VIDEO_CHANNEL_ID])
async def test_adapter_submit_refuses_when_the_model_route_is_not_the_decided_local_channel(reg, route_log, resolved):
    fake = _FakeArk(resolved)
    e = await _err(_mod()._dispatch_internal(job(route_log), shot=SHOT, registry=reg, authorization=_authz(),
                                             submit=_ark_submit(fake), table=[row("r-a")]))
    assert (e.stage, e.cause) == ("submit", "CHANNEL_MISMATCH") and fake.submitted == []


class _TimeoutAfterPostArk(_FakeArk):
    """Controllable fake: POST reaches the engine, then the read times out (ark keeps lease submit_unconfirmed)."""

    def __init__(self, channel_id):
        super().__init__(channel_id)
        self.leases = []

    async def _local_video_submit(self, route, **kw):
        self.submitted.append((route.channel_id, kw))
        exc = TimeoutError("read timed out after POST")
        self.leases.append({"upstream_state": "unknown", "retention_reason": f"submit_unconfirmed:{type(exc).__name__}"})
        raise exc


async def test_timeout_after_post_is_submit_unconfirmed_and_never_resubmitted(reg, route_log):
    fake = _TimeoutAfterPostArk(LOCAL_VIDEO_CHANNEL_ID)
    e = await _err(_mod()._dispatch_internal(job(route_log), shot=SHOT, registry=reg, authorization=_authz(),
                                             submit=_ark_submit(fake), table=[row("r-a")]))
    assert (e.stage, e.cause, e.retry_safe) == ("submit", "SUBMIT_UNCONFIRMED", False)
    assert isinstance(e.__cause__, TimeoutError) and str(e.__cause__) == "read timed out after POST"
    assert len(fake.submitted) == 1
    assert fake.leases == [{"upstream_state": "unknown", "retention_reason": "submit_unconfirmed:TimeoutError"}]


def test_refusals_before_submit_default_to_retry_safe():
    assert _mod().Fl2vaDispatchError("route", "X", "m").retry_safe is True


# ------------------------------------------------------------------ guards
@pytest.mark.skipif(not (APP.parents[1] / ".git").exists(), reason="base comparison requires Git metadata")
def test_route_core_modules_not_modified_beyond_the_s3b2_default():
    # W3752 intentionally changes fl2va_auto_route.py (manifest-driven default route table) and the
    # default-table line of fl2va_dispatch.py; this guard keeps the rest of the route core
    # (comfyui dispatch, generator, manifest) untouched since the S3-4 base.
    import subprocess
    out = subprocess.run(["git", "diff", "--name-only", "eb7d9eb", "--", "backend/app/services/comfyui/dispatch.py",
                          "backend/app/services/fl2va_generator.py", "backend/app/services/fl2va_manifest.py"],
                         cwd=APP.parents[1], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == ""
