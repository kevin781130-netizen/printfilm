# FILMPRINT Smart Model Router — implementation contract

Status: PLANNED, not runtime accepted.
Base: 0b28ec2d3dff37b0a842d33108a1fecd6131b936
Keep S6 and existing production gates unchanged.

## Donor candidates
- LocalAI (MIT): https://github.com/mudler/LocalAI — core/gallery/resolve_variant.go, SelectVariant; review hardware fit, backend compatibility and deterministic ranking. Pin and audit the donor commit, preserve notices before porting any code. Go code is a reference for a small Python adaptation, not a new service.
- ComfyUI (GPL-3.0): https://github.com/Comfy-Org/ComfyUI — comfy/model_detection.py and comfy/supported_models.py; use as an external engine, via a documented adapter, for architecture and component validation. No source vendoring before license review.
- Stability Matrix (AGPL-3.0): https://github.com/LykosAI/StabilityMatrix — optional external model library; shared paths and metadata only until integration contract verified.
- RouteLLM (Apache-2.0): https://github.com/lm-sys/RouteLLM — optional later text quality/cost routing, not required for media or first machine acceptance.

## Single authority
Extend backend/app/services/logical_model_router.py, model_pack_discovery.py, media_models/registry.py, and existing catalog and provider interfaces. Reuse the existing GPU Lease Manager and Engine Controller. No parallel scheduler, catalog, billing system, or provider router.

## Selection modes
Manual: exact user-selected model ID, optional compatible LoRA IDs and strengths; never silently substitute.
Auto: select among authorized, configured, available candidates for the exact task (text, T2I, I2I, T2V, I2V, audio, etc., only when supported by an adapter). Filter capability, required components, trusted adapter, base family and LoRA compatibility, engine readiness, resource fit, user policy and licensing constraints if configured. Unknown evidence is not a positive match. Rank eligible models by user-selected Quality/Balanced/Speed preference and measured task-specific evidence; no invented quality scores. Prefer local when local-only; no cloud fallback without explicit policy/authorization. If no candidate passes, explain the blocker. Pin the final model and component configuration with the task before dispatch, including audit reason; use current GPU Lease for any load or handoff. Revalidate on dispatch.

## User interface
Extend existing selectors and project settings, not a new workbench. Show Auto / Manual, capability-specific base models, compatible LoRA selection (multiple only if adapter supports it), strength where supported, missing components, readiness and reason. Show selected model before dispatch and actual model after dispatch. Keep local paths and secrets out of general user API responses. Host-side library root changes must be privileged and validated. Preserve existing selections; no automatic migration or weight copy. A detected file is not a runnable model. Unsupported adapter, unknown compatibility, and missing components remain visible as disabled inventory, not dispatchable choices.

## Order
1. Read current contracts and audit exact donor code, revisions, licenses and dependencies. Implement the thinnest deterministic selection policy in existing routing.
2. Extend existing model catalog and project selection persistence; expose only authorized opaque IDs. Implement manual/auto UI and LoRA controls.
3. Bind actual provider dispatch to selected model and LoRA configuration; refuse unsupported settings rather than silently ignore them.
4. Targeted local tests: manual pin, I2V versus T2V, incompatible LoRA, missing VAE/encoder, unsupported adapter, unknown VRAM, no candidate, local-only, unauthorized override, deterministic ties, stale catalog, no GPU lease bypass, retry pinning, project reopen and UI contract. No GitHub Actions triggering or changes in this phase without user approval.
5. RTX 5090 real inference and actual LoRA application proof; do not claim READY solely from inventory or mocks.

Do not touch main, merge PR #1, force-push, or reopen accepted S1–S6 architecture. Windows EXE packaging and frontend selection remain outstanding until implemented and verified.
