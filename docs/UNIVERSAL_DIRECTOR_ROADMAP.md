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

UNI-01 text-provider decoupling and management code is implemented; focused CI passed (47 backend tests, admin tests, and production build). Local Model Library release candidate (`scripts/model_library.py`, GGUF inbox, official LM Studio CLI `--symbolic-link` import, and dynamic `LOCAL_TEXT_CATALOG_FILE` multi-model channel routing) is integrated into the existing local text route and verified with unit/integration tests and eight existing LM Studio models in the Agent UI; a newly supplied real GGUF inbox smoke test remains pending. Live cloud API inference remains NOT_RUN. UNI-02A Model Pack Discovery passed 65 focused backend tests; UNI-02B Trusted Strategy Registry passed 100 focused backend tests (run 47377484723); admin tests and production build passed for both. UNI-02C Provider Adapter Protocol is implemented. UNI-02D OpenAI-compatible text adapter is registered and wired into non-streaming and SSE paths through the existing pinned logical route. UNI-02E-A Agent-to-Provider multi-turn tool-loop Mock SSE integration test is implemented; the `MAX_RESPONSE_CHARS` compatibility export was restored. GitHub Actions run [47387990167](https://github.com/kevin781130-netizen/printfilm/actions/runs/47387990167) passed: **125 backend tests**, admin tests, and production build. Live LM Studio/cloud inference and live Agent tool-loop acceptance remain NOT_RUN. UNI-03A LocalAI image adapter passed focused CI (**136 passed, 1 skipped**; Admin tests and production build passed in run [47563662920](https://github.com/kevin781130-netizen/printfilm/actions/runs/47563662920)); it is not runtime-verified. Local video adapter, single GPU Owner/Lease, full image→storyboard→3D previs→video workflow, QC/continuity, MCP integration, and Windows RTX 5090 UAT remain PENDING. All local hardware UAT is intentionally deferred until the engineering backlog is complete. See [UNIVERSAL_DIRECTOR_BACKLOG.md](./UNIVERSAL_DIRECTOR_BACKLOG.md) and [UNIVERSAL_DIRECTOR_MODEL_LIBRARY.md](./UNIVERSAL_DIRECTOR_MODEL_LIBRARY.md) for the consolidated development plan and pending checklist. This roadmap is not proof of runtime compatibility.
