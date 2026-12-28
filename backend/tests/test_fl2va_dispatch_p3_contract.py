"""H3 dispatch P3 contract: request-layer boundary, caller-owned GPU authorization, stable submit interface,
mock tables never drive the real gateway, no silently dropped rows, TOCTOU re-check, retry_safe pins, no leaked text."""
from __future__ import annotations

import inspect
import os

import pytest

from app.services.engine_channels import LOCAL_VIDEO_CHANNEL_ID
from tests.test_fl2va_dispatch_wiring import SHOT, _authz, _err, _mod, decisions, job, reg, route_log, row, submits  # noqa: F401

INJECTABLE = ("policy", "decisions_path", "inventory_path", "submit", "table")


# 1. injection never reachable from the public entry ------------------------------------------------
def test_public_entry_signature_has_no_injection_parameters():
    params = inspect.signature(_mod().dispatch_fl2va).parameters
    assert not set(INJECTABLE) & set(params)
    assert not any(p.kind is p.VAR_KEYWORD for p in params.values())


@pytest.mark.parametrize("name", INJECTABLE)
async def test_public_entry_rejects_injected_kwargs(reg, route_log, submits, name):
    calls, submit = submits
    with pytest.raises(TypeError):
        await _mod().dispatch_fl2va(job(route_log), shot=SHOT, registry=reg, authorization=_authz(), **{name: submit})
    assert calls == []


@pytest.mark.parametrize("name", INJECTABLE)
async def test_injection_keys_smuggled_in_job_are_refused(reg, route_log, submits, name):
    calls, submit = submits
    e = await _err(_mod().dispatch_fl2va(job(route_log, **{name: "x"}), shot=SHOT, registry=reg, authorization=_authz()))
    assert e.stage in ("request", "preflight") and calls == []


# 2. job self-reported gpu_authorized never authorizes -----------------------------------------------
async def test_job_self_reported_true_without_caller_authorization_is_refused(reg, route_log, submits):
    calls, submit = submits
    e = await _err(_mod()._dispatch_internal(job(route_log, gpu_authorized=True), shot=SHOT, registry=reg, authorization=None,
                                             submit=submit, table=[row("r-a")]))
    assert e.cause == "JOB_SELF_AUTHORIZATION" and calls == []


async def test_caller_authorization_alone_enables(reg, route_log, submits):
    calls, submit = submits
    out = await _mod()._dispatch_internal(job(route_log), shot=SHOT, registry=reg, authorization=_authz(), submit=submit,
                                          table=[row("r-a")])
    assert out["task_id"] == "local-video-task-1" and len(calls) == 1


class _Lookalike:
    granted_by = "forged"


async def test_lookalike_authorization_object_is_refused(reg, route_log, submits):
    calls, submit = submits
    e = await _err(_mod()._dispatch_internal(job(route_log), shot=SHOT, registry=reg, authorization=_Lookalike(), submit=submit,
                                             table=[row("r-a")]))
    assert e.cause == "GPU_NOT_ENABLED" and calls == []


# 3. stable local-video interface; fake engine never exposes private methods --------------------------
class _PublicOnlyEngine:
    def __init__(self):
        self.calls = []

    def resolve_channel(self, model_id):
        self.calls.append(("resolve", model_id))
        return LOCAL_VIDEO_CHANNEL_ID

    async def submit_video(self, *, channel_id, prompt, duration, resolution, aspect_ratio):
        self.calls.append(("submit", channel_id, prompt, duration, resolution, aspect_ratio))
        return "task-public-1"

    def __getattr__(self, name):  # any private-method reach-through fails loudly
        raise AssertionError(f"private access {name}")


async def test_adapter_submit_uses_only_the_public_interface(reg, route_log):
    eng = _PublicOnlyEngine()
    mod = _mod()
    assert isinstance(eng, mod.LocalVideoAdapter)
    out = await mod._dispatch_internal(job(route_log), shot=SHOT, registry=reg, authorization=_authz(),
                                       submit=mod.adapter_submit(eng), table=[row("r-a")])
    assert out["task_id"] == "task-public-1"
    assert eng.calls == [("resolve", "local-video-model"), ("submit", LOCAL_VIDEO_CHANNEL_ID, SHOT["prompt"], 5, "480p", "9:16")]


def test_only_the_ark_adapter_touches_ark_private_methods():
    src = inspect.getsource(_mod())
    adapter = inspect.getsource(_mod().ArkLocalVideoAdapter)
    assert src.count("._resolve_ark_route(") == adapter.count("._resolve_ark_route(") == 1
    assert src.count("._local_video_submit(") == adapter.count("._local_video_submit(") == 1


# 4. a MOCK route table never drives the real gateway ------------------------------------------------
async def test_public_entry_with_mock_table_refuses_before_touching_the_gateway(reg, route_log, monkeypatch):
    touched = []
    monkeypatch.setattr("app.services.ark.get_ark", lambda: touched.append(1))
    e = await _err(_mod().dispatch_fl2va(job(route_log), shot=SHOT, registry=reg, authorization=_authz()))
    assert e.stage == "route" and touched == []


async def test_internal_mock_table_with_default_submit_refuses_real_gateway(reg, route_log, monkeypatch):
    touched = []
    monkeypatch.setattr("app.services.ark.get_ark", lambda: touched.append(1))
    e = await _err(_mod()._dispatch_internal(job(route_log), shot=SHOT, registry=reg, authorization=_authz(), table=[row("r-a")]))
    assert (e.stage, e.cause) == ("route", "MOCK_ROUTE_REAL_SUBMIT") and touched == []


# 5. malformed rows are never silently dropped ---------------------------------------------------------
@pytest.mark.parametrize("bad", [None, "r-x", 3, ["r", "x"]])
async def test_malformed_row_is_refused_not_dropped(reg, route_log, submits, bad):
    calls, submit = submits
    e = await _err(_mod()._dispatch_internal(job(route_log), shot=SHOT, registry=reg, authorization=_authz(), submit=submit,
                                             table=[row("r-a"), bad]))
    assert (e.stage, e.cause) == ("route", "ROUTE_TABLE_INVALID") and calls == []


# 6. TOCTOU: gpu_enabled re-checked right before submit -------------------------------------------------
async def test_route_log_removed_between_preflight_and_submit_blocks_submit(reg, route_log, submits, monkeypatch):
    calls, submit = submits
    mod = _mod()
    real = mod.select_route

    def select_then_revoke(*a, **k):
        out = real(*a, **k)
        os.remove(route_log)
        return out
    monkeypatch.setattr(mod, "select_route", select_then_revoke)
    e = await _err(mod._dispatch_internal(job(route_log), shot=SHOT, registry=reg, authorization=_authz(), submit=submit,
                                          table=[row("r-a")]))
    assert (e.stage, e.cause) == ("submit", "GPU_DISABLED_BEFORE_SUBMIT") and calls == []


# 7. retry_safe contract pinned for every submit outcome -------------------------------------------------
def _rejected():
    from app.services.local_video_provider import UpstreamRequestRejected
    return UpstreamRequestRejected(422, "HTTP 422")


@pytest.mark.parametrize("outcome, cause, retry_safe", [
    (lambda: ValueError("v"), "SUBMIT_FAILED", True),
    (_rejected, "SUBMIT_FAILED", True),
    (lambda: TimeoutError("t"), "SUBMIT_UNCONFIRMED", False),
    (lambda: ConnectionResetError("c"), "SUBMIT_UNCONFIRMED", False),
    (lambda: "", "SUBMIT_NO_TASK_ID", False),
    (lambda: None, "SUBMIT_NO_TASK_ID", False),
])
async def test_retry_safe_contract(reg, route_log, outcome, cause, retry_safe):
    async def submit(**_):
        r = outcome()
        if isinstance(r, BaseException):
            raise r
        return r
    e = await _err(_mod()._dispatch_internal(job(route_log), shot=SHOT, registry=reg, authorization=_authz(), submit=submit,
                                             table=[row("r-a")]))
    assert (e.cause, e.retry_safe) == (cause, retry_safe)
    assert type(e.retry_safe) is bool


# 8. raw exception text never leaks into the refusal message ------------------------------------------------
SECRET = "token=sk-LEAK-123 at http://10.0.0.9/internal"


@pytest.mark.parametrize("make", [lambda: ValueError(SECRET), lambda: RuntimeError(SECRET), lambda: _leaky_rejected()])
async def test_submit_failure_message_is_fixed_and_cause_is_kept(reg, route_log, make):
    exc = make()

    async def submit(**_):
        raise exc
    e = await _err(_mod()._dispatch_internal(job(route_log), shot=SHOT, registry=reg, authorization=_authz(), submit=submit,
                                             table=[row("r-a")]))
    assert "LEAK" not in str(e) and "10.0.0.9" not in str(e) and "sk-" not in str(e)
    assert e.__cause__ is exc


def _leaky_rejected():
    from app.services.local_video_provider import UpstreamRequestRejected
    return UpstreamRequestRejected(400, SECRET)
