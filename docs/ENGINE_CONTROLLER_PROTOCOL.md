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
