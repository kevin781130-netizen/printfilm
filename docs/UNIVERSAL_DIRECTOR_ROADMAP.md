# Universal Director — development contract

Status: approved roadmap; implementation and runtime acceptance pending.
Upstream baseline: `82a8539fdc6db1dc27075f959d33e16158c0b4c2`.
Development branch: `universal-director`. Keep `main` upstream-sync-only.

## Invariants

- PrintFilm is the single product, project/asset store, canvas, Agent tool registry, logical model router, generation history and task runtime.
- Prefer existing code and supported engine APIs; do not build an inference engine, second scheduler, second Agent, second canvas or second model router.
- Local-first: no required TokenFree, paid API, Docker or ComfyUI. Preserve optional upstream cloud behavior behind explicit configuration; never silently fall back from local to cloud.
- No model weights, credentials, private H3 code or machine paths committed to this public fork. Review provenance and licenses before porting H3 code.
- Windows RTX 5090 is primary local inference target; macOS remote frontend/control remains a target, not an assumed compatibility result. Keep PostgreSQL/Redis initially; native setup is a separate acceptance requirement.
- Sync upstream into main, then merge/test on the development branch. No force push. Prefer additive extensions and small seams at existing routing/strategy/task boundaries.
- Each knife has its own evidence, tests and commit. No claim of live generation from mock tests.

## UNI-01 — local text provider

Reuse app/services/llm_client.py, logical_model_router.py, model_settings.py, model_routing_config.py, schemas_routing.py and printfilm_studio/integration/llm_stream.py.
Audit all TokenFree-only bootstrap, admin-save, overlay, availability, credentials and routing branches. Enable explicit local channel with LM Studio OpenAI-compatible /v1, including optional auth, separate model discovery and correct route pinning. Keep existing TokenFree mode intact when explicitly selected. No credentials sent to unintended hosts; no implicit external requests in local mode.
Gate: saved local configuration survives restart; streaming and nonstreaming requests target the selected local endpoint; agent tool loop works with local LLM; cloud compatibility and negative routing tests pass.

## UNI-02 — discoverable model packs and provider extension

Extend existing MediaModelStrategy/describe(), logical routing, media runtime snapshots and catalog rather than creating parallel registries. Replace fixed strategy tuple with explicit trusted registrations; unknown capabilities fail closed. Add provider protocol for probe/capabilities, submit/poll/cancel, artifact delivery and residency; use existing task handlers and durable provider task IDs. Model folders are data, not executable plugins.
Model root configurable (existing files referenced in place). Suggested subfolders: LLM, Image, Video, 3D, Audio, Vision, Components/{LoRA,VAE,TextEncoders,ControlNet}, Upscale, Interpolation. Each pack may declare schema version, architecture, model ID/revision, relative component paths, hashes, capability/modes/limits, trusted adapter and engine version; no duplicate weight copies.
States: DETECTED, READY, ADAPTER_REQUIRED, MISSING_COMPONENTS, HARDWARE_LIMIT, INCOMPATIBLE. READY requires actual capability-specific smoke test. Unknown architecture requires engine support or reviewed adapter. No auto execution of downloaded code; no arbitrary remote code trust; no automatic large downloads.
Gate: scan fixtures, validate missing and incompatible components, register a second strategy without core/UI edits, pin revision for in-flight jobs.

## UNI-03 — local generation and GPU handoff

Use existing generation handlers and media delivery. First image adapter is implemented against LocalAI's OpenAI-compatible `/v1/images/generations` API. LocalAI documents Stable Diffusion.cpp (`stablediffusion-ggml`) and Diffusers backends; LocalAI is an engine service, not a ComfyUI dependency. A compatible local video engine is still open. H3 remains a candidate, not a hard dependency. SD.cpp, SGLang, Diffusers or official SDK are candidate providers subject to actual format, license, OS and device verification. Reuse H3 residency/guard ideas only after dependency/provenance audit; abstract engine release/load and avoid blind process termination. Serialize heavy GPU leases on one device, reconcile interrupted submissions, release on failure/cancel.
Gate: actual local image and video generation on target hardware without ComfyUI or cloud; no fabricated outputs; prove VRAM handoff and no duplicate jobs. If H3 cannot run within resources, record blocker instead of claiming support.

## UNI-04 — asset -> storyboard -> 3D previs -> video

Reuse existing story asset/shot tools, storyboard, DirectorEditor, scene3d, canvas codec, generationReferences, existing workflow and FFmpeg. Enable director3d node through existing menus and connect the actual saved/exported preview artifacts to each shot. Preserve project/shot/asset identity and revision. Script/idea can precede asset generation. Confirm assets then storyboard then previs then video; changes invalidate dependent results. Keep simple software 3D renderer initially; improve only where evidence demonstrates a missing requirement.
Gate: durable four-stage run, real reference bindings, capability-aware video controls (no unsupported reference video claims), reopen/resume and one-shot regeneration.

## UNI-05 — consistency and QC

Extend original asset version history, continuity checks and task metadata; nine-slot character reference template and selected revision lock only where needed. Reuse portable H3 continuity, media probe and Take Doctor ideas without importing H3 project store or ComfyUI graph engine. Verify output bytes, media metadata and selected references; explicit retake, not uncontrolled repeat.
Gate: same character revision across shots; stale asset handling, wrong media rejection, targeted retake and original outputs preserved.

## UNI-06 — MCP and upstream/model integration

Expose existing agent tool executor/services through MCP (read-only default, explicit write permissions, project-scoped authorization). Add only missing tools for discovery, stage controls and task control. Internal agent and external MCP clients share the same authority and task runtime. Vera may propose isolated model adapters with test evidence; no unattended execution of untrusted code or automatic core modification.
Gate: LM Studio local agent and external MCP client exercise same four-stage workflow; unknown model reports ADAPTER_REQUIRED; adding compatible image/video architecture needs no canvas/core-workflow rewrite; upstream merge regression. Native Windows deployment without Docker and macOS control tested or explicitly blocked.

## Current status

All engineering phases through UNI-06 are implemented and validated on branch `universal-director-resume`:
- **P0 Model Library**: Dynamic `LOCAL_TEXT_CATALOG_FILE` multi-model channel routing, oversized/invalid catalog rejection, saved-default persistence across reloads, and live `lms ls --json` scan (9 local GGUF models) verified. Real newly-dropped GGUF inbox symlink import smoke test remains `EXTERNAL_BLOCKED`.
- **UNI-01 / UNI-02A–E-A**: Live RTX 5090 LM Studio (`qwen4-35b-a3b-uncensored`) probe, non-streaming, SSE streaming, and multi-turn Agent tool-loop acceptance (`test_live_local_agent_acceptance.py`) **PASSED** (`1 passed in 48.18s`). Live cloud API inference remains `EXTERNAL_BLOCKED` (no cloud key supplied).
- **UNI-03A / UNI-03B / UNI-03C / P2-01B-C / P2-05**: LocalAI Image Adapter (`localai-image`) & Local Video Adapters (`local-video` OpenAI-compatible + `SdCppVideoAdapter` for `sd-server` `/sdcpp/v1/vid_gen`) now verify model presence via `/models` and report explicit readiness states (`CONFIGURED | AVAILABLE | READY | UNAVAILABLE | EXTERNAL_BLOCKED`) without claiming unavailable capabilities. `GpuLeaseManager` enforces crash-safe two-phase WAL audit transactions (schema-validated fail-closed), monotonic `state_revision` renewal-race guards, live-peer multi-worker startup recovery barrier (never skipping restart recovery on exited-PID `READY` snapshots), and fail-closed P2-05 engine hooks (`ENGINE_HOOK_NOT_CONFIGURED` when no real controller URL is configured; distinct `load`/`unload` HTTP delegation when configured). Live LocalAI (`:8080`), local video engine (`:8090`), and real RTX 5090 VRAM handoff remain `EXTERNAL_BLOCKED` / `REAL_MACHINE_ONLY`.
- **UNI-04 (Final Convergence hardening)**: `shot_id` allow-list + resolved-path boundary check for previs output; previs SHA256 change marks downstream video stale (old artifacts retained in `previs_history`); `resume_production` validates video↔previs hash/revision; Stage 4 `production_prepare_video` / `production_record_video` exposed on the HTTP MCP endpoint with mandatory ffprobe QC; automatic write-back is now implemented by UNI-07 S1/S2 (below); the formal dispatch entry point is still pending (S3).
- **UNI-04**: Four-stage short-drama production pipeline (`production_pipeline.py` + `director3d` canvas node + software 3D previs PNG renderer) implemented with asset confirmation, storyboard revision locking, capability-aware video bindings, upstream invalidation, reopen/resume, single-shot regeneration, and DB-safe canvas node metadata (`productionAssetId`).
- **UNI-05**: Continuity & QC (`continuity_qc.py`) implemented with nine-slot character reference templates, character revision locking, cross-shot drift audit, strict Media Probe (PNG signature + Pillow pixel decode + FFmpeg/ffprobe codec/fps/first-frame decode + SHA-256), explicit `PASS | FAIL | NOT_RUN | EXTERNAL_BLOCKED` QC states, and bounded targeted retake preserving original outputs.
- **UNI-07 S1/S2 (Production State + Automatic QC Write-back)**: Shot-level video task state machine (`pending/generating/completed/qc_failed/failed/cancelled/stale`) with single-active-task-per-shot exclusion, idempotent strict `record_video_output`, and stale-binding rejection; `production_writeback.py` consumes terminal `studio/tool_video` TaskRuns carrying `payload.production`, runs the automatic QC gate and writes back to the DB-backed canvas with PG transaction + `document_version` CAS + persisted idempotency marker, triggered by executor finalizer hooks and compensated by `scheduler._tick`. Verified on SQLite and real PostgreSQL 16. **Not claimed**: whole engineering completeness — S3 (formal video dispatch with Project Owner billing) and real-machine acceptance remain open.
- **UNI-06**: MCP JSON-RPC 2.0 server (`mcp_server.py`) and admin-authenticated HTTP transport (`POST /api/admin/mcp`) verified end-to-end against DB-backed `PrintfilmStudioCanvasDocument` with read-only default, explicit `allow_write=true`, strict `project_id` scope isolation, `ADAPTER_REQUIRED` reporting for unknown architectures, and zero credential exposure.
- **Validation summary (PRE_REAL_MACHINE_READY — Final Convergence)**:
  - **P2-05A Engine Hooks & Controller**: Strict HTTP controller response contract (`ok===true` + explicit `LOADED`/`UNLOADED`/`RELEASED` + request/device/engine correlation), fail-closed image cancellation/timeout lease retention, restart residency invalidation & controller `/status` reconciliation, `docs/ENGINE_CONTROLLER_PROTOCOL.md`, and minimal real-process `LocalEngineController` (`backend/app/services/engine_controller.py` + `scripts/local_engine_controller.py`).
  - **P2-02 Model Readiness**: Mandatory formal preflight (`verify_readiness=True`) wired into both local image (`_localai_image_once`) and local video (`_local_video_submit`) dispatch with clean lease release on `MODEL_NOT_READY`; `sdcpp` protocol/api_format persisted on leases and validated in `schemas_routing.py`.
  - **P2-06 Artifact / QC**: Fail-closed `NOT_RUN` defaults across `MediaProbeResult`, `QcReport`, and `evaluate_shot_qc(require_media_probe=True)`, `nb_frames`/`format_name` ffprobe verification, formal `record_video_output` QC rejection gate, and MCP `evaluate_shot_qc` tool.
  - **UNI-06 MCP / Admin / Frontend**: Required-argument validation (`-32602`, no `KeyError` 500) + MCP `text` & `structuredContent` output; Admin GPU Lease panel surfaces load failures with retry + residency/audit telemetry; Frontend authoritative `/api/capabilities/runtime-status` client & UI panel wired; GitHub Actions CI covers Backend (30 focused suites), Admin (54 tests + build), and Frontend (347 tests + build).
  - **Remaining Real-Machine Only**: RTX 5090 real FLUX image generation, real video generation, real Image ↔ Video ↔ Image VRAM handoff, real PNG/MP4 Artifact QC, real Project Reopen, real Task Restart Recovery, soak stability, and macOS remote control (`EXTERNAL_BLOCKED`). See [UNIVERSAL_DIRECTOR_BACKLOG.md](./UNIVERSAL_DIRECTOR_BACKLOG.md), [ENGINE_CONTROLLER_PROTOCOL.md](./ENGINE_CONTROLLER_PROTOCOL.md), and [UNIVERSAL_DIRECTOR_MODEL_LIBRARY.md](./UNIVERSAL_DIRECTOR_MODEL_LIBRARY.md).
