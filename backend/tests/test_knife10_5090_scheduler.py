"""KNIFE-10 RTX 5090 scheduler hardening tests (P0-1/P0-2/P0-3, P1-1/P1-2).

All tests are unit/Mock level: fake processes + scripted nvidia-smi samples.
Real RTX 5090 verification is NOT_RUN (no GPU process is started here).
"""
from __future__ import annotations

import sys
import time
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import pytest

from app.services import engine_controller as ec_mod
from app.services.engine_controller import EngineProcessSpec, HookRequest, LocalEngineController
from app.services.gpu_lease import (
    EngineHookNotConfiguredError,
    GpuLeaseManager,
    VramInsufficientError,
    VramUnknownError,
)
from app.services.local_video_provider import SdCppVideoAdapter
from app.services.provider_adapters import ProviderConnection, ProviderRequest


def _smi(used: int, total: int = 32768, available: bool = True):
    return {"available": available, "name": "Fake RTX 5090",
            "memory_used_mib": used if available else None,
            "memory_total_mib": total if available else None}


_SMI_DOWN = {"available": False, "name": "", "memory_used_mib": None, "memory_total_mib": None}


class _SmiSequence:
    def __init__(self, samples):
        self._samples = list(samples)
        self.calls = 0

    def __call__(self):
        self.calls += 1
        if len(self._samples) > 1:
            return self._samples.pop(0)
        return self._samples[0]


class _FakeProc:
    def __init__(self, pid: int = 4242, returncode=None):
        self.pid = pid
        self._returncode = returncode

    def poll(self):
        return self._returncode

    def terminate(self):
        pass

    def kill(self):
        pass


def _managed_spec() -> EngineProcessSpec:
    return EngineProcessSpec.from_dict("eng", {
        "command": [sys.executable, "-c", "pass"],
        "health_url": "http://127.0.0.1:1/health",
        "shutdown_timeout_sec": 1,
    })


def _controller(monkeypatch, samples, *, specs=None, **kwargs):
    kwargs.setdefault("vram_poll_interval_sec", 0.01)
    kwargs.setdefault("vram_reclaim_timeout_sec", 0.3)
    controller = LocalEngineController(specs or {"eng": _managed_spec()}, log_roots=[], **kwargs)
    smi = _SmiSequence(samples)
    monkeypatch.setattr(ec_mod, "query_nvidia_smi", smi)
    return controller, smi


def _insert(controller, *, engine="eng", model="m1", proc=None, baseline=None, external=False):
    spec = controller._specs[engine]
    managed = ec_mod._ManagedProcess(
        engine=engine, model_id=model, device_id="gpu:0", spec=spec,
        proc=proc if proc is not None else (ec_mod._ExternalRuntimeHandle() if external else _FakeProc()),
        started_at=time.time(), vram_before_load_mib=baseline,
    )
    controller._active["gpu:0"] = managed
    return managed


# --- P0-1: handoff switch without release hook fails before any load ------------------

async def test_handoff_switch_without_release_hook_fails_before_any_load(tmp_path):
    mgr = GpuLeaseManager(state_file=tmp_path / "leases.json")
    calls: list[tuple[str, str, str]] = []

    async def load_a(eng, model):
        calls.append(("load", eng, model))

    async def load_b(eng, model):
        calls.append(("load", eng, model))

    async def release_b(eng, model):
        calls.append(("release", eng, model))

    mgr.register_engine_hooks("engine-a", on_load=load_a)  # deliberately NO release hook for A
    mgr.register_engine_hooks("engine-b", on_load=load_b, on_release=release_b)

    lease = await mgr.acquire_lease(task_id="t1", operation_id="op1", engine="engine-a",
                                    model_id="m1", capability="video")
    assert mgr.residency("gpu:0").verified is True
    await mgr.release_lease(lease.lease_id, unload_engine=False)
    calls.clear()

    with pytest.raises(EngineHookNotConfiguredError, match="ENGINE_HOOK_NOT_CONFIGURED"):
        await mgr.acquire_lease(task_id="t2", operation_id="op2", engine="engine-b",
                                model_id="m2", capability="video")
    assert calls == []  # load-b must never start while A may still hold the GPU
    assert mgr.active_lease("gpu:0") is None  # reservation cleaned up by acquire failure path
    res = mgr.residency("gpu:0")
    assert res.engine == "engine-a" and res.status == "LOADED" and res.verified is True  # unchanged


async def test_handoff_switch_with_release_hook_releases_before_load(tmp_path):
    mgr = GpuLeaseManager(state_file=tmp_path / "leases.json")
    calls: list[tuple[str, str]] = []

    async def hook(kind):
        async def _hook(eng, model):
            calls.append((kind, eng))
        return _hook

    mgr.register_engine_hooks("engine-a", on_load=await hook("load"), on_release=await hook("release"))
    mgr.register_engine_hooks("engine-b", on_load=await hook("load"), on_release=await hook("release"))
    lease = await mgr.acquire_lease(task_id="t1", operation_id="op1", engine="engine-a",
                                    model_id="m1", capability="video")
    await mgr.release_lease(lease.lease_id, unload_engine=False)
    calls.clear()
    await mgr.acquire_lease(task_id="t2", operation_id="op2", engine="engine-b",
                            model_id="m2", capability="video")
    assert calls == [("release", "engine-a"), ("load", "engine-b")]


# --- P0-2: terminate failure must never drop _active and relaunch ----------------------

async def test_stale_unhealthy_terminate_failure_never_relaunches(monkeypatch):
    controller, _smi_seq = _controller(monkeypatch, [_smi(1000)])
    _insert(controller, proc=_FakeProc(returncode=None))

    async def unhealthy(_url):
        return False

    async def fail_terminate(_managed):
        return False

    monkeypatch.setattr(controller, "_probe_health", unhealthy)
    monkeypatch.setattr(controller, "_terminate_process", fail_terminate)
    with patch("subprocess.Popen") as popen:
        code, body = await controller.handle_hook(
            HookRequest(action="load", engine="eng", model_id="m1", request_id="r1")
        )
    assert code == 500 and "ENGINE_TERMINATE_FAILED" in body["error"]
    assert "gpu:0" in controller._active  # retained: still tracked, never silently replaced
    assert not popen.called  # no new process started


# --- P0-3: VRAM reclaim verification ----------------------------------------------------

async def test_unload_verified_by_vram_poll_success(monkeypatch):
    controller, _ = _controller(monkeypatch, [_smi(20000), _smi(19000), _smi(1400)])
    _insert(controller, proc=_FakeProc(returncode=0), baseline=1000)  # already exited
    code, body = await controller.handle_hook(
        HookRequest(action="unload", engine="eng", model_id="m1", request_id="u1")
    )
    assert code == 200 and body["state"] == "UNLOADED" and body["vram_used_mib"] == 1400
    assert "gpu:0" not in controller._active


async def test_unload_fails_closed_when_vram_never_reclaims(monkeypatch):
    controller, _ = _controller(monkeypatch, [_smi(20000)])
    _insert(controller, proc=_FakeProc(returncode=0), baseline=1000)
    code, body = await controller.handle_hook(
        HookRequest(action="unload", engine="eng", model_id="m1", request_id="u1")
    )
    assert code == 500 and body["error"].startswith("VRAM_RECLAIM_UNVERIFIED")
    assert "gpu:0" in controller._active  # not popped, not declared UNLOADED


async def test_unload_fails_closed_when_smi_unavailable(monkeypatch):
    controller, _ = _controller(monkeypatch, [_SMI_DOWN])
    _insert(controller, proc=_FakeProc(returncode=0), baseline=1000)
    code, body = await controller.handle_hook(
        HookRequest(action="unload", engine="eng", model_id="m1", request_id="u1")
    )
    assert code == 500 and body["error"].startswith("VRAM_UNKNOWN")
    assert "gpu:0" in controller._active


async def test_unload_threshold_mode(monkeypatch):
    controller, _ = _controller(
        monkeypatch, [_smi(20000), _smi(9000), _smi(4000)], vram_reclaim_threshold_mib=5000
    )
    _insert(controller, proc=_FakeProc(returncode=0), baseline=None)
    code, body = await controller.handle_hook(
        HookRequest(action="unload", engine="eng", model_id="m1", request_id="u1")
    )
    assert code == 200 and body["state"] == "UNLOADED" and body["vram_used_mib"] == 4000


async def test_unload_without_active_fails_closed_when_smi_unavailable(monkeypatch):
    controller, _ = _controller(monkeypatch, [_SMI_DOWN])
    code, body = await controller.handle_hook(
        HookRequest(action="unload", engine="eng", model_id="m1", request_id="u1")
    )
    assert code == 503 and body["state"] == "UNKNOWN" and body["error"].startswith("VRAM_UNKNOWN")

    controller2, _ = _controller(monkeypatch, [_smi(800)])
    code2, body2 = await controller2.handle_hook(
        HookRequest(action="unload", engine="eng", model_id="m1", request_id="u2")
    )
    assert code2 == 200 and body2["state"] == "UNLOADED"  # valid telemetry: idempotent unload intact


async def test_external_free_requires_vram_reclaim(monkeypatch):
    spec = EngineProcessSpec.from_dict("eng-ext", {
        "mode": "external", "health_url": "http://127.0.0.1:8188/system_stats",
        "free_url": "http://127.0.0.1:8188/free", "busy_url": "http://127.0.0.1:8188/queue",
    })

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/queue":
            return httpx.Response(200, json={"queue_running": [], "queue_pending": []})
        return httpx.Response(200, json={})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        ec_mod.httpx, "AsyncClient",
        lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw),
    )

    # Success: pre-free 20000 → drops to baseline band (1000+512) on second wait sample.
    controller, _ = _controller(monkeypatch, [_smi(20000), _smi(20000), _smi(1500)],
                                specs={"eng-ext": spec})
    _insert(controller, engine="eng-ext", proc=ec_mod._ExternalRuntimeHandle(), baseline=1000, external=True)
    code, body = await controller.handle_hook(
        HookRequest(action="unload", engine="eng-ext", model_id="m1", request_id="u1")
    )
    assert code == 200 and body["state"] == "RELEASED" and body["process_terminated"] is False
    assert "gpu:0" not in controller._active

    # Failure: VRAM never drops → fail-closed, active entry retained for retry.
    controller2, _ = _controller(monkeypatch, [_smi(20000)], specs={"eng-ext": spec})
    _insert(controller2, engine="eng-ext", proc=ec_mod._ExternalRuntimeHandle(), baseline=1000, external=True)
    code2, body2 = await controller2.handle_hook(
        HookRequest(action="unload", engine="eng-ext", model_id="m1", request_id="u2")
    )
    assert code2 == 500 and body2["error"].startswith("VRAM_RECLAIM_UNVERIFIED")
    assert "gpu:0" in controller2._active


# --- P1-1: Manifest VRAM admission gate --------------------------------------------------

async def test_vram_admission_gate_blocks_unknown_and_insufficient(tmp_path):
    # Available ≈ 2.68 GiB (32768-30000 MiB).
    mgr = GpuLeaseManager(state_file=tmp_path / "a.json", vram_query=lambda: _smi(30000))
    with pytest.raises(VramInsufficientError) as caught:
        await mgr.acquire_lease(task_id="t", operation_id="op-ins", engine="e", model_id="m",
                                capability="video", required_vram_gb=24)
    assert caught.value.code == "VRAM_INSUFFICIENT"
    assert mgr.active_lease("gpu:0") is None

    with pytest.raises(VramInsufficientError):  # manifest dict form gates identically
        await mgr.acquire_lease(task_id="t", operation_id="op-manifest", engine="e", model_id="m",
                                capability="video", manifest={"hardware": {"min_vram_gb": 24}})
    with pytest.raises(VramInsufficientError):  # manifest object form (EngineManifest-like)
        await mgr.acquire_lease(task_id="t", operation_id="op-manifest-obj", engine="e", model_id="m",
                                capability="video",
                                manifest=SimpleNamespace(hardware=SimpleNamespace(min_vram_gb=24)))

    mgr_unknown = GpuLeaseManager(state_file=tmp_path / "b.json", vram_query=lambda: _SMI_DOWN)
    with pytest.raises(VramUnknownError) as caught_unknown:
        await mgr_unknown.acquire_lease(task_id="t", operation_id="op-unk", engine="e", model_id="m",
                                        capability="video", required_vram_gb=1)
    assert caught_unknown.value.code == "VRAM_UNKNOWN"
    assert mgr_unknown.active_lease("gpu:0") is None

    mgr_ok = GpuLeaseManager(state_file=tmp_path / "c.json", vram_query=lambda: _smi(1000))
    lease = await mgr_ok.acquire_lease(task_id="t", operation_id="op-ok", engine="e", model_id="m",
                                       capability="video", required_vram_gb=24)
    assert lease is not None
    await mgr_ok.release_lease(lease.lease_id, unload_engine=False)


async def test_vram_admission_gate_compat_and_validation(tmp_path):
    def _boom():
        raise AssertionError("vram_query must not be called when no gate is configured")

    mgr = GpuLeaseManager(state_file=tmp_path / "compat.json", vram_query=_boom)
    lease = await mgr.acquire_lease(task_id="t", operation_id="op-compat", engine="e", model_id="m",
                                    capability="video")  # legacy callers: no gate, no query
    assert lease is not None
    await mgr.release_lease(lease.lease_id, unload_engine=False)

    with pytest.raises(ValueError):
        await mgr.acquire_lease(task_id="t", operation_id="op-bad", engine="e", model_id="m",
                                capability="video", required_vram_gb=-1)


# --- P1-2: sd.cpp reference_images fail-closed ---------------------------------------------

async def test_sdcpp_reference_images_fail_closed_before_send(monkeypatch):
    adapter = SdCppVideoAdapter()
    conn = ProviderConnection(
        provider_id="local-video", protocol="sdcpp", api_format="sdcpp",
        base_url="http://127.0.0.1:8090/sdcpp/v1", upstream_model="sd-cpp-local", api_key="",
    )
    constructed: list[int] = []

    class _BoomClient:
        def __init__(self, *args, **kwargs):
            constructed.append(1)
            raise AssertionError("HTTP client must not be constructed when reference_images are rejected")

    import app.services.local_video_provider as lvp

    monkeypatch.setattr(lvp.httpx, "AsyncClient", _BoomClient)

    req = ProviderRequest(
        operation_id="op-ref-1", capability="video", model_id="sd-cpp-local",
        parameters={"prompt": "ocean waves", "reference_images": ["http://127.0.0.1:8000/static/char.png"]},
    )
    with pytest.raises(ValueError, match="SDCPP_REFERENCE_IMAGES_UNSUPPORTED"):
        await adapter.submit(conn, req)
    assert constructed == []  # rejected before any HTTP send

    # Empty list passes the gate (next validation fires instead, still without network).
    req_empty = ProviderRequest(
        operation_id="op-ref-2", capability="video", model_id="sd-cpp-local",
        parameters={"reference_images": []},
    )
    with pytest.raises(ValueError, match="non-empty prompt"):
        await adapter.submit(conn, req_empty)
    assert constructed == []
