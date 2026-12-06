"""Minimal, authoritative HTTP Engine Controller implementing docs/ENGINE_CONTROLLER_PROTOCOL.md.

Responsibilities:
- Manage real OS process start/health-check/stop for configured local inference engines
  (e.g., localai-image, local-video / sd-server).
- Enforce strict fail-closed responses:
  * NEVER report LOADED unless the child process is alive AND its health_url returns HTTP 2xx.
  * NEVER report UNLOADED unless the child process has actually exited.
- Enforce optional Bearer authentication (`FILMPRINT_ENGINE_HOOK_TOKEN`).
- Enforce request_id / Idempotency-Key deduplication.
- Expose live GPU VRAM telemetry via `nvidia-smi` when available.

Non-responsibilities (owned strictly by GpuLeaseManager / PrintFilm Backend):
- No second GPU lease table.
- No second task scheduler or queue.
"""
from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import shutil
import subprocess
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

logger = logging.getLogger("app.services.engine_controller")


@dataclass(frozen=True)
class EngineProcessSpec:
    """Static launch and health-check specification for one local inference engine."""

    engine: str
    command: tuple[str, ...]
    health_url: str
    cwd: str = ""
    env: dict[str, str] = field(default_factory=dict)
    startup_timeout_sec: float = 120.0
    shutdown_timeout_sec: float = 20.0
    health_poll_interval_sec: float = 0.25
    allowed_models: tuple[str, ...] = ()
    log_file: str = ""

    @classmethod
    def from_dict(cls, engine: str, data: dict[str, Any]) -> "EngineProcessSpec":
        raw_cmd = data.get("command")
        if not isinstance(raw_cmd, list) or not raw_cmd or not all(isinstance(x, str) and x for x in raw_cmd):
            raise ValueError(f"Engine {engine!r} requires a non-empty string list 'command'")
        health_url = str(data.get("health_url") or "").strip()
        if not health_url.startswith(("http://", "https://")):
            raise ValueError(f"Engine {engine!r} requires a valid http(s) 'health_url'")
        raw_env = data.get("env") or {}
        if not isinstance(raw_env, dict):
            raise ValueError(f"Engine {engine!r} 'env' must be a JSON object")
        raw_models = data.get("allowed_models") or []
        return cls(
            engine=engine.strip().casefold(),
            command=tuple(raw_cmd),
            health_url=health_url,
            cwd=str(data.get("cwd") or "").strip(),
            env={str(k): str(v) for k, v in raw_env.items()},
            startup_timeout_sec=max(1.0, float(data.get("startup_timeout_sec", 120.0))),
            shutdown_timeout_sec=max(1.0, float(data.get("shutdown_timeout_sec", 20.0))),
            health_poll_interval_sec=max(0.05, float(data.get("health_poll_interval_sec", 0.25))),
            allowed_models=tuple(str(m).strip() for m in raw_models if str(m).strip()),
            log_file=str(data.get("log_file") or "").strip(),
        )


def query_nvidia_smi() -> dict[str, Any]:
    """Read real GPU name & VRAM usage from nvidia-smi without failing on CPU-only CI runners."""
    exe = shutil.which("nvidia-smi")
    if not exe:
        return {"available": False, "name": "", "memory_used_mib": None, "memory_total_mib": None}
    try:
        proc = subprocess.run(
            [exe, "--query-gpu=name,memory.used,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return {"available": False, "name": "", "memory_used_mib": None, "memory_total_mib": None}
        first_line = proc.stdout.strip().splitlines()[0]
        parts = [p.strip() for p in first_line.split(",")]
        if len(parts) < 3:
            return {"available": False, "name": "", "memory_used_mib": None, "memory_total_mib": None}
        return {
            "available": True,
            "name": parts[0],
            "memory_used_mib": int(float(parts[1])),
            "memory_total_mib": int(float(parts[2])),
        }
    except Exception:  # noqa: BLE001
        return {"available": False, "name": "", "memory_used_mib": None, "memory_total_mib": None}


@dataclass
class _ManagedProcess:
    engine: str
    model_id: str
    device_id: str
    spec: EngineProcessSpec
    proc: subprocess.Popen[Any]
    started_at: float
    log_handle: Any = None


class HookRequest(BaseModel):
    action: str
    engine: str
    model_id: str
    device_id: str = "gpu:0"
    operation_id: str = ""
    request_id: str = Field(default="")


class LocalEngineController:
    """Manages real process lifecycle and health verification for configured local engines."""

    def __init__(
        self,
        specs: dict[str, EngineProcessSpec],
        *,
        auth_token: str = "",
    ) -> None:
        self._specs: dict[str, EngineProcessSpec] = {
            k.strip().casefold(): v for k, v in specs.items()
        }
        self._auth_token = (auth_token or "").strip()
        self._lock = asyncio.Lock()
        self._active: dict[str, _ManagedProcess] = {}
        self._idempotency: dict[str, tuple[int, dict[str, Any]]] = {}

    @property
    def configured_engines(self) -> list[str]:
        return sorted(self._specs.keys())

    def verify_auth(self, authorization: str | None) -> None:
        if not self._auth_token:
            return
        raw = (authorization or "").strip()
        prefix = "Bearer "
        if not raw.startswith(prefix):
            raise HTTPException(status_code=401, detail="UNAUTHORIZED")
        supplied = raw[len(prefix):].strip()
        if not hmac.compare_digest(supplied, self._auth_token):
            raise HTTPException(status_code=401, detail="UNAUTHORIZED")

    async def _probe_health(self, url: str, timeout_sec: float = 3.0) -> bool:
        try:
            async with httpx.AsyncClient(timeout=timeout_sec, trust_env=False) as client:
                resp = await client.get(url)
            return 200 <= resp.status_code < 300
        except Exception:  # noqa: BLE001
            return False

    def _close_log_handle(self, managed: _ManagedProcess) -> None:
        if managed.log_handle is not None:
            try:
                managed.log_handle.close()
            except Exception:  # noqa: BLE001
                pass
            managed.log_handle = None

    async def _terminate_process(self, managed: _ManagedProcess) -> bool:
        proc = managed.proc
        if proc.poll() is not None:
            self._close_log_handle(managed)
            return True

        try:
            proc.terminate()
        except OSError:
            pass

        deadline = time.monotonic() + managed.spec.shutdown_timeout_sec
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                self._close_log_handle(managed)
                return True
            await asyncio.sleep(0.1)

        # Escalate to hard kill (+ Windows process tree kill to guarantee child VRAM release).
        if os.name == "nt":
            try:
                subprocess.run(
                    ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                    capture_output=True,
                    timeout=10,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except Exception:  # noqa: BLE001
                pass
        try:
            proc.kill()
        except OSError:
            pass

        kill_deadline = time.monotonic() + 5.0
        while time.monotonic() < kill_deadline:
            if proc.poll() is not None:
                self._close_log_handle(managed)
                return True
            await asyncio.sleep(0.1)

        exited = proc.poll() is not None
        if exited:
            self._close_log_handle(managed)
        return exited

    async def status(self, device_id: str = "gpu:0") -> dict[str, Any]:
        async with self._lock:
            gpu = query_nvidia_smi()
            managed = self._active.get(device_id)
            if managed is None:
                return {
                    "ok": True,
                    "device_id": device_id,
                    "state": "UNLOADED",
                    "engine": "",
                    "model_id": "",
                    "pid": None,
                    "vram_used_mib": gpu["memory_used_mib"],
                }
            if managed.proc.poll() is not None:
                self._close_log_handle(managed)
                self._active.pop(device_id, None)
                return {
                    "ok": True,
                    "device_id": device_id,
                    "state": "UNLOADED",
                    "engine": "",
                    "model_id": "",
                    "pid": None,
                    "vram_used_mib": gpu["memory_used_mib"],
                }
            healthy = await self._probe_health(managed.spec.health_url)
            if not healthy:
                return {
                    "ok": True,
                    "device_id": device_id,
                    "state": "UNKNOWN",
                    "engine": managed.engine,
                    "model_id": managed.model_id,
                    "pid": managed.proc.pid,
                    "vram_used_mib": gpu["memory_used_mib"],
                }
            return {
                "ok": True,
                "device_id": device_id,
                "state": "LOADED",
                "engine": managed.engine,
                "model_id": managed.model_id,
                "pid": managed.proc.pid,
                "vram_used_mib": gpu["memory_used_mib"],
            }

    async def handle_hook(
        self, req: HookRequest, *, idempotency_key: str = ""
    ) -> tuple[int, dict[str, Any]]:
        action = req.action.strip().casefold()
        engine = req.engine.strip().casefold()
        model_id = req.model_id.strip()
        device_id = (req.device_id or "gpu:0").strip() or "gpu:0"
        request_id = (req.request_id or idempotency_key or "").strip()
        idem_key = (idempotency_key or request_id).strip()

        if action not in {"load", "unload"}:
            return 400, {"ok": False, "error": f"INVALID_ACTION: {req.action!r}"}
        if not engine:
            return 400, {"ok": False, "error": "MISSING_ENGINE"}

        async with self._lock:
            if idem_key and idem_key in self._idempotency:
                return self._idempotency[idem_key]

            if action == "load":
                status_code, body = await self._do_load(
                    engine=engine,
                    model_id=model_id,
                    device_id=device_id,
                    operation_id=req.operation_id,
                    request_id=request_id,
                )
            else:
                status_code, body = await self._do_unload(
                    engine=engine,
                    model_id=model_id,
                    device_id=device_id,
                    operation_id=req.operation_id,
                    request_id=request_id,
                )

            if idem_key and status_code in {200, 201}:
                if len(self._idempotency) >= 256:
                    self._idempotency.pop(next(iter(self._idempotency)))
                self._idempotency[idem_key] = (status_code, body)
            return status_code, body

    async def _do_load(
        self,
        *,
        engine: str,
        model_id: str,
        device_id: str,
        operation_id: str,
        request_id: str,
    ) -> tuple[int, dict[str, Any]]:
        spec = self._specs.get(engine)
        if spec is None:
            return 404, {
                "ok": False,
                "state": "UNCONFIGURED",
                "engine": engine,
                "device_id": device_id,
                "operation_id": operation_id,
                "request_id": request_id,
                "error": f"ENGINE_NOT_CONFIGURED: {engine!r}",
            }
        if spec.allowed_models and model_id and model_id.casefold() not in {
            m.casefold() for m in spec.allowed_models
        }:
            return 400, {
                "ok": False,
                "state": "REJECTED",
                "engine": engine,
                "model_id": model_id,
                "device_id": device_id,
                "operation_id": operation_id,
                "request_id": request_id,
                "error": f"MODEL_NOT_ALLOWED: {model_id!r}",
            }

        existing = self._active.get(device_id)
        if existing is not None:
            if existing.proc.poll() is not None:
                self._close_log_handle(existing)
                self._active.pop(device_id, None)
                existing = None
            elif existing.engine == engine and existing.model_id == model_id:
                if await self._probe_health(existing.spec.health_url):
                    gpu = query_nvidia_smi()
                    return 200, {
                        "ok": True,
                        "state": "LOADED",
                        "action": "load",
                        "engine": engine,
                        "model_id": model_id,
                        "device_id": device_id,
                        "operation_id": operation_id,
                        "request_id": request_id,
                        "pid": existing.proc.pid,
                        "vram_used_mib": gpu["memory_used_mib"],
                    }
                # Stale unhealthy process: clean up before relaunching.
                await self._terminate_process(existing)
                self._active.pop(device_id, None)
            else:
                return 409, {
                    "ok": False,
                    "state": "CONFLICT",
                    "engine": engine,
                    "device_id": device_id,
                    "operation_id": operation_id,
                    "request_id": request_id,
                    "error": f"ANOTHER_ENGINE_LOADED: {existing.engine}:{existing.model_id}",
                }

        proc_env = dict(os.environ)
        proc_env.update(spec.env)
        proc_env["FILMPRINT_ENGINE_NAME"] = engine
        proc_env["FILMPRINT_ENGINE_MODEL_ID"] = model_id
        proc_env["FILMPRINT_ENGINE_DEVICE_ID"] = device_id

        log_handle = None
        stdout_target: Any = subprocess.DEVNULL
        stderr_target: Any = subprocess.STDOUT
        if spec.log_file:
            log_path = Path(spec.log_file)
            log_path.parent.mkdir(parents=True, exist_ok=True)
            log_handle = log_path.open("ab")
            stdout_target = log_handle
            stderr_target = log_handle

        try:
            proc = subprocess.Popen(
                list(spec.command),
                cwd=spec.cwd or None,
                env=proc_env,
                stdout=stdout_target,
                stderr=stderr_target,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception as exc:  # noqa: BLE001
            if log_handle is not None:
                log_handle.close()
            return 500, {
                "ok": False,
                "state": "FAILED",
                "engine": engine,
                "device_id": device_id,
                "operation_id": operation_id,
                "request_id": request_id,
                "error": f"SPAWN_FAILED: {type(exc).__name__}: {exc}",
            }

        managed = _ManagedProcess(
            engine=engine,
            model_id=model_id,
            device_id=device_id,
            spec=spec,
            proc=proc,
            started_at=time.time(),
            log_handle=log_handle,
        )

        deadline = time.monotonic() + spec.startup_timeout_sec
        while time.monotonic() < deadline:
            exit_code = proc.poll()
            if exit_code is not None:
                self._close_log_handle(managed)
                return 500, {
                    "ok": False,
                    "state": "FAILED",
                    "engine": engine,
                    "device_id": device_id,
                    "operation_id": operation_id,
                    "request_id": request_id,
                    "error": f"ENGINE_EXITED_EARLY: returncode={exit_code}",
                }
            if await self._probe_health(spec.health_url):
                self._active[device_id] = managed
                gpu = query_nvidia_smi()
                return 200, {
                    "ok": True,
                    "state": "LOADED",
                    "action": "load",
                    "engine": engine,
                    "model_id": model_id,
                    "device_id": device_id,
                    "operation_id": operation_id,
                    "request_id": request_id,
                    "pid": proc.pid,
                    "vram_used_mib": gpu["memory_used_mib"],
                }
            await asyncio.sleep(spec.health_poll_interval_sec)

        await self._terminate_process(managed)
        return 504, {
            "ok": False,
            "state": "FAILED",
            "engine": engine,
            "device_id": device_id,
            "operation_id": operation_id,
            "request_id": request_id,
            "error": f"ENGINE_HEALTH_TIMEOUT after {spec.startup_timeout_sec}s",
        }

    async def _do_unload(
        self,
        *,
        engine: str,
        model_id: str,
        device_id: str,
        operation_id: str,
        request_id: str,
    ) -> tuple[int, dict[str, Any]]:
        existing = self._active.get(device_id)
        if existing is None:
            gpu = query_nvidia_smi()
            return 200, {
                "ok": True,
                "state": "UNLOADED",
                "action": "unload",
                "engine": engine,
                "model_id": model_id,
                "device_id": device_id,
                "operation_id": operation_id,
                "request_id": request_id,
                "vram_used_mib": gpu["memory_used_mib"],
            }
        if existing.engine != engine:
            return 409, {
                "ok": False,
                "state": "CONFLICT",
                "engine": engine,
                "device_id": device_id,
                "operation_id": operation_id,
                "request_id": request_id,
                "error": f"ENGINE_MISMATCH: loaded={existing.engine!r}, requested_unload={engine!r}",
            }

        exited = await self._terminate_process(existing)
        if not exited:
            return 500, {
                "ok": False,
                "state": "FAILED",
                "engine": engine,
                "device_id": device_id,
                "operation_id": operation_id,
                "request_id": request_id,
                "error": f"ENGINE_TERMINATE_FAILED: pid={existing.proc.pid}",
            }
        self._active.pop(device_id, None)
        # Allow CUDA driver brief moment to reclaim VRAM after OS process exit.
        await asyncio.sleep(0.2)
        gpu = query_nvidia_smi()
        return 200, {
            "ok": True,
            "state": "UNLOADED",
            "action": "unload",
            "engine": engine,
            "model_id": model_id or existing.model_id,
            "device_id": device_id,
            "operation_id": operation_id,
            "request_id": request_id,
            "vram_used_mib": gpu["memory_used_mib"],
        }

    async def shutdown_all(self) -> None:
        async with self._lock:
            for dev, managed in list(self._active.items()):
                await self._terminate_process(managed)
                self._active.pop(dev, None)


def load_specs_from_file(path: Path) -> dict[str, EngineProcessSpec]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    engines_map = raw.get("engines") if isinstance(raw, dict) and isinstance(raw.get("engines"), dict) else raw
    if not isinstance(engines_map, dict):
        raise ValueError("Engine controller config must be a JSON object mapping engine names to specs")
    return {
        name: EngineProcessSpec.from_dict(name, spec_dict)
        for name, spec_dict in engines_map.items()
    }


def create_engine_controller_app(controller: LocalEngineController) -> FastAPI:
    @asynccontextmanager
    async def _lifespan(_app: FastAPI):
        try:
            yield
        finally:
            await controller.shutdown_all()

    app = FastAPI(title="FILMPRINT Engine Controller", version="1.0.0", lifespan=_lifespan)

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {
            "ok": True,
            "service": "filmprint-engine-controller",
            "configured_engines": controller.configured_engines,
            "gpu": query_nvidia_smi(),
        }

    @app.get("/status")
    async def status(
        device_id: str = Query(default="gpu:0"),
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        controller.verify_auth(authorization)
        return await controller.status(device_id=device_id)

    @app.post("/hook")
    async def hook(
        req: HookRequest,
        request: Request,
        authorization: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> JSONResponse:
        controller.verify_auth(authorization)
        code, payload = await controller.handle_hook(
            req,
            idempotency_key=(idempotency_key or request.headers.get("X-Request-Id") or ""),
        )
        return JSONResponse(status_code=code, content=payload)

    return app
