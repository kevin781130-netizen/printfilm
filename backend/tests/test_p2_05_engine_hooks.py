"""P2-05 Engine Hooks formal integration tests.

Verifies:
1. Production startup registers engine hooks for localai-image and local-video.
2. Unconfigured default NEVER fabricates handoff success or residency; raises ENGINE_HOOK_NOT_CONFIGURED.
3. HTTP controller delegation sends distinct load/unload actions and keeps auth tokens out of body.
4. Both Image Provider (ArkGateway._localai_image_once) and Video Provider (ArkGateway._local_video_submit)
   invoke registered hooks through GpuLeaseManager.
5. Load hook failure propagates and releases the pending reservation without corrupting residency.
6. Unload hook failure preserves original lease ownership and residency.
7. Cancellation during hook execution cleans up safely without corrupting lease state.
8. Ownership protection (expires_at == 0 reservation) prevents concurrent preemption during hook execution.
9. Residency state (verified, status, handoff_count) persists to disk and survives restart.
10. Multi-worker contention serializes safely without double preemption.
"""
from __future__ import annotations

import asyncio
import base64
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.config import Settings
from app.schemas_routing import ResolvedModelRoute, SystemChannelAdvancedConfig, SystemModelChannel
from app.services.ark import ArkGateway
from app.services.engine_hooks import (
    ENGINE_HOOK_NOT_CONFIGURED,
    ENGINE_NOT_CONFIGURED,
    EngineHookError,
    EngineHookNotConfiguredError,
    engine_hooks_status,
    query_controller_residency,
    register_production_engine_hooks,
)
from app.services.gpu_lease import (
    MANUAL_RECOVERY_REQUIRED,
    GpuLeaseManager,
    GpuLeaseTimeoutError,
)
from app.services.local_video_provider import LOCAL_VIDEO_CHANNEL_ID
from app.services.localai_image_provider import LOCALAI_IMAGE_CHANNEL_ID
from app.services.engine_channels import LOCAL_COMFYUI_IMAGE_CHANNEL_ID, LOCAL_COMFYUI_VIDEO_CHANNEL_ID
from app.services.model_routing_config import synchronize_logical_models_with_channels

_BACKEND_DIR = Path(__file__).resolve().parents[1]
import io
from PIL import Image as _PilImage

_png_buf = io.BytesIO()
_PilImage.new("RGB", (4, 4), "#224466").save(_png_buf, format="PNG")
_TINY_PNG_B64 = base64.b64encode(_png_buf.getvalue()).decode("ascii")


def test_unconfigured_hooks_fail_closed_and_never_fabricate_residency(tmp_path, monkeypatch):
    """Unconfigured production hooks must raise ENGINE_HOOK_NOT_CONFIGURED and leave residency clean."""
    monkeypatch.delenv("FILMPRINT_ENGINE_HOOK_URL", raising=False)
    monkeypatch.delenv("FILMPRINT_ENGINE_HOOK_TOKEN", raising=False)

    manager = GpuLeaseManager(state_file=tmp_path / "gpu_leases.json")
    status = register_production_engine_hooks(manager)
    assert status[LOCAL_VIDEO_CHANNEL_ID]["configured"] is False
    assert status[LOCAL_VIDEO_CHANNEL_ID]["error"] == ENGINE_NOT_CONFIGURED
    assert status[LOCALAI_IMAGE_CHANNEL_ID]["configured"] is False
    assert status[LOCALAI_IMAGE_CHANNEL_ID]["error"] == ENGINE_NOT_CONFIGURED
    for engine in (LOCAL_COMFYUI_IMAGE_CHANNEL_ID, LOCAL_COMFYUI_VIDEO_CHANNEL_ID):
        assert status[engine]["configured"] is False
        assert status[engine]["error"] == ENGINE_NOT_CONFIGURED

    async def _run():
        with pytest.raises(EngineHookNotConfiguredError, match=ENGINE_NOT_CONFIGURED):
            await manager.acquire_lease(
                task_id="task-img-1",
                operation_id="op-img-1",
                engine=LOCALAI_IMAGE_CHANNEL_ID,
                model_id="flux-dev",
                capability="image",
            )
        assert manager.active_lease("gpu:0") is None
        assert manager.residency("gpu:0") is None

        # Even if a manager without registered hooks runs acquire_lease, residency is NEVER marked verified.
        bare_mgr = GpuLeaseManager(state_file=tmp_path / "bare_leases.json")
        lease = await bare_mgr.acquire_lease(
            task_id="task-bare-1",
            operation_id="op-bare-1",
            engine=LOCALAI_IMAGE_CHANNEL_ID,
            model_id="flux-dev",
            capability="image",
        )
        res = bare_mgr.residency("gpu:0")
        assert res is not None
        assert res.verified is False
        assert res.status == ENGINE_HOOK_NOT_CONFIGURED
        assert res.handoff_count == 0
        # Explicit unload_engine=True without hook must fail closed and preserve the lease!
        with pytest.raises(EngineHookNotConfiguredError, match=ENGINE_HOOK_NOT_CONFIGURED):
            await bare_mgr.release_lease(lease.lease_id, unload_engine=True)
        assert bare_mgr.active_lease("gpu:0") is not None
        await bare_mgr.release_lease(lease.lease_id, unload_engine=False)

    asyncio.run(_run())


async def test_http_engine_hooks_wire_image_and_video_providers_and_persist_residency(
    tmp_path, monkeypatch
):
    """Formal HTTP controller delegation handles Image -> Video handoff through ArkGateway and survives restart."""
    from app.services.media_models import registry as reg

    monkeypatch.setattr(reg._DEFAULT_REGISTRY, "_strategies", dict(reg._DEFAULT_REGISTRY._strategies))
    state_file = tmp_path / "gpu_leases.json"
    manager = GpuLeaseManager(state_file=state_file, default_ttl_sec=60.0)
    monkeypatch.setattr("app.services.ark.get_gpu_lease_manager", lambda: manager)
    monkeypatch.setattr("app.services.gpu_lease.get_gpu_lease_manager", lambda: manager)
    def _proj_dir(pid):
        d = tmp_path / f"proj_{pid}"
        d.mkdir(parents=True, exist_ok=True)
        return d

    monkeypatch.setattr("app.services.storage.project_dir", _proj_dir)
    monkeypatch.setattr("app.services.storage.publish_local", lambda path, sync=True: f"/static/{path.name}")

    hook_calls: list[dict[str, Any]] = []

    monkeypatch.setattr("app.services.local_video_sync_results.default_root", lambda: tmp_path / "results")
    monkeypatch.setattr("app.services.local_video_sync_results._media_root", lambda: tmp_path / "assets")

    def transport_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/outputs/v.mp4":
            assert manager.lease_for_task(task_id) is not None
            return httpx.Response(200, content=b"video")
        url = str(request.url)
        if url.startswith("http://127.0.0.1:9100/hook"):
            body = json.loads(request.content.decode("utf-8"))
            assert "secret-hook-token" not in request.content.decode("utf-8")
            assert request.headers.get("Authorization") == "Bearer secret-hook-token"
            assert request.headers.get("Idempotency-Key") == body["request_id"]
            assert body["device_id"] == "gpu:0"
            assert body["operation_id"]
            hook_calls.append(body)
            state = "LOADED" if body["action"] == "load" else "UNLOADED"
            return httpx.Response(200, json={"ok": True, "state": state, **body})
        if request.method == "GET" and url.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "flux-dev"}, {"id": "wan2.1"}]})
        if url.endswith("/images/generations"):
            return httpx.Response(200, json={"data": [{"b64_json": _TINY_PNG_B64}]})
        if url.endswith("/videos/generations"):
            return httpx.Response(200, json={"id": "vid-101", "status": "running"})
        if url.endswith("/videos/generations/vid-101"):
            return httpx.Response(200, json={"id": "vid-101", "status": "succeeded", "video_url": "/outputs/v.mp4"})
        return httpx.Response(404, text="not found")

    original_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: (
            original_client(**kwargs)
            if "transport" in kwargs
            else original_client(transport=httpx.MockTransport(transport_handler), **kwargs)
        ),
    )

    status = register_production_engine_hooks(
        manager,
        controller_url="http://127.0.0.1:9100",
        controller_token="secret-hook-token",
    )
    assert status[LOCALAI_IMAGE_CHANNEL_ID]["configured"] is True
    assert status[LOCAL_VIDEO_CHANNEL_ID]["configured"] is True
    assert status[LOCAL_COMFYUI_IMAGE_CHANNEL_ID]["configured"] is True
    assert status[LOCAL_COMFYUI_VIDEO_CHANNEL_ID]["configured"] is True
    assert engine_hooks_status()[LOCAL_VIDEO_CHANNEL_ID]["mode"] == "http"

    img_route = ResolvedModelRoute(
        capability="image",
        logical_model_id=f"{LOCALAI_IMAGE_CHANNEL_ID}:flux-dev",
        channel_id=LOCALAI_IMAGE_CHANNEL_ID,
        channel_name="LocalAI Image",
        base_url="http://127.0.0.1:8080/v1",
        api_key="",
        protocol="openai",
        api_format="openai",
        upstream_model="flux-dev",
        binding_id=f"{LOCALAI_IMAGE_CHANNEL_ID}:flux-dev",
    )
    vid_route = ResolvedModelRoute(
        capability="video",
        logical_model_id=f"{LOCAL_VIDEO_CHANNEL_ID}:wan2.1",
        channel_id=LOCAL_VIDEO_CHANNEL_ID,
        channel_name="Local Video",
        base_url="http://127.0.0.1:8090/v1",
        api_key="",
        protocol="openai",
        api_format="openai",
        upstream_model="wan2.1",
        binding_id=f"{LOCAL_VIDEO_CHANNEL_ID}:wan2.1",
    )
    synchronize_logical_models_with_channels(
        [],
        [
            SystemModelChannel(
                id=LOCALAI_IMAGE_CHANNEL_ID,
                name="LocalAI Image",
                base_url=img_route.base_url,
                protocol="openai",
                models=["flux-dev"],
                enabled=True,
                advanced_config=SystemChannelAdvancedConfig(supported_capabilities=["image"]),
            ),
            SystemModelChannel(
                id=LOCAL_VIDEO_CHANNEL_ID,
                name="Local Video",
                base_url=vid_route.base_url,
                protocol="openai",
                models=["wan2.1"],
                enabled=True,
                advanced_config=SystemChannelAdvancedConfig(supported_capabilities=["video"]),
            ),
        ],
    )

    gateway = ArkGateway(settings=Settings(_env_file=None, ark_mock=False))
    # 1) Image generation triggers load for localai-image.
    img_res = await gateway._localai_image_once(
        img_route,
        {"prompt": "cyberpunk street", "size": "512x512"},
        project_id=7,
        shot_no=1,
    )
    assert img_res.local_url.endswith(".png")
    res_after_img = manager.residency("gpu:0")
    assert res_after_img is not None
    assert res_after_img.engine == LOCALAI_IMAGE_CHANNEL_ID
    assert res_after_img.model_id == "flux-dev"
    assert res_after_img.verified is True
    assert res_after_img.status == "LOADED"
    assert res_after_img.handoff_count == 0

    # 2) Video submission triggers unload(localai-image) -> load(local-video).
    monkeypatch.setattr(gateway, "_resolve_ark_route", lambda cap, model=None: vid_route)
    monkeypatch.setattr(gateway, "_poll_route", lambda: vid_route)
    task_id = await gateway.gen_video_i2v(
        "http://127.0.0.1:8000/static/frame.png",
        "camera dolly in",
        5,
        resolution="480p",
        ratio="16:9",
        model="wan2.1",
    )
    assert task_id == "local-video:vid-101"
    assert [(c["action"], c["engine"], c["model_id"]) for c in hook_calls] == [
        ("load", LOCALAI_IMAGE_CHANNEL_ID, "flux-dev"),
        ("unload", LOCALAI_IMAGE_CHANNEL_ID, "flux-dev"),
        ("load", LOCAL_VIDEO_CHANNEL_ID, "wan2.1"),
    ]

    # 3) Residency state persists across restart.
    restarted = GpuLeaseManager(state_file=state_file, default_ttl_sec=60.0)
    persisted_res = restarted.residency("gpu:0")
    assert persisted_res is not None
    assert persisted_res.engine == LOCAL_VIDEO_CHANNEL_ID
    assert persisted_res.model_id == "wan2.1"
    assert persisted_res.verified is True
    assert persisted_res.status == "LOADED"
    assert persisted_res.handoff_count == 1

    # 4) Complete poll releases lease cleanly.
    poll_res = await gateway.fetch_task_once(task_id)
    assert poll_res.status == "succeeded"
    assert manager.active_lease("gpu:0") is None


async def test_load_and_unload_hook_failures_and_cancellation_protect_lease(tmp_path, monkeypatch):
    """Load failure rolls back reservation; unload failure restores original lease; cancel during hook is safe."""
    manager = GpuLeaseManager(state_file=tmp_path / "gpu_leases.json")
    fail_mode = {"load": False, "unload": False}
    hook_entered = asyncio.Event()
    allow_finish = asyncio.Event()

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        if body["action"] == "load" and fail_mode["load"]:
            return httpx.Response(500, text="VRAM OOM")
        if body["action"] == "unload" and fail_mode["unload"]:
            return httpx.Response(200, json={"ok": False, "error": "engine busy"})
        state = "LOADED" if body["action"] == "load" else "UNLOADED"
        return httpx.Response(200, json={"ok": True, "state": state, **body})

    original_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: original_client(transport=httpx.MockTransport(handler), **kwargs),
    )
    register_production_engine_hooks(manager, controller_url="http://127.0.0.1:9100")

    # 1) Load failure propagates EngineHookError and leaves no stranded active lease.
    fail_mode["load"] = True
    with pytest.raises(EngineHookError, match="HTTP 500"):
        await manager.acquire_lease(
            task_id="t-load-fail",
            operation_id="op-load-fail",
            engine=LOCAL_VIDEO_CHANNEL_ID,
            model_id="wan2.1",
            capability="video",
        )
    assert manager.active_lease("gpu:0") is None
    assert manager.residency("gpu:0") is None

    # 2) Acquire cleanly, then unload failure preserves original lease and residency.
    fail_mode["load"] = False
    lease = await manager.acquire_lease(
        task_id="t-ok",
        operation_id="op-ok",
        engine=LOCAL_VIDEO_CHANNEL_ID,
        model_id="wan2.1",
        capability="video",
    )
    original_expires = lease.expires_at
    fail_mode["unload"] = True
    with pytest.raises(EngineHookError, match="engine busy"):
        await manager.release_lease(lease.lease_id, unload_engine=True)

    still_held = manager.active_lease("gpu:0")
    assert still_held is not None
    assert still_held.lease_id == lease.lease_id
    assert still_held.expires_at == original_expires
    assert manager.residency("gpu:0").engine == LOCAL_VIDEO_CHANNEL_ID

    # Unload succeeds once controller is ready.
    fail_mode["unload"] = False
    await manager.release_lease(lease.lease_id, unload_engine=True)
    assert manager.active_lease("gpu:0") is None
    assert manager.residency("gpu:0").status == "UNLOADED"

    # 3) Ownership protection & cancellation during slow load hook.
    async def blocking_load(_eng: str, _model: str) -> None:
        hook_entered.set()
        await allow_finish.wait()

    manager.register_engine_hooks(LOCAL_VIDEO_CHANNEL_ID, on_load=blocking_load)
    slow_task = asyncio.create_task(
        manager.acquire_lease(
            task_id="t-slow",
            operation_id="op-slow",
            engine=LOCAL_VIDEO_CHANNEL_ID,
            model_id="wan2.1",
            capability="video",
        )
    )
    await hook_entered.wait()
    # While hook is running, reservation (expires_at==0) blocks any competitor.
    with pytest.raises(GpuLeaseTimeoutError):
        await manager.acquire_lease(
            task_id="t-comp",
            operation_id="op-comp",
            engine=LOCAL_VIDEO_CHANNEL_ID,
            model_id="wan2.1",
            capability="video",
            wait_timeout_sec=0.05,
        )
    slow_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await slow_task
    assert manager.active_lease("gpu:0") is None


def test_main_startup_calls_register_production_engine_hooks():
    """Formal Backend main.py startup sequence invokes register_production_engine_hooks before recovery."""
    main_source = (_BACKEND_DIR / "app" / "main.py").read_text(encoding="utf-8")
    idx_hooks = main_source.find("register_production_engine_hooks()")
    idx_recovery = main_source.find("run_startup_gpu_lease_recovery()")
    assert idx_hooks > 0, "main.py must call register_production_engine_hooks()"
    assert idx_recovery > idx_hooks, "engine hooks must register before startup GPU recovery"


def test_multi_worker_real_subprocesses_do_not_preempt_during_hook_handoff(tmp_path):
    """Two real independent Python processes contending on one GPU serialize cleanly across hook handoffs."""
    state_file = tmp_path / "gpu_leases.json"
    go_flag = tmp_path / "go.flag"

    script = f"""
import asyncio, json, os, time
from pathlib import Path
from app.services.gpu_lease import GpuLeaseManager

async def main():
    mgr = GpuLeaseManager(state_file=Path({str(state_file)!r}))
    async def slow_load(eng, model):
        await asyncio.sleep(0.15)
    async def slow_rel(eng, model):
        await asyncio.sleep(0.05)
    mgr.register_engine_hooks("localai-image", on_load=slow_load, on_release=slow_rel)
    mgr.register_engine_hooks("local-video", on_load=slow_load, on_release=slow_rel)
    while not Path({str(go_flag)!r}).exists():
        time.sleep(0.005)
    t0 = time.monotonic()
    async with mgr.lease(
        task_id=f"task-{{os.getpid()}}",
        operation_id=f"op-{{os.getpid()}}",
        engine="localai-image" if os.getpid() % 2 == 0 else "local-video",
        model_id=f"model-{{os.getpid()}}",
        capability="image" if os.getpid() % 2 == 0 else "video",
        wait_timeout_sec=5.0,
    ):
        acquired_at = time.time()
        await asyncio.sleep(0.15)
        released_at = time.time()
    print(json.dumps({{"pid": os.getpid(), "acquired_at": acquired_at, "released_at": released_at, "elapsed": time.monotonic() - t0}}))

asyncio.run(main())
"""
    env = dict(**__import__("os").environ)
    env["PYTHONPATH"] = str(_BACKEND_DIR) + __import__("os").pathsep + env.get("PYTHONPATH", "")
    p1 = subprocess.Popen([sys.executable, "-c", script], cwd=str(_BACKEND_DIR), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    p2 = subprocess.Popen([sys.executable, "-c", script], cwd=str(_BACKEND_DIR), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        time.sleep(0.15)
        go_flag.write_text("go", encoding="utf-8")
        out1, err1 = p1.communicate(timeout=10)
        out2, err2 = p2.communicate(timeout=10)
        assert p1.returncode == 0, err1
        assert p2.returncode == 0, err2
        d1 = json.loads(out1.strip().splitlines()[-1])
        d2 = json.loads(out2.strip().splitlines()[-1])
        first, second = sorted([d1, d2], key=lambda x: x["acquired_at"])
        assert second["acquired_at"] >= first["released_at"] - 0.02
    finally:
        for p in (p1, p2):
            if p.poll() is None:
                p.kill()
                p.wait(timeout=5)


@pytest.mark.parametrize(
    "label,status_code,body_bytes,json_body",
    [
        ("http_204_empty", 204, b"", None),
        ("http_200_empty", 200, b"", None),
        ("http_200_empty_obj", 200, None, {}),
        ("http_200_status_error", 200, None, {"status": "error"}),
        ("http_200_ok_missing_state", 200, None, {"ok": True}),
        ("http_200_ok_string_true", 200, None, {"ok": "true", "state": "LOADED"}),
        ("http_200_wrong_state", 200, None, {"ok": True, "state": "RUNNING"}),
        ("http_200_wrong_engine", 200, None, {"ok": True, "state": "LOADED", "engine": "wrong-engine"}),
        ("http_200_wrong_device", 200, None, {"ok": True, "state": "LOADED", "device_id": "gpu:9"}),
        ("http_200_wrong_request_id", 200, None, {"ok": True, "state": "LOADED", "request_id": "req-mismatch"}),
        ("http_200_non_dict_json", 200, b'["ok"]', None),
    ],
)
async def test_http_hook_strict_contract_rejects_ambiguous_responses(
    tmp_path, monkeypatch, label, status_code, body_bytes, json_body
):
    """F-1: Engine hook MUST fail closed on 204, empty body, {}, wrong state, or mismatched metadata."""
    manager = GpuLeaseManager(state_file=tmp_path / f"leases_{label}.json")

    def handler(request: httpx.Request) -> httpx.Response:
        if json_body is not None:
            return httpx.Response(status_code, json=json_body)
        return httpx.Response(status_code, content=body_bytes or b"")

    original_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: original_client(transport=httpx.MockTransport(handler), **kwargs),
    )
    register_production_engine_hooks(manager, controller_url="http://127.0.0.1:9100")

    with pytest.raises(EngineHookError):
        await manager.acquire_lease(
            task_id=f"t-{label}",
            operation_id=f"op-{label}",
            engine=LOCAL_VIDEO_CHANNEL_ID,
            model_id="wan2.1",
            capability="video",
        )
    assert manager.active_lease("gpu:0") is None
    assert manager.residency("gpu:0") is None


async def test_image_cancel_and_timeout_fail_closed_retains_gpu_lease(tmp_path, monkeypatch):
    """P-1: Cancelling or timing out local image generation MUST retain GPU lease unless upstream confirms cancellation."""
    state_file = tmp_path / "gpu_leases.json"
    manager = GpuLeaseManager(state_file=state_file, default_ttl_sec=60.0)
    monkeypatch.setattr("app.services.ark.get_gpu_lease_manager", lambda: manager)
    monkeypatch.setattr("app.services.gpu_lease.get_gpu_lease_manager", lambda: manager)

    # Register strict hooks so load succeeds cleanly.
    async def ok_load(_eng: str, _mid: str) -> None:
        return None

    async def ok_unload(_eng: str, _mid: str) -> None:
        return None

    manager.register_engine_hooks(LOCALAI_IMAGE_CHANNEL_ID, on_load=ok_load, on_release=ok_unload)

    img_route = ResolvedModelRoute(
        capability="image",
        logical_model_id=f"{LOCALAI_IMAGE_CHANNEL_ID}:flux-dev",
        channel_id=LOCALAI_IMAGE_CHANNEL_ID,
        channel_name="LocalAI Image",
        base_url="http://127.0.0.1:8080/v1",
        api_key="",
        protocol="openai",
        api_format="openai",
        upstream_model="flux-dev",
        binding_id=f"{LOCALAI_IMAGE_CHANNEL_ID}:flux-dev",
    )
    gateway = ArkGateway(settings=Settings(_env_file=None, ark_mock=False))

    # Case A: Timeout while generating image -> lease MUST remain held with MANUAL_RECOVERY_REQUIRED.
    original_client = httpx.AsyncClient

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and str(request.url).endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "flux-dev"}]})
        raise httpx.ReadTimeout("upstream image engine still rendering")

    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: original_client(transport=httpx.MockTransport(timeout_handler), **kwargs),
    )
    with pytest.raises(httpx.TimeoutException):
        await gateway._localai_image_once(
            img_route,
            {"prompt": "neon alley", "size": "512x512"},
            project_id=1,
            shot_no=1,
        )
    retained = manager.active_lease("gpu:0")
    assert retained is not None
    assert retained.recovery_status == MANUAL_RECOVERY_REQUIRED
    assert retained.retention_reason.startswith("image_request_unconfirmed:")

    # Manual release before next sub-case.
    await manager.release_lease(retained.lease_id, unload_engine=False)

    # Case B: Cancellation during in-flight image request with unconfirmed cancel endpoint (404) -> retain lease!
    in_flight = asyncio.Event()
    never_done = asyncio.Event()
    cancel_called: list[str] = []

    class _FakeAdapter:
        async def submit(self, conn, req):
            in_flight.set()
            await never_done.wait()

        async def cancel(self, conn, provider_task_id):
            cancel_called.append(provider_task_id)
            from app.services.provider_adapters import ProviderResult
            return ProviderResult(status="unknown", provider_task_id=provider_task_id, error_code="HTTP_404")

    monkeypatch.setattr(
        "app.services.provider_adapters.resolve_provider_request",
        lambda conn, req: (_FakeAdapter(), None),
    )
    task = asyncio.create_task(
        gateway._localai_image_once(
            img_route,
            {"prompt": "cancel me", "size": "512x512"},
            project_id=2,
            shot_no=2,
        )
    )
    await asyncio.wait_for(in_flight.wait(), timeout=3.0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=3.0)

    assert len(cancel_called) == 1
    retained_cancel = manager.active_lease("gpu:0")
    assert retained_cancel is not None
    assert retained_cancel.recovery_status == MANUAL_RECOVERY_REQUIRED
    assert retained_cancel.retention_reason == "image_cancel_unconfirmed"
    await manager.release_lease(retained_cancel.lease_id, unload_engine=False)

    # Case C: Cancellation where upstream explicitly confirms cancelled -> safe lease release.
    in_flight2 = asyncio.Event()

    class _FakeConfirmCancelAdapter:
        async def submit(self, conn, req):
            in_flight2.set()
            await never_done.wait()

        async def cancel(self, conn, provider_task_id):
            from app.services.provider_adapters import ProviderResult
            return ProviderResult(status="cancelled", provider_task_id=provider_task_id)

    monkeypatch.setattr(
        "app.services.provider_adapters.resolve_provider_request",
        lambda conn, req: (_FakeConfirmCancelAdapter(), None),
    )
    task2 = asyncio.create_task(
        gateway._localai_image_once(
            img_route,
            {"prompt": "cancel confirmed", "size": "512x512"},
            project_id=3,
            shot_no=3,
        )
    )
    await asyncio.wait_for(in_flight2.wait(), timeout=3.0)
    task2.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task2, timeout=3.0)
    assert manager.active_lease("gpu:0") is None


async def test_restart_residency_invalidation_and_controller_reconciliation(tmp_path, monkeypatch):
    """P-2: Restart must invalidate stale disk LOADED residency unless controller verifies it, and never drop leases."""
    state_file = tmp_path / "gpu_leases.json"
    mgr1 = GpuLeaseManager(state_file=state_file, default_ttl_sec=60.0)
    load_calls: list[tuple[str, str]] = []

    async def rec_load(eng: str, mid: str) -> None:
        load_calls.append((eng, mid))

    async def rec_unload(_eng: str, _mid: str) -> None:
        return None

    mgr1.register_engine_hooks(LOCAL_VIDEO_CHANNEL_ID, on_load=rec_load, on_release=rec_unload)
    lease = await mgr1.acquire_lease(
        task_id="local-video:restart-1",
        operation_id="op-restart-1",
        engine=LOCAL_VIDEO_CHANNEL_ID,
        model_id="wan2.1",
        capability="video",
    )
    assert mgr1.residency("gpu:0").verified is True
    assert mgr1.residency("gpu:0").status == "LOADED"
    assert len(load_calls) == 1

    # Simulate process restart with NO controller reachable: stale LOADED must drop to UNKNOWN, active lease preserved!
    mgr2 = GpuLeaseManager(state_file=state_file, default_ttl_sec=60.0)
    res_rec = await mgr2.reconcile_residency_with_controller(
        lambda dev: asyncio.sleep(0, result={"device_id": dev, "verified": False, "status": "UNKNOWN"})
    )
    assert res_rec["verified"] is False
    assert res_rec["status"] == "UNKNOWN"
    assert mgr2.residency("gpu:0").verified is False
    assert mgr2.residency("gpu:0").status == "UNKNOWN"
    assert mgr2.active_lease("gpu:0") is not None
    assert mgr2.active_lease("gpu:0").lease_id == lease.lease_id

    # Release old lease, then next acquire for SAME model MUST re-run load_hook because residency is UNKNOWN!
    await mgr2.release_lease(lease.lease_id, unload_engine=False)
    mgr2.register_engine_hooks(LOCAL_VIDEO_CHANNEL_ID, on_load=rec_load, on_release=rec_unload)
    lease2 = await mgr2.acquire_lease(
        task_id="local-video:restart-2",
        operation_id="op-restart-2",
        engine=LOCAL_VIDEO_CHANNEL_ID,
        model_id="wan2.1",
        capability="video",
    )
    assert len(load_calls) == 2
    assert mgr2.residency("gpu:0").verified is True
    assert mgr2.residency("gpu:0").status == "LOADED"
    await mgr2.release_lease(lease2.lease_id, unload_engine=False)

    # Simulate restart WITH controller /status confirming LOADED -> residency verified again!
    def status_handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert "/status" in str(request.url)
        return httpx.Response(
            200,
            json={"ok": True, "state": "LOADED", "engine": LOCAL_VIDEO_CHANNEL_ID, "model_id": "wan2.1"},
        )

    original_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: original_client(transport=httpx.MockTransport(status_handler), **kwargs),
    )
    mgr3 = GpuLeaseManager(state_file=state_file, default_ttl_sec=60.0)
    reconciled = await mgr3.reconcile_residency_with_controller(
        lambda dev: query_controller_residency("http://127.0.0.1:9100", device_id=dev)
    )
    assert reconciled["verified"] is True
    assert reconciled["status"] == "LOADED"
    assert reconciled["engine"] == LOCAL_VIDEO_CHANNEL_ID
    assert reconciled["model_id"] == "wan2.1"
    assert mgr3.residency("gpu:0").verified is True
    assert mgr3.residency("gpu:0").status == "LOADED"


def test_video_status_map_fail_closed_for_ambiguous_error_and_timeout():
    """P-4: Ambiguous upstream statuses ('error', 'timeout', 'timed_out') map to 'unknown' to protect GPU leases."""
    from app.services.local_video_provider import _normalize_status

    assert _normalize_status("failed") == "failed"
    assert _normalize_status("cancelled") == "cancelled"
    assert _normalize_status("succeeded") == "succeeded"
    assert _normalize_status("error") == "unknown"
    assert _normalize_status("timeout") == "unknown"
    assert _normalize_status("timed_out") == "unknown"


async def test_sdcpp_lease_persists_protocol_for_fallback_route_resolution(tmp_path, monkeypatch):
    """P-4: sdcpp video lease persists upstream_protocol/api_format so fallback recovery resolves SdCppVideoAdapter."""
    manager = GpuLeaseManager(state_file=tmp_path / "gpu_sdcpp.json", default_ttl_sec=60.0)
    monkeypatch.setattr("app.services.ark.get_gpu_lease_manager", lambda: manager)
    monkeypatch.setattr("app.services.gpu_lease.get_gpu_lease_manager", lambda: manager)
    lease = await manager.acquire_lease(
        task_id="local-video:sdcpp-job-77",
        operation_id="op-sdcpp-77",
        engine=LOCAL_VIDEO_CHANNEL_ID,
        model_id="sd-cpp-local",
        capability="video",
    )
    await manager.bind_upstream_task(
        lease,
        "local-video:sdcpp-job-77",
        "http://127.0.0.1:8090/sdcpp/v1",
        protocol="sdcpp",
        api_format="sdcpp",
    )
    reloaded = GpuLeaseManager(state_file=tmp_path / "gpu_sdcpp.json", default_ttl_sec=60.0)
    persisted = reloaded.lease_for_task("local-video:sdcpp-job-77")
    assert persisted is not None
    assert persisted.upstream_protocol == "sdcpp"
    assert persisted.upstream_api_format == "sdcpp"

    gateway = ArkGateway(settings=Settings(_env_file=None, ark_mock=False))
    monkeypatch.setattr(gateway, "_poll_route", lambda: (_ for _ in ()).throw(RuntimeError("no default route")))
    resolved = gateway._resolve_local_video_route_for_lease(persisted)
    assert resolved.protocol == "sdcpp"
    assert resolved.api_format == "sdcpp"
    assert resolved.base_url == "http://127.0.0.1:8090/sdcpp/v1"
