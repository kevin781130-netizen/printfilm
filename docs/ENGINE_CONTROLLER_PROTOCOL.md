# FILMPRINT Engine Controller Protocol (P2-05A)

## 1. Purpose & Authority Boundary

The **Engine Controller** is a minimal, stateless-as-possible HTTP adapter sitting behind `FILMPRINT_ENGINE_HOOK_URL` that executes real OS process / GPU VRAM load and unload lifecycle transitions for local inference engines (`localai-image`, `local-video`).

Authority boundaries:
- **Single GPU Lease Authority**: `backend/app/services/gpu_lease.py` (`GpuLeaseManager`) owns all GPU locks, handoff sequencing, lease TTLs, and restart recovery.
- **No Second Scheduler / No Second Lease Manager**: The Engine Controller MUST NOT implement task queues, job schedulers, or a second lease table. It only executes explicit `load` / `unload` / `status` commands and reports verifiable runtime state.
- **No Silent No-op**: The Engine Controller MUST NEVER report `"ok": true, "state": "LOADED"` without a live, health-verified process, and MUST NEVER report `"ok": true, "state": "UNLOADED"` while the managed engine process is still running.

---

## 2. Authentication & Security

- Optional shared secret via environment variable `FILMPRINT_ENGINE_HOOK_TOKEN`.
- When configured on the controller, every `POST /hook` and `GET /status` request MUST include:
  ```http
  Authorization: Bearer <FILMPRINT_ENGINE_HOOK_TOKEN>
  ```
- Tokens MUST NEVER be placed inside JSON request or response bodies or logged in plaintext.
- Controller compares tokens in constant time (`hmac.compare_digest`) and returns `401 Unauthorized` with `{"ok": false, "error": "UNAUTHORIZED"}` on mismatch.
- Bind to `127.0.0.1` by default unless explicitly isolated behind a trusted local network.

---

## 3. Endpoints

### 3.1 `GET /health`
Returns controller liveness and optional GPU VRAM telemetry (from `nvidia-smi` when available).

Response (`200 OK`):
```json
{
  "ok": true,
  "service": "filmprint-engine-controller",
  "configured_engines": ["localai-image", "local-video"],
  "gpu": {
    "available": true,
    "name": "NVIDIA GeForce RTX 5090",
    "memory_used_mib": 1024,
    "memory_total_mib": 32607
  }
}
```

### 3.2 `GET /status?device_id=gpu:0`
Authoritative residency inspection used by `GpuLeaseManager.reconcile_residency_with_controller()` after Backend restart.

Response (`200 OK`) when a verified engine process is alive and healthy:
```json
{
  "ok": true,
  "device_id": "gpu:0",
  "state": "LOADED",
  "engine": "local-video",
  "model_id": "sd-cpp-local",
  "pid": 12345,
  "vram_used_mib": 19200
}
```

Response (`200 OK`) when no engine is loaded (or after a managed process exited):
```json
{
  "ok": true,
  "device_id": "gpu:0",
  "state": "UNLOADED",
  "engine": "",
  "model_id": "",
  "pid": null,
  "vram_used_mib": 512
}
```

If `/status` is unreachable, returns non-200, invalid JSON, `ok !== true`, or an unrecognized state, Backend MUST leave residency as `UNKNOWN` (`verified=false`) and MUST NOT release any active GPU lease.

### 3.3 `POST /hook`
Executes an explicit `load` or `unload` transition for one local engine on a GPU device.

Request Headers:
- `Content-Type: application/json`
- `Idempotency-Key: <request_id>`
- `X-Request-Id: <request_id>`
- `Authorization: Bearer <token>` (when configured)

Request Body:
```json
{
  "action": "load",
  "engine": "local-video",
  "model_id": "sd-cpp-local",
  "device_id": "gpu:0",
  "operation_id": "op-1234",
  "request_id": "req-9f8e7d6c5b4a3210"
}
```

| Field | Type | Required | Description |
|---|---|---|---|
| `action` | `"load" \| "unload"` | Yes | Explicit transition to execute |
| `engine` | `string` | Yes | Engine channel identifier (e.g. `localai-image`, `local-video`) |
| `model_id` | `string` | Yes | Target upstream model identifier |
| `device_id` | `string` | Yes | Logical GPU identifier (default `gpu:0`) |
| `operation_id` | `string` | Yes | Correlated PrintFilm operation ID |
| `request_id` | `string` | Yes | Unique per-request ID matching `Idempotency-Key` |

#### Strict Success Response Contract (`200 OK` or `201 Created` ONLY)
HTTP `204 No Content`, empty body, `{}`, `{"ok": true}` without `state`, or mismatched IDs are **strictly rejected** by `backend/app/services/engine_hooks.py` (`EngineHookError`).

For `action == "load"`:
```json
{
  "ok": true,
  "state": "LOADED",
  "action": "load",
  "engine": "local-video",
  "model_id": "sd-cpp-local",
  "device_id": "gpu:0",
  "operation_id": "op-1234",
  "request_id": "req-9f8e7d6c5b4a3210",
  "pid": 12345,
  "vram_used_mib": 19200
}
```

For `action == "unload"`:
```json
{
  "ok": true,
  "state": "UNLOADED",
  "action": "unload",
  "engine": "local-video",
  "model_id": "sd-cpp-local",
  "device_id": "gpu:0",
  "operation_id": "op-1234",
  "request_id": "req-9f8e7d6c5b4a3210",
  "vram_used_mib": 512
}
```
(`state` for `unload` MUST be `"UNLOADED"` or `"RELEASED"`.)

---

## 4. Idempotency, Timeout, Cancellation & Error Semantics

1. **Idempotency**: Repeating the same `Idempotency-Key` / `request_id` returns the cached terminal result without spawning duplicate engine processes.
2. **Exclusive Residency**: Calling `load` for engine B while engine A is still loaded on the same `device_id` returns `409 Conflict` (`{"ok": false, "error": "ANOTHER_ENGINE_LOADED"}`). `GpuLeaseManager` always calls `unload(A)` before `load(B)`.
3. **Timeout**: Backend does NOT blindly retry `POST /hook` on `httpx.TimeoutException` (only bounded retry on connection-level `httpx.RequestError`). If a `load` hook times out, `GpuLeaseManager` aborts the reservation without marking residency `LOADED`. If an `unload` hook times out or fails, `GpuLeaseManager` preserves the original lease ownership and residency fail-closed.
4. **Error Responses**:
   - `400 Bad Request`: invalid action or missing required fields
   - `401 Unauthorized`: invalid/missing bearer token
   - `404 Not Found`: engine not configured in controller manifest
   - `409 Conflict`: another engine is still active on `device_id`
   - `500 Internal Server Error`: process crashed before becoming healthy, or failed to terminate
   - `504 Gateway Timeout`: engine process did not pass health probe within `startup_timeout_sec`

---

## 5. Reference Implementation

- Service core: `backend/app/services/engine_controller.py`
- Standalone launcher: `scripts/local_engine_controller.py`
- Backend hook client: `backend/app/services/engine_hooks.py`
- Integration tests: `backend/tests/test_engine_controller.py`

---

## 6. Management API (Unified Engine Architecture, 2026-12)

Added so the admin "模型管理" page can manage model paths **without a second controller**. The same process,
GPU Lease authority and `/hook` lifecycle are reused; these endpoints only read/replace launch specs and browse files.

Security rules (all management endpoints):
- Enabled **only when the controller has a token** (`FILMPRINT_ENGINE_HOOK_TOKEN` / `--token`). Without a token they return
  `403 {"detail":{"code":"MANAGEMENT_DISABLED"}}`; `/hook`, `/status`, `/health` behave exactly as before.
- Same `Authorization: Bearer <token>` check as `/status` (`401` on mismatch).
- File access is limited to **browse roots**: `--browse-root` (repeatable), `"browse_roots"` in the config file, the
  `--model-root`, or — when none are given — the top-level folders of paths already in the config (system folders excluded).
  Paths must be absolute; `..` traversal and symlinks escaping the roots are rejected (`PATH_OUTSIDE_ROOTS`).
- The **controller builds argv itself** from a trusted runtime driver (`backend/app/services/engines/runtimes.py`) plus the
  Model Manifest and Profile. Clients never send a raw command line. Host is loopback-only.
- **Trusted Manifest only (Security Knife 01, F-05).** The Manifest is resolved from the controller's local
  `EngineRegistry` by `(profile.manifest_id, profile.manifest_version)`. The `manifest` field in the request body is optional;
  if present it must equal the registered Manifest exactly, otherwise `MANIFEST_TAMPERED`. Unknown, `test_only` or
  wrong-version Manifests return `MANIFEST_NOT_TRUSTED`.
- **Executable / cwd / arguments (R-01).** Being inside a browse root does not make a file trusted:
  - `runtime.executable` must have a file name on the driver allowlist (`sd-server.exe` / `sd-server` for `sdcpp-server`), or the
    Manifest's `runtime.allowed_executables`. Interpreters and shells (python, cmd, powershell, bash, node, …) are always
    refused (`EXECUTABLE_FORBIDDEN`); with no allowlist the result is `EXECUTABLE_ALLOWLIST_EMPTY`. The executable already
    present in the controller's local config at start-up stays trusted.
  - `runtime.working_dir` may only be the folder that contains the validated executable (`WORKING_DIR_NOT_TRUSTED`).
  - `runtime.extra_args` may only use flags declared in the Manifest's `runtime.allowed_extra_args` (default: none);
    values may not contain `:` or look like file names (`EXTRA_ARG_NOT_ALLOWED`).
  - Free-text options (`type: string`) may not start with `-`, contain `:` or look like file names (`OPTION_VALUE_NOT_ALLOWED`).
- **Log files (D-01–D-04).** Log locations are a separate trust boundary from browse roots:
  - `--log-root` (repeatable) or `"log_roots"` in the config file. Missing key / not given = **unset**; `[]` = **disabled**;
    anything that is not a list of absolute, existing, non-reparse, non-system directories is rejected at start-up.
    Log roots **never** fall back to browse roots or model roots.
  - Unset: only the exact `log_file` already present in the controller's local config at start-up is trusted (so an imported
    H3 profile keeps its log). Disabled: no log file at all. Any other location must be inside a configured log root.
  - The target must end in `.log` or `.txt`; ADS (`name:stream`), `..`, relative paths, reserved device names,
    directories, symlinks/junctions/reparse points (target or any parent), existing binaries (GGUF/PE/ZIP/ELF/pickle headers),
    hard-linked files and protected files (config, executable, model components) are refused.
  - `_do_load` re-validates before spawning. On Windows the parent folder is opened first with
    `FILE_FLAG_OPEN_REPARSE_POINT` (which also stops it from being renamed or replaced), its final path and root are checked
    through the handle, and only then is the log opened for append and checked again through its own handle. A failure
    returns `500 INVALID_LOG_FILE_PATH: <reason>` and no process is started.

| Endpoint | Purpose |
| --- | --- |
| `GET /engines` | Configured slots with `command`, `health_url`, `cwd`, `log_file`, `allowed_models`, `manifest`, `profile_id`, `profile_revision` |
| `PUT /engines/{slot}` body `{profile, manifest?}` | Validate every component path (exists, kind, extension, GGUF/safetensors header) inside browse roots, build the launch spec, replace it in memory and persist atomically to the config file (previous file kept as `*.bak`; unknown top-level keys preserved). `409 ENGINE_BUSY` if that engine is running with a different command. Errors: `INVALID_PAYLOAD`, `MANIFEST_NOT_TRUSTED`, `MANIFEST_TAMPERED`, `MANIFEST_MISMATCH`, `SLOT_MISMATCH`, `RUNTIME_DRIVER_REQUIRED`, `EXECUTABLE_NOT_ALLOWED`, `EXECUTABLE_FORBIDDEN`, `EXECUTABLE_ALLOWLIST_EMPTY`, `WORKING_DIR_NOT_TRUSTED`, `EXTRA_ARG_NOT_ALLOWED`, `OPTION_VALUE_NOT_ALLOWED`, `PATH_VALIDATION_FAILED` (when only the log path fails, `detail.reason` carries the cause, e.g. `NO_ALLOWED_ROOTS`, `LOG_EXTENSION_NOT_ALLOWED`), `LAUNCH_SPEC_INVALID` |
| `GET /fs/list?path=&extensions=.gguf,.safetensors` | List a folder inside the roots (empty `path` lists the roots); max 500 entries |
| `POST /fs/validate` body `{profile, manifest?}` | Per-component status: `OK`, `NOT_SET`, `PATH_NOT_FOUND`, `PATH_OUTSIDE_ROOTS`, `KIND_MISMATCH`, `EXTENSION_MISMATCH`, `FORMAT_MISMATCH`, … |

`GET /health` additionally returns `"management": {"enabled": bool, "browse_roots": <count>}`.

`--read-only-config` keeps changes in memory only (nothing written to disk). The start-up line prints the log roots mode
(`unset`, `disabled` or `configured`).

Backend side: `backend/app/services/engines/` (manifest, registry, adapters, runtimes, profile store, ops) and
`backend/app/api/admin/engines.py` (`/api/admin/engines/*`). Tests: `backend/tests/test_unified_engine_architecture.py`,
`backend/tests/test_engine_controller_security.py`, `backend/tests/test_engine_controller_security_remediation.py`.

## 7. ComfyUI trusted runtime and External mode (2026-12-09)

ComfyUI is a Python application, so it cannot use the executable allowlist: interpreters stay forbidden for every
request-supplied profile (R-01 unchanged). Instead the controller accepts **one locally configured identity**:

```json
"trusted_runtimes": {
  "comfyui": {
    "python": "<absolute path to the ComfyUI python.exe>",
    "entry": "<absolute path to ComfyUI main.py>",
    "python_sha256": "<optional pin>", "entry_sha256": "<optional pin>",
    "args": ["--disable-all-custom-nodes", "--whitelist-custom-nodes", "<node>", "--offline"],
    "output_dir": "<FILMPRINT-owned folder>", "input_dir": "<FILMPRINT-owned folder>"
  }
}
```

- Read **only from the controller config file at start-up** (never from HTTP). Both files must be absolute, local (no UNC),
  regular (no symlink/junction/reparse point), `entry` must be `main.py`; SHA256 is computed at start-up and must match the
  optional pins. `args` must be path-free. Invalid identity → controller refuses to start.
- `PUT /engines/localai-image` with a `comfyui` Manifest builds `python -s main.py --listen 127.0.0.1 --port <port>
  --disable-auto-launch <identity args> --output-directory … --input-directory … <manifest-allowed extra_args>`;
  `cwd` = folder of `main.py`. `runtime.executable` in the profile must be empty or equal to the identity python
  (`EXECUTABLE_NOT_TRUSTED_RUNTIME`); with no identity configured: `TRUSTED_RUNTIME_NOT_CONFIGURED`.
- The spec carries `verify_sha256`; `_do_load` re-hashes both files right before `Popen` and returns
  `500 RUNTIME_INTEGRITY_FAILED` (no process) on mismatch.

**External mode** (`profile.runtime.mode = "external"`, spec `mode: "external"`, empty `command`): for a ComfyUI the user runs
themselves. `load` only probes `health_url` (`503 EXTERNAL_RUNTIME_UNAVAILABLE` if down) and reports
`LOADED` with `pid: null, external: true`. `unload` never terminates the process: it checks `busy_url` (`/queue`) is empty
(`409 EXTERNAL_RUNTIME_BUSY` otherwise), POSTs `free_url` (`/free` with `unload_models` + `free_memory`) and answers
`RELEASED` with `process_terminated: false` and the **measured** VRAM; it never claims the GPU is empty. `free_url`/`busy_url`
must be loopback.

Real-machine evidence (RTX 5090): see [FILMPRINT_AI_ENGINE_FINAL_ACCEPTANCE.md](./FILMPRINT_AI_ENGINE_FINAL_ACCEPTANCE.md) §3.
Tests: `backend/tests/test_comfyui_runtime.py`, `backend/tests/test_comfyui_provider.py`.

## 8. Listen-port precheck (2026-12-09, Round 02)

Before `Popen`, `_do_load` calls `check_listen_port_bindable(command, health_url)`: it takes the `--listen-port`/`--port`
from the command (falling back to the health URL) and tries to bind `127.0.0.1:<port>`. If the OS refuses, no process is
started and the controller answers `500 ENGINE_PORT_UNBINDABLE: …` with the reason (access denied → typically a Windows
**excluded TCP port range**, e.g. 8001–8100 on the UAT host: `netsh int ipv4 show excludedportrange protocol=tcp`; address in
use → another process owns it). Remedy: change the profile port (and the matching channel URL), e.g. H3 on `18090`.
Why: sd-server on a reserved port prints "listening" and exits 0, which previously surfaced only as `ENGINE_EXITED_EARLY`
and was misdiagnosed as a RAM shortage. Tests: `tests/test_engine_controller_port_check.py`.
