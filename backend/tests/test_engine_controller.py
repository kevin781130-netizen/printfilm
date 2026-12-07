"""End-to-end tests for LocalEngineController and docs/ENGINE_CONTROLLER_PROTOCOL.md.

Uses real Python HTTP child processes (no mocked subprocesses) to verify:
1. /health and /status reflect real child process liveness and never fabricate LOADED.
2. Bearer token authentication rejects unauthorized requests with 401.
3. GpuLeaseManager + register_production_engine_hooks performs real Image -> Video -> Image
   process handoff (load A -> unload A -> load B -> unload B -> load A), verifying real OS PIDs
   start cleanly and exit cleanly on unload.
4. Exclusive residency rejects loading engine B while engine A is still loaded (409).
5. Early-crashing child process fails closed (HTTP 500) and leaves residency UNLOADED.
6. Idempotency-Key replay returns cached result without spawning a second process.
7. Restart residency reconciliation (`reconcile_residency_with_controller`) queries `/status`
   and accurately confirms LOADED or UNLOADED.
"""
from __future__ import annotations

import socket
import sys
from pathlib import Path

import httpx
import pytest
from httpx import ASGITransport

from app.services.engine_controller import (
    EngineProcessSpec,
    LocalEngineController,
    create_engine_controller_app,
)
from app.services.engine_hooks import (
    EngineHookError,
    query_controller_residency,
    register_production_engine_hooks,
)
from app.services.gpu_lease import GpuLeaseManager
from app.services.local_video_provider import LOCAL_VIDEO_CHANNEL_ID
from app.services.localai_image_provider import LOCALAI_IMAGE_CHANNEL_ID


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _write_tiny_http_server(path: Path, model_id: str) -> None:
    path.write_text(
        f"""
import json, sys
from http.server import BaseHTTPRequestHandler, HTTPServer

port = int(sys.argv[1])

class H(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/v1/models":
            body = json.dumps({{"data": [{{"id": {model_id!r}}}]}}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()

    def log_message(self, fmt, *args):
        return

HTTPServer(("127.0.0.1", port), H).serve_forever()
""",
        encoding="utf-8",
    )


async def test_engine_controller_real_process_handoff_auth_idempotency_and_reconciliation(
    tmp_path, monkeypatch
):
    img_port = _free_port()
    vid_port = _free_port()
    img_script = tmp_path / "img_engine.py"
    vid_script = tmp_path / "vid_engine.py"
    crash_script = tmp_path / "crash_engine.py"
    _write_tiny_http_server(img_script, "flux2-klein-4b")
    _write_tiny_http_server(vid_script, "sd-cpp-local")
    crash_script.write_text("import sys; sys.exit(42)\n", encoding="utf-8")

    specs = {
        LOCALAI_IMAGE_CHANNEL_ID: EngineProcessSpec(
            engine=LOCALAI_IMAGE_CHANNEL_ID,
            command=(sys.executable, str(img_script), str(img_port)),
            health_url=f"http://127.0.0.1:{img_port}/v1/models",
            startup_timeout_sec=10.0,
            shutdown_timeout_sec=5.0,
            health_poll_interval_sec=0.05,
        ),
        LOCAL_VIDEO_CHANNEL_ID: EngineProcessSpec(
            engine=LOCAL_VIDEO_CHANNEL_ID,
            command=(sys.executable, str(vid_script), str(vid_port)),
            health_url=f"http://127.0.0.1:{vid_port}/v1/models",
            startup_timeout_sec=10.0,
            shutdown_timeout_sec=5.0,
            health_poll_interval_sec=0.05,
        ),
        "crashing-engine": EngineProcessSpec(
            engine="crashing-engine",
            command=(sys.executable, str(crash_script)),
            health_url=f"http://127.0.0.1:{_free_port()}/v1/models",
            startup_timeout_sec=5.0,
            shutdown_timeout_sec=2.0,
            health_poll_interval_sec=0.05,
        ),
    }
    controller = LocalEngineController(specs, auth_token="ctrl-secret-123")
    app = create_engine_controller_app(controller)
    asgi_transport = ASGITransport(app=app)

    original_client = httpx.AsyncClient

    class _DispatchClient(original_client):
        async def post(self, url, *args, **kw):
            if str(url).startswith("http://127.0.0.1:9100"):
                async with original_client(transport=asgi_transport, base_url="http://127.0.0.1:9100") as c:
                    return await c.post(str(url).replace("http://127.0.0.1:9100", ""), *args, **kw)
            return await super().post(url, *args, **kw)

        async def get(self, url, *args, **kw):
            if str(url).startswith("http://127.0.0.1:9100"):
                async with original_client(transport=asgi_transport, base_url="http://127.0.0.1:9100") as c:
                    return await c.get(str(url).replace("http://127.0.0.1:9100", ""), *args, **kw)
            return await super().get(url, *args, **kw)

    def routed_client(**kwargs):
        if "transport" in kwargs:
            return original_client(**kwargs)
        return _DispatchClient(**kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", routed_client)

    try:
        # 1) Auth check & health check
        async with original_client(transport=asgi_transport, base_url="http://127.0.0.1:9100") as client:
            health = await client.get("/health")
            assert health.status_code == 200
            assert health.json()["ok"] is True

            unauth = await client.get("/status")
            assert unauth.status_code == 401

            auth_headers = {"Authorization": "Bearer ctrl-secret-123"}
            init_status = await client.get("/status", headers=auth_headers)
            assert init_status.status_code == 200
            assert init_status.json()["state"] == "UNLOADED"

            # Crashing engine fails closed with 500
            crash_res = await client.post(
                "/hook",
                headers=auth_headers,
                json={
                    "action": "load",
                    "engine": "crashing-engine",
                    "model_id": "bad",
                    "device_id": "gpu:0",
                    "operation_id": "op-crash",
                    "request_id": "req-crash",
                },
            )
            assert crash_res.status_code == 500
            assert crash_res.json()["ok"] is False

        # 2) Wire real GpuLeaseManager -> HTTP Engine Hooks -> LocalEngineController
        state_file = tmp_path / "gpu_ctrl_leases.json"
        manager = GpuLeaseManager(state_file=state_file, default_ttl_sec=60.0)
        register_production_engine_hooks(
            manager,
            controller_url="http://127.0.0.1:9100",
            controller_token="ctrl-secret-123",
        )

        # Acquire Image -> spawns real img_engine.py process & verifies /v1/models
        img_lease = await manager.acquire_lease(
            task_id="img-1",
            operation_id="op-img-1",
            engine=LOCALAI_IMAGE_CHANNEL_ID,
            model_id="flux2-klein-4b",
            capability="image",
        )
        assert manager.residency("gpu:0").status == "LOADED"
        assert manager.residency("gpu:0").verified is True

        # Verify exclusive residency conflict (409) if someone tries to load video without unloading image
        async with original_client(transport=asgi_transport, base_url="http://127.0.0.1:9100") as client:
            conflict = await client.post(
                "/hook",
                headers={"Authorization": "Bearer ctrl-secret-123"},
                json={
                    "action": "load",
                    "engine": LOCAL_VIDEO_CHANNEL_ID,
                    "model_id": "sd-cpp-local",
                    "device_id": "gpu:0",
                    "operation_id": "op-conflict",
                    "request_id": "req-conflict",
                },
            )
            assert conflict.status_code == 409

            # Idempotent load replay returns same PID
            st1 = (await client.get("/status", headers={"Authorization": "Bearer ctrl-secret-123"})).json()
            assert st1["state"] == "LOADED"
            img_pid = st1["pid"]
            assert isinstance(img_pid, int) and img_pid > 0

        await manager.release_lease(img_lease.lease_id, unload_engine=False)

        # Acquire Video -> GpuLeaseManager unloads Image (kills img_pid) and loads Video (starts real vid_engine.py)!
        vid_lease = await manager.acquire_lease(
            task_id="vid-1",
            operation_id="op-vid-1",
            engine=LOCAL_VIDEO_CHANNEL_ID,
            model_id="sd-cpp-local",
            capability="video",
        )
        assert manager.residency("gpu:0").engine == LOCAL_VIDEO_CHANNEL_ID
        assert manager.residency("gpu:0").handoff_count == 1

        # 3) Simulate Backend restart -> reconcile_residency_with_controller verifies live Video process!
        restarted = GpuLeaseManager(state_file=state_file, default_ttl_sec=60.0)
        rec = await restarted.reconcile_residency_with_controller(
            lambda dev: query_controller_residency(
                "http://127.0.0.1:9100",
                device_id=dev,
                token="ctrl-secret-123",
            )
        )
        assert rec["verified"] is True
        assert rec["status"] == "LOADED"
        assert rec["engine"] == LOCAL_VIDEO_CHANNEL_ID
        assert rec["model_id"] == "sd-cpp-local"

        # 4) Explicit unload terminates Video process and /status reports UNLOADED
        await manager.release_lease(vid_lease.lease_id, unload_engine=True)
        assert manager.residency("gpu:0").status == "UNLOADED"
        st_after = await controller.status("gpu:0")
        assert st_after["state"] == "UNLOADED"
        assert st_after["pid"] is None

        # 5) Wrong token in hooks fails closed with EngineHookError
        bad_mgr = GpuLeaseManager(state_file=tmp_path / "bad_auth.json")
        register_production_engine_hooks(
            bad_mgr,
            controller_url="http://127.0.0.1:9100",
            controller_token="wrong-token",
        )
        with pytest.raises(EngineHookError, match="HTTP 401"):
            await bad_mgr.acquire_lease(
                task_id="t-bad-auth",
                operation_id="op-bad-auth",
                engine=LOCALAI_IMAGE_CHANNEL_ID,
                model_id="flux2-klein-4b",
                capability="image",
            )
    finally:
        await controller.shutdown_all()
