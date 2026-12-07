# FILMPRINT Smart Model Router — implementation contract

Status: MODEL-01 policy and MODEL-02 read-only observation implementation submitted; validation and runtime admission integration pending.
Base: 0b28ec2d3dff37b0a842d33108a1fecd6131b936
Keep S6 and existing production gates unchanged.

## Donor candidates
- LocalAI (MIT): https://github.com/mudler/LocalAI — core/gallery/resolve_variant.go, SelectVariant; review hardware fit, backend compatibility and deterministic ranking. Pin and audit the donor commit, preserve notices before porting any code. Go code is a reference for a small Python adaptation, not a new service.
- Hugging Face Diffusers and PEFT: https://github.com/huggingface/diffusers and https://github.com/huggingface/peft — native model-family-specific inference, VAE, text encoder and LoRA loading where explicitly supported. Reuse tested pipelines rather than building an inference engine. Audit exact versions and licenses before integration.
- Stable Diffusion.cpp: https://github.com/leejet/stable-diffusion.cpp — evaluate native image/video support for the chosen model family using the existing sd-server adapter. Do not claim all formats or LoRA combinations work.
- Stability Matrix (AGPL-3.0): https://github.com/LykosAI/StabilityMatrix — optional external model library; shared paths and metadata only until integration contract verified.
- RouteLLM (Apache-2.0): https://github.com/lm-sys/RouteLLM — optional later text quality/cost routing, not required for media or first machine acceptance.

## Approved native-engine policy (2026-12-07)
- ComfyUI is excluded from the planned architecture: no mandatory or optional ComfyUI adapter in this phase, no workflow JSON, custom nodes, server process, or imported ComfyUI runtime code. Existing directory names compatible with external model libraries do not imply a ComfyUI dependency.
- Keep LM Studio/llama.cpp for text, existing LocalAI and sd-server adapters for compatible image/video models, and evaluate native Diffusers/PEFT or official model-specific pipelines for additional capabilities only when needed.
- Stability Matrix is optional as an external storage/download manager only; it must not require installation or execution of ComfyUI.
- Initially support only explicitly implemented and verified model families. Unknown architectures and unsupported components must remain inventory-only (ADAPTER_REQUIRED or NOT_VERIFIED), with a clear explanation in the UI.
- New models are added later through a reviewed model-specific adapter or compatible manifest; no speculative universal loader or automatic execution of downloaded code.
- Automatic selection must rank only real supported candidates. Manual base model and LoRA selection must use actual adapter capability, including strength and multiplicity where supported. No silent omission of LoRA or VAE. Do not expand the current scope just to support every future model.
- Preserve the existing single GPU Lease, task runtime, router, catalog, and S6 acceptance boundaries.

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


## MODEL-01 implementation record
- Donor audited at LocalAI commit `6636f8056edbfe82c1b9112fd3421219592ee34e`, [SelectVariant](https://github.com/mudler/LocalAI/blob/6636f8056edbfe82c1b9112fd3421219592ee34e/core/gallery/resolve_variant.go), MIT [license](https://github.com/mudler/LocalAI/blob/6636f8056edbfe82c1b9112fd3421219592ee34e/LICENSE). Independent Python implementation of filter-before-rank, no Go source copied. Unlike the installation-time donor, runtime recommendation rejects unknown VRAM, unverified components, and unsupported adapters; no forced base or pinned bypass.
- `model_selection_policy.py`: deterministic eligibility, rejection reasons, measured benchmark quality/speed or ordinal balanced ranking; stable fallback explicitly labeled unbenchmarked. No size-to-quality assumption.
- `logical_model_router.recommend_logical_model`: opt-in internal entry, uses existing configured route resolution; no change to manual or production dispatch behavior. No credentials returned by the selector.
- Evidence must come from trusted server-side collectors for the exact workload and route; caller must revalidate freshness, configuration, adapter parameters, and GPU lease at admission. No production evidence collector, HTTP API, LoRA strength/application, task pinning, frontend, or new-engine integration in MODEL-01. Do not expose this function directly to a client.
- Targeted regression cases added in `backend/tests/test_model_selection_policy.py`; execution not claimed in this commit. No Actions changes.


## MODEL-02 implementation record
- `model_selection_evidence.py` reads the existing configured watcher catalog (bounded, sanitized inventory-only IDs), optionally invokes existing pack discovery, and obtains backend-host GPU telemetry via the existing nvidia-smi helper. The reported memory is observational, never a workload admission budget.
- Reuses configured exact routes and provider registry for authorized local /models probes (maximum 32 per call, four concurrent, no cloud calls or engine load/unload). Provider list presence is not inference acceptance, and probe latency is not generation speed.
- `narrow_workload_evidence` can revoke previously accepted evidence based on live checks; it cannot create verified workload, VRAM, LoRA, or component evidence. No name-based pack-to-provider binding. No profile store or fresh acceptance collector exists yet, so observations alone cannot produce an eligible model.
- Catalog requires existing LOCAL_TEXT_CATALOG_FILE; optional manifest scan uses MODEL_PACK_ROOTS. Raw pack scan remains internal; no endpoint exposing paths or triggering weight hashing. No watcher/Launcher/UI/dispatch changes.
- Added focused regression tests; no test execution claimed. No Actions changes.
