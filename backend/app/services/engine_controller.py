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
import math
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
    manifest: str = ""
    profile_id: str = ""
    profile_revision: int = 0
    # managed：Controller 啟停程序；external：使用者自行啟動的 Runtime，只做健康檢查與 free_url 釋放，不終止程序
    mode: str = "managed"
    free_url: str = ""
    busy_url: str = ""
    verify_sha256: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, engine: str, data: dict[str, Any]) -> "EngineProcessSpec":
        mode = str(data.get("mode") or "managed").strip().casefold()
        if mode not in {"managed", "external"}:
            raise ValueError(f"Engine {engine!r} 'mode' must be managed or external")
        raw_cmd = data.get("command") or []
        if mode == "external":
            if raw_cmd:
                raise ValueError(f"Engine {engine!r} external mode must not declare a command")
        elif not isinstance(raw_cmd, list) or not raw_cmd or not all(isinstance(x, str) and x for x in raw_cmd):
            raise ValueError(f"Engine {engine!r} requires a non-empty string list 'command'")
        raw_pins = data.get("verify_sha256") or {}
        if not isinstance(raw_pins, dict) or not all(isinstance(v, str) and len(v) == 64 for v in raw_pins.values()):
            raise ValueError(f"Engine {engine!r} 'verify_sha256' must map paths to SHA256 hex digests")
        for key in ("free_url", "busy_url"):
            value = str(data.get(key) or "").strip()
            if value and not _is_loopback_url(value):
                raise ValueError(f"Engine {engine!r} '{key}' must be a loopback http(s) URL")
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
            manifest=str(data.get("manifest") or "").strip(),
            profile_id=str(data.get("profile_id") or "").strip(),
            profile_revision=int(data.get("profile_revision") or 0),
            mode=mode,
            free_url=str(data.get("free_url") or "").strip(),
            busy_url=str(data.get("busy_url") or "").strip(),
            verify_sha256={str(k): str(v).lower() for k, v in raw_pins.items()},
        )

    def describe(self) -> dict[str, Any]:
        """管理端用的規格描述（不含環境變數）。"""
        return {
            "command": list(self.command), "cwd": self.cwd, "health_url": self.health_url,
            "startup_timeout_sec": self.startup_timeout_sec, "shutdown_timeout_sec": self.shutdown_timeout_sec,
            "allowed_models": list(self.allowed_models), "log_file": self.log_file,
            "manifest": self.manifest, "profile_id": self.profile_id, "profile_revision": self.profile_revision,
            "mode": self.mode, "free_url": self.free_url, "busy_url": self.busy_url,
            "verify_sha256": dict(self.verify_sha256),
        }


def _is_loopback_url(url: str) -> bool:
    from urllib.parse import urlsplit
    import ipaddress

    parsed = urlsplit(url)
    host = (parsed.hostname or "").casefold()
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = host == "localhost"
    return parsed.scheme in {"http", "https"} and loopback and not parsed.username and not parsed.password


def sha256_file(path: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def validate_trusted_runtimes(raw: Any) -> dict[str, dict[str, Any]]:
    """Controller 本機設定的 trusted_runtimes（目前支援 comfyui）：只在啟動時從本機檔案載入，絕不來自 HTTP。

    每項需要絕對路徑的 python 與 entry（入口腳本），兩者必須存在、不是符號連結／Reparse Point、不是 UNC；
    啟動時計算 SHA256；若設定檔提供 python_sha256／entry_sha256，必須一致，否則整項拒絕（fail closed）。
    args 只能是不含路徑的旗標或值；output_dir／input_dir 必須是已存在的本機資料夾。
    """
    from app.services.engines.paths import is_reparse_point

    if raw in (None, {}):
        return {}
    if not isinstance(raw, dict):
        raise ValueError("trusted_runtimes must be a JSON object")
    result: dict[str, dict[str, Any]] = {}
    for kind, item in raw.items():
        if kind != "comfyui" or not isinstance(item, dict):
            raise ValueError(f"trusted_runtimes.{kind} is not supported")
        identity: dict[str, Any] = {}
        for key in ("python", "entry"):
            text = str(item.get(key) or "").strip()
            path = Path(text)
            if not text or not path.is_absolute() or text.startswith(("\\\\", "//")) or ".." in path.parts:
                raise ValueError(f"trusted_runtimes.{kind}.{key} must be an absolute local path")
            if not path.is_file() or is_reparse_point(path) or is_reparse_point(path.parent):
                raise ValueError(f"trusted_runtimes.{kind}.{key} must be an existing regular file")
            digest = sha256_file(path)
            pinned = str(item.get(f"{key}_sha256") or "").strip().lower()
            if pinned and pinned != digest:
                raise ValueError(f"trusted_runtimes.{kind}.{key} SHA256 mismatch")
            identity[key] = str(path)
            identity[f"{key}_sha256"] = digest
        if Path(identity["entry"]).name.casefold() != "main.py":
            raise ValueError(f"trusted_runtimes.{kind}.entry must be ComfyUI main.py")
        args = item.get("args") or []
        if not isinstance(args, list) or not all(isinstance(a, str) and a and ":" not in a and "/" not in a and "\\" not in a for a in args):
            raise ValueError(f"trusted_runtimes.{kind}.args must be path-free strings")
        identity["args"] = list(args)
        for key in ("output_dir", "input_dir"):
            text = str(item.get(key) or "").strip()
            if text:
                path = Path(text)
                if not path.is_absolute() or not path.is_dir() or is_reparse_point(path):
                    raise ValueError(f"trusted_runtimes.{kind}.{key} must be an existing local directory")
                identity[key] = str(path)
        result[kind] = identity
    return result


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


def _valid_vram_used(sample: Any) -> int | None:
    """KNIFE-10 P0-3：僅 available 且 memory_used_mib 為真整數時回傳讀值，否則 None（未知）。"""
    if not isinstance(sample, dict) or not sample.get("available"):
        return None
    used = sample.get("memory_used_mib")
    return used if type(used) is int else None


class _ExternalRuntimeHandle:
    """External 模式的佔位程序物件：Controller 不擁有該程序，poll() 永遠回報仍在執行、pid 不明。"""

    pid = None
    returncode = None

    def poll(self) -> None:
        return None



def check_listen_port_bindable(command: list[str], health_url: str) -> str | None:
    """啟動前確認 Runtime 要監聽的連接埠可以綁定；不可綁定時回傳錯誤碼與說明，否則回傳 None。

    背景：Windows 的 Hyper-V／WinNAT 會保留連接埠範圍（例如 8001–8100），落在其中的連接埠 bind() 會得到
    WinError 10013。sd-server 在這種情況下仍會印出 "listening" 然後以 exit code 0 結束，過去只能看到
    ENGINE_EXITED_EARLY，容易被誤判成記憶體不足。只有命令列確實含有該連接埠時才檢查，避免誤判。
    """
    import errno
    import socket
    from urllib.parse import urlsplit

    try:
        parsed = urlsplit(health_url)
        host, port = (parsed.hostname or ""), parsed.port
    except ValueError:
        return None
    if not port or host not in {"127.0.0.1", "localhost", "::1"} or str(port) not in [str(item) for item in command]:
        return None
    family = socket.AF_INET6 if host == "::1" else socket.AF_INET
    probe = socket.socket(family, socket.SOCK_STREAM)
    try:
        probe.bind(("::1" if host == "::1" else "127.0.0.1", port))
    except OSError as exc:
        code = getattr(exc, "winerror", None) or exc.errno
        if code in (10013, errno.EACCES):
            return (f"ENGINE_PORT_UNBINDABLE: 無法綁定 {host}:{port}（作業系統拒絕存取，Windows 常見原因是連接埠落在保留範圍；"
                    "可用 `netsh int ipv4 show excludedportrange protocol=tcp` 查看），請在 Profile 改用其他連接埠")
        if code in (10048, errno.EADDRINUSE):
            return f"ENGINE_PORT_IN_USE: {host}:{port} 已被其他程序占用，請先關閉該程序或改用其他連接埠"
        return None
    finally:
        probe.close()
    return None


@dataclass
class _ManagedProcess:
    engine: str
    model_id: str
    device_id: str
    spec: EngineProcessSpec
    proc: subprocess.Popen[Any]
    started_at: float
    log_handle: Any = None
    # KNIFE-10 P0-3：load 前實測 VRAM 基線（MiB）；卸載回收驗證以此比對。未知為 None。
    vram_before_load_mib: int | None = None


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
        config_path: Path | None = None,
        browse_roots: list[str] | None = None,
        log_roots: list[str] | None = None,
        registry: Any | None = None,
        trusted_runtimes: dict[str, Any] | None = None,
        vram_poll_interval_sec: float = 0.25,
        vram_reclaim_timeout_sec: float = 10.0,
        vram_reclaim_threshold_mib: int | None = None,
        vram_reclaim_tolerance_mib: int = 512,
        vram_reclaim_min_drop_mib: int = 1,
    ) -> None:
        from app.services.engine_controller_management import derive_browse_roots
        from app.services.engines.paths import AllowedRoots, validate_log_roots

        self._specs: dict[str, EngineProcessSpec] = {
            k.strip().casefold(): v for k, v in specs.items()
        }
        self._auth_token = (auth_token or "").strip()
        self.config_path = config_path
        self.browse_roots = AllowedRoots.from_strings(browse_roots or derive_browse_roots(self._specs))
        # D-01 / D-04：log_roots 與 browse_roots 完全分離，未設定或明確 [] 均為空允許集（fail closed）
        self.log_roots_mode, self.log_roots = validate_log_roots(log_roots)
        self._registry = registry
        # 直譯器型 Runtime（ComfyUI）的受信任身分：只由本機設定提供，啟動時驗證並記錄 SHA256
        self.trusted_runtimes: dict[str, dict[str, Any]] = validate_trusted_runtimes(trusted_runtimes)
        self._lock = asyncio.Lock()
        self._active: dict[str, _ManagedProcess] = {}
        self._idempotency: dict[str, tuple[int, dict[str, Any]]] = {}
        self._trusted_legacy_log_files: dict[str, Path] = {}
        self._trusted_legacy_executables: dict[str, str] = {}
        # KNIFE-10 P0-3 VRAM 回收驗證設定（可配置輪詢/逾時/門檻；非法值 fail-fast）。
        poll = float(vram_poll_interval_sec)
        reclaim_timeout = float(vram_reclaim_timeout_sec)
        if not math.isfinite(poll) or poll <= 0:
            raise ValueError("vram_poll_interval_sec must be positive and finite")
        if not math.isfinite(reclaim_timeout) or reclaim_timeout < 0:
            raise ValueError("vram_reclaim_timeout_sec must be finite and >= 0")
        if vram_reclaim_threshold_mib is not None and (
            type(vram_reclaim_threshold_mib) is not int or vram_reclaim_threshold_mib < 0
        ):
            raise ValueError("vram_reclaim_threshold_mib must be None or an integer >= 0")
        if type(vram_reclaim_tolerance_mib) is not int or vram_reclaim_tolerance_mib < 0:
            raise ValueError("vram_reclaim_tolerance_mib must be an integer >= 0")
        if type(vram_reclaim_min_drop_mib) is not int or vram_reclaim_min_drop_mib < 0:
            raise ValueError("vram_reclaim_min_drop_mib must be an integer >= 0")
        self._vram_poll_interval_sec = poll
        self._vram_reclaim_timeout_sec = reclaim_timeout
        self._vram_reclaim_threshold_mib = vram_reclaim_threshold_mib
        self._vram_reclaim_tolerance_mib = vram_reclaim_tolerance_mib
        self._vram_reclaim_min_drop_mib = vram_reclaim_min_drop_mib
        self._capture_trusted_legacy_entries()

    def _capture_trusted_legacy_entries(self) -> None:
        """從本機啟動載入的受信任 specs 記錄既有 H3 執行檔與單一日誌檔（絕不來自 HTTP 請求）。"""
        from app.services.engines.paths import AllowedRoots, PathAccessError, resolve_log_file

        protected = self.protected_log_targets()
        for slot, spec in self._specs.items():
            if spec.command:
                self._trusted_legacy_executables[slot] = spec.command[0]
            if self.log_roots_mode == "disabled" or not spec.log_file:
                continue
            raw_log = Path(spec.log_file)
            if not raw_log.is_absolute() or len(raw_log.parts) < 3:
                continue
            parent = raw_log.parent
            if not parent.exists() or not parent.is_dir():
                continue
            try:
                resolved = resolve_log_file(
                    AllowedRoots((parent.resolve(strict=True),)),
                    spec.log_file,
                    forbidden_paths=protected,
                )
            except (PathAccessError, OSError):
                continue
            self._trusted_legacy_log_files[slot] = resolved

    def trusted_legacy_log_for(self, engine: str) -> Path | None:
        if self.log_roots_mode == "disabled":
            return None
        return self._trusted_legacy_log_files.get(engine.strip().casefold())

    def trusted_legacy_executable_for(self, engine: str) -> str:
        return self._trusted_legacy_executables.get(engine.strip().casefold(), "")

    def protected_log_targets(self, extra_paths: tuple[str, ...] = ()) -> tuple[Path, ...]:
        """彙整禁止被日誌覆寫的受保護檔案（設定檔、執行檔、模型元件路徑）。"""
        from app.services.engine_controller_management import _PATH_FLAGS

        targets: list[Path] = []
        if self.config_path is not None:
            targets.append(self.config_path)
            targets.append(self.config_path.with_suffix(self.config_path.suffix + ".bak"))
            targets.append(self.config_path.with_suffix(self.config_path.suffix + ".tmp"))
        for spec in self._specs.values():
            if spec.command:
                targets.append(Path(spec.command[0]))
                for idx, token in enumerate(spec.command[:-1]):
                    if token in _PATH_FLAGS:
                        targets.append(Path(spec.command[idx + 1]))
        for identity in getattr(self, "trusted_runtimes", {}).values():
            for key in ("python", "entry"):
                if identity.get(key):
                    targets.append(Path(identity[key]))
        for raw in extra_paths:
            if str(raw or "").strip():
                targets.append(Path(raw))
        return tuple(targets)

    @property
    def engine_registry(self) -> Any:
        """回傳全站唯一的受信任 EngineRegistry（不建立第二個 Registry）。"""
        if self._registry is not None:
            return self._registry
        from app.services.engines.registry import get_engine_registry

        return get_engine_registry()

    @property
    def configured_engines(self) -> list[str]:
        return sorted(self._specs.keys())

    @property
    def management_enabled(self) -> bool:
        """管理端點（改寫啟動規格、瀏覽檔案）只在設定 Token 時開放。"""
        return bool(self._auth_token)

    def describe_specs(self) -> dict[str, Any]:
        return {name: spec.describe() for name, spec in sorted(self._specs.items())}

    def spec_for(self, engine: str) -> EngineProcessSpec | None:
        return self._specs.get(engine.strip().casefold())

    async def replace_spec(self, engine: str, data: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """替換一個引擎的啟動規格；該引擎正在執行且命令不同時拒絕（409），不會中斷推論。"""
        key = engine.strip().casefold()
        try:
            new_spec = EngineProcessSpec.from_dict(key, data)
        except (TypeError, ValueError) as exc:
            return 400, {"ok": False, "code": "INVALID_SPEC", "message": str(exc)[:300]}
        async with self._lock:
            old = self._specs.get(key)
            changed = old is None or old.describe() != new_spec.describe()
            for managed in self._active.values():
                if managed.engine == key and managed.proc.poll() is None and old is not None and old.command != new_spec.command:
                    return 409, {"ok": False, "code": "ENGINE_BUSY", "message": "此引擎正在執行，請先卸載再套用新設定"}
            self._specs[key] = new_spec
        return 200, {"ok": True, "engine": key, "changed": changed, "spec": new_spec.describe()}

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

    async def _wait_for_vram_reclaimed(
        self,
        *,
        used_before_unload_mib: int | None,
        baseline_before_load_mib: int | None,
        pid_alive: Any = None,
        require_pid_exit: bool = False,
    ) -> tuple[bool, dict[str, Any]]:
        """KNIFE-10 P0-3：以實測 VRAM 輪詢取代固定 sleep，逾時或量測失效一律不宣告回收。

        成功條件（任一有效樣本且 pid 條件滿足）：
        1. 設定門檻時：``used <= vram_reclaim_threshold_mib``；
        2. 有 load 前基線時：``used <= baseline + tolerance``；
        3. 否則：``used <= used_before_unload - min_drop``。
        ``query_nvidia_smi`` 失效（available=False / used=None）的樣本永不構成成功；
        逾時內未達條件回 ``(False, last_sample)`` 由呼叫方 fail-closed 處理。
        """
        deadline = time.monotonic() + self._vram_reclaim_timeout_sec
        last_sample: dict[str, Any] = {}
        while True:
            sample = query_nvidia_smi()
            last_sample = sample if isinstance(sample, dict) else {}
            used = _valid_vram_used(last_sample)
            if used is not None:
                pid_ok = (not require_pid_exit) or pid_alive is None or not pid_alive()
                if pid_ok:
                    if self._vram_reclaim_threshold_mib is not None:
                        if used <= self._vram_reclaim_threshold_mib:
                            return True, last_sample
                    elif baseline_before_load_mib is not None:
                        if used <= baseline_before_load_mib + self._vram_reclaim_tolerance_mib:
                            return True, last_sample
                        # 卸載前已在基線帶內且卸載後未增長：本無超額佔用可回收，視為已回收。
                        if (
                            used_before_unload_mib is not None
                            and used_before_unload_mib <= baseline_before_load_mib + self._vram_reclaim_tolerance_mib
                            and used <= used_before_unload_mib
                        ):
                            return True, last_sample
                    elif used_before_unload_mib is not None:
                        if used <= used_before_unload_mib - self._vram_reclaim_min_drop_mib:
                            return True, last_sample
            if time.monotonic() >= deadline:
                return False, last_sample
            await asyncio.sleep(self._vram_poll_interval_sec)

    async def _release_external(self, managed: _ManagedProcess) -> tuple[bool, str]:
        """External Runtime：確認沒有進行中的工作後要求 free_url 卸載模型；絕不終止外部程序。

        KNIFE-10 P0-3：/free 後必須通過 VRAM 回收輪詢驗證（比對 load 前基線/門檻/
        卸載前後落差）才回 True；量測失效回 VRAM_UNKNOWN、逾時未回收回
        VRAM_RECLAIM_UNVERIFIED，呼叫方據此 fail-closed 不宣告完成。
        """
        spec = managed.spec
        try:
            async with httpx.AsyncClient(timeout=10.0, trust_env=False) as client:
                if spec.busy_url:
                    queue = (await client.get(spec.busy_url)).json()
                    if (queue.get("queue_running") or []) or (queue.get("queue_pending") or []):
                        return False, "EXTERNAL_RUNTIME_BUSY"
                used_before_free = _valid_vram_used(query_nvidia_smi())
                if spec.free_url:
                    resp = await client.post(spec.free_url, json={"unload_models": True, "free_memory": True})
                    if resp.status_code >= 400:
                        return False, f"EXTERNAL_FREE_FAILED: HTTP {resp.status_code}"
        except Exception as exc:  # noqa: BLE001
            return False, f"EXTERNAL_FREE_FAILED: {type(exc).__name__}"
        reclaimed, sample = await self._wait_for_vram_reclaimed(
            used_before_unload_mib=used_before_free,
            baseline_before_load_mib=managed.vram_before_load_mib,
            require_pid_exit=False,  # 外部程序依法存活，只驗 VRAM 回收
        )
        if not reclaimed:
            if _valid_vram_used(sample) is None:
                return False, "VRAM_UNKNOWN: nvidia-smi unavailable; cannot verify VRAM reclaim after /free"
            return False, (
                "VRAM_RECLAIM_UNVERIFIED: VRAM did not return to baseline/threshold after /free "
                f"(last_used_mib={sample.get('memory_used_mib')})"
            )
        return True, ""

    async def _terminate_process(self, managed: _ManagedProcess) -> bool:
        if managed.spec.mode == "external":
            return True  # 不擁有外部程序：交由 _do_unload 以 free_url 釋放模型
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
                "external": managed.spec.mode == "external",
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
                # KNIFE-10 P0-2：終止失敗必須 fail-closed，絕不刪除 _active 並啟動新程序。
                terminated = await self._terminate_process(existing)
                if not terminated:
                    return 500, {
                        "ok": False,
                        "state": "FAILED",
                        "engine": engine,
                        "model_id": model_id,
                        "device_id": device_id,
                        "operation_id": operation_id,
                        "request_id": request_id,
                        "error": f"ENGINE_TERMINATE_FAILED: pid={existing.proc.pid}",
                    }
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

        if spec.mode == "external":
            vram_before_load = _valid_vram_used(query_nvidia_smi())  # KNIFE-10 P0-3 回收基線
            if not await self._probe_health(spec.health_url):
                return 503, {
                    "ok": False,
                    "state": "FAILED",
                    "engine": engine,
                    "device_id": device_id,
                    "operation_id": operation_id,
                    "request_id": request_id,
                    "error": "EXTERNAL_RUNTIME_UNAVAILABLE: 外部 Runtime 未啟動或健康檢查失敗",
                }
            self._active[device_id] = _ManagedProcess(engine=engine, model_id=model_id, device_id=device_id, spec=spec,
                                                      proc=_ExternalRuntimeHandle(), started_at=time.time(),  # type: ignore[arg-type]
                                                      vram_before_load_mib=vram_before_load)
            gpu = query_nvidia_smi()
            return 200, {
                "ok": True, "state": "LOADED", "action": "load", "engine": engine, "model_id": model_id,
                "device_id": device_id, "operation_id": operation_id, "request_id": request_id,
                "pid": None, "external": True, "vram_used_mib": gpu["memory_used_mib"],
            }

        for raw_path, expected in spec.verify_sha256.items():
            # 啟動前重新核對受信任 Runtime 的 SHA256（避免啟動後被替換）
            try:
                actual = await asyncio.to_thread(sha256_file, Path(raw_path))
            except OSError:
                actual = ""
            if actual != expected:
                return 500, {
                    "ok": False,
                    "state": "FAILED",
                    "engine": engine,
                    "device_id": device_id,
                    "operation_id": operation_id,
                    "request_id": request_id,
                    "error": f"RUNTIME_INTEGRITY_FAILED: {Path(raw_path).name}",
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
            from app.services.engines.paths import PathAccessError, open_safe_log_file

            try:
                log_handle = open_safe_log_file(
                    self.log_roots,
                    spec.log_file,
                    trusted_legacy_path=self.trusted_legacy_log_for(engine),
                    forbidden_paths=self.protected_log_targets(),
                )
            except (PathAccessError, OSError) as exc:
                code = getattr(exc, "code", type(exc).__name__)
                return 500, {
                    "ok": False,
                    "state": "FAILED",
                    "engine": engine,
                    "device_id": device_id,
                    "operation_id": operation_id,
                    "request_id": request_id,
                    "error": f"INVALID_LOG_FILE_PATH: {code}",
                }
            stdout_target = log_handle
            stderr_target = log_handle

        vram_before_load = _valid_vram_used(query_nvidia_smi())  # KNIFE-10 P0-3 回收基線（啟動前實測）

        port_problem = check_listen_port_bindable(list(spec.command), spec.health_url)
        if port_problem:
            if log_handle is not None:
                log_handle.close()
            return 500, {"ok": False, "state": "FAILED", "engine": engine, "device_id": device_id,
                         "operation_id": operation_id, "request_id": request_id, "error": port_problem}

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
            vram_before_load_mib=vram_before_load,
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
            if _valid_vram_used(gpu) is None:
                # KNIFE-10 P0-3：量測失效時不得宣告 UNLOADED（fail-closed）。
                return 503, {
                    "ok": False,
                    "state": "UNKNOWN",
                    "action": "unload",
                    "engine": engine,
                    "model_id": model_id,
                    "device_id": device_id,
                    "operation_id": operation_id,
                    "request_id": request_id,
                    "error": "VRAM_UNKNOWN: nvidia-smi unavailable; cannot verify unloaded VRAM state",
                }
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

        if existing.spec.mode == "external":
            released, error = await self._release_external(existing)
            if not released:
                return 409 if error == "EXTERNAL_RUNTIME_BUSY" else 500, {
                    "ok": False,
                    "state": "FAILED",
                    "engine": engine,
                    "device_id": device_id,
                    "operation_id": operation_id,
                    "request_id": request_id,
                    "error": error,
                }
            self._active.pop(device_id, None)
            gpu = query_nvidia_smi()
            # RELEASED：外部 Runtime 已卸載模型，但程序（與其 CUDA context）仍在；回報實際 VRAM，不宣稱程序已結束
            return 200, {
                "ok": True,
                "state": "RELEASED",
                "action": "unload",
                "engine": engine,
                "model_id": model_id or existing.model_id,
                "device_id": device_id,
                "operation_id": operation_id,
                "request_id": request_id,
                "external": True,
                "process_terminated": False,
                "vram_used_mib": gpu["memory_used_mib"],
            }

        used_before_unload = _valid_vram_used(query_nvidia_smi())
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
        # KNIFE-10 P0-3：程序退出後以實測 VRAM 輪詢驗證回收（取代固定 sleep 0.2）；
        # 未通過驗證絕不刪除 _active、絕不宣告 UNLOADED，保留條目供重試卸載核對。
        reclaimed, sample = await self._wait_for_vram_reclaimed(
            used_before_unload_mib=used_before_unload,
            baseline_before_load_mib=existing.vram_before_load_mib,
            pid_alive=lambda: existing.proc.poll() is None,
            require_pid_exit=True,
        )
        if not reclaimed:
            unverified = (
                "VRAM_UNKNOWN: nvidia-smi unavailable; cannot verify VRAM reclaim after process exit"
                if _valid_vram_used(sample) is None
                else (
                    "VRAM_RECLAIM_UNVERIFIED: VRAM did not return to baseline/threshold after process "
                    f"exit (last_used_mib={sample.get('memory_used_mib')})"
                )
            )
            return 500, {
                "ok": False,
                "state": "FAILED",
                "engine": engine,
                "model_id": model_id,
                "device_id": device_id,
                "operation_id": operation_id,
                "request_id": request_id,
                "error": unverified,
            }
        self._active.pop(device_id, None)
        return 200, {
            "ok": True,
            "state": "UNLOADED",
            "action": "unload",
            "engine": engine,
            "model_id": model_id or existing.model_id,
            "device_id": device_id,
            "operation_id": operation_id,
            "request_id": request_id,
            "vram_used_mib": sample.get("memory_used_mib"),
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
        if not name.startswith("_") and name not in {"browse_roots", "log_roots", "trusted_runtimes"}
    }


def load_browse_roots_from_file(path: Path) -> list[str]:
    """設定檔可選的 browse_roots（字串陣列）：允許瀏覽與引用模型檔案的根目錄。"""
    raw = json.loads(path.read_text(encoding="utf-8"))
    roots = raw.get("browse_roots") if isinstance(raw, dict) else None
    return [str(item) for item in roots] if isinstance(roots, list) else []


def load_trusted_runtimes_from_file(path: Path) -> dict[str, Any] | None:
    """設定檔可選的 trusted_runtimes（只從本機檔案讀取）。"""
    raw = json.loads(path.read_text(encoding="utf-8"))
    value = raw.get("trusted_runtimes") if isinstance(raw, dict) else None
    return value if isinstance(value, dict) else None


def load_log_roots_from_file(path: Path) -> list[str] | None:
    """設定檔可選的 log_roots：
    - 鍵不存在：回傳 None（未設定，絕不退回 browse_roots）。
    - 明確 []：回傳 []（明確停用自訂日誌，fail closed）。
    - 非 list：拋出 ValueError（非法設定，fail closed）。
    """
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or "log_roots" not in raw or raw["log_roots"] is None:
        return None
    roots = raw["log_roots"]
    if not isinstance(roots, list):
        raise ValueError("Engine controller config 'log_roots' must be a JSON array of directory paths")
    return [item for item in roots]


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
            "management": {"enabled": controller.management_enabled, "browse_roots": len(controller.browse_roots.roots)},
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

    from app.services.engine_controller_management import register_management_routes

    register_management_routes(app, controller)
    return app
