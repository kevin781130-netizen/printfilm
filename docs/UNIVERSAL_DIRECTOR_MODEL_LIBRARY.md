# Local model library

This is a release candidate for folder organization and local **text** routing.
It is not acceptance of UNI-03 through UNI-06 or arbitrary image/video weights.

## Setup

Use the backend Python environment. The library has a per-user default root and can be initialized without manually creating folders:

```powershell
# Default: %USERPROFILE%/PrintFilm/models
python scripts/model_library.py init

# Optional: choose another drive
$env:FILMPRINT_MODEL_ROOT = "E:\FILMPRINT\models"
python scripts/model_library.py init
python scripts/model_library.py watch --import-models
```

`FILMPRINT_MODEL_ROOT` must be an absolute path. If it is not set, the default is `~/PrintFilm/models` (for example, `C:\Users\<user>\PrintFilm\models` on Windows). The `--root` option remains available for one-off overrides.

Starting `scripts/local_engine_controller.py` also initializes this directory before starting the local controller; pass `--model-root` to override it. This is the current host-side startup integration. A future packaged desktop EXE must call the same initializer before showing the app; this repository does not yet contain that desktop launcher.

The command creates the media inbox folders, reusable components (including LoRA, VAE, text encoders, CLIP, ControlNet and IP-Adapter), and a `StabilityMatrix/` subtree with ComfyUI-style model folders (`checkpoints`, `diffusion_models`, `loras`, `vae`, `text_encoders`, `controlnet`, `clip_vision`, `upscale_models`, etc.). The subtree is only a directory layout for a later shared-folder connection; it does not register models with Stability Matrix or prove runtime compatibility.

Initialization is idempotent: it creates missing directories only and never moves, deletes or overwrites existing model files. It does not download weights, import Python from model folders, or load a model into GPU memory. Run one watcher per library. Use `--lms` to specify an existing trusted LM Studio executable and `--interval` to change the default 15 seconds.

Enable the existing local text channel and point the backend at the catalog:

```dotenv
LOCAL_TEXT_ENABLED=true
LOCAL_TEXT_BASE_URL=http://127.0.0.1:1234/v1
LOCAL_TEXT_MODEL=your-exact-default-model-id
LOCAL_TEXT_CATALOG_FILE=C:/Models/PrintFilm/.printfilm/catalog.json
```

The initial setting requires a backend restart. Subsequent catalog replacements
are read on the next routing/catalog request. Reopen the Agent panel or reload
the page to refresh its choices. The selected model stays pinned to its explicit
local endpoint and local credential; this adds no cloud fallback. A malformed,
missing or oversized catalog removes the extra routes and preserves only the
explicitly configured default. A saved valid default is preserved.

## Drop-in text models

Place complete single-file text GGUF models under `LLM`, including subfolders.
Copy large files with a temporary `.part` extension, then rename to `.gguf` when
complete. Two unchanged scans are required before automatic import. With
`--import-models`, the watcher uses official `lms import --symbolic-link` and a
stable namespace. It never moves or copies the original weights. If Windows
denies symbolic-link creation, the item reports `IMPORT_FAILED`; the watcher
does not change OS security settings or switch to copying.

LM Studio's existing GGUF language models are also included. Embedding models
are excluded. `mmproj` companions and split GGUF shards require explicit engine
import and are not treated as standalone language models. Symlinks/reparse
points inside the inbox are skipped. The CLI may still report its own existing
models outside this inbox; their paths and management remain LM Studio-owned.

An engine-listed model is available for selection, **not** individually inference
verified. LM Studio owns architecture support, model loading and resource
errors. The watcher does not automatically unload other models or manage GPU
handoff. Do not assume all discovered models fit in memory simultaneously.

## Other categories and release gate

Files in the other categories are inventoried as `ADAPTER_REQUIRED`. A file
extension cannot establish architecture, missing VAE/text encoders, inference
compatibility, or video/reference support. Those categories do not enter the
generation catalog until a trusted, tested runtime adapter exists. No filename
is treated as executable configuration.

The local machine acceptance verified eight existing LM Studio text choices in
the actual Agent UI, live default-model inference, durable canvas/chat storage,
two-user collaboration and native service restart. Unit/integration checks cover
stable-file import orchestration, exact local routing, catalog updates/removal,
invalid catalog rejection and credential isolation. Importing a newly supplied
real GGUF through this inbox still needs a real-file smoke test; fixture tests
do not prove inference compatibility for every model.

Full Universal Director release remains blocked on native image/video adapters,
actual outputs on target hardware, GPU handoff, four-stage media/QC acceptance,
and external MCP acceptance. Live cloud API and macOS control remain unverified.
Do not label this candidate a completed full-product release.


## Model Center API contract

Authenticated frontend clients can read `GET /api/printfilm-studio/model-library`.
The response exposes model-pack metadata, declared capabilities, component
presence and LoRA component identities. It deliberately omits both absolute
and relative filesystem paths.

A model is `configurable=true` only after its manifest, required files and
trusted architecture adapter are present. This allows a pending model choice
to be saved in a canvas node. Inference selection remains `selectable=false`
and `dispatchable=false` until runtime compatibility is VERIFIED. The current
scanner reports runtime compatibility as NOT_VERIFIED; discovery alone never
enables inference. LoRA components may be saved as pending configuration when
present, but remain `selectable=false` and `dispatchable=false` with
`LORA_RUNTIME_ADAPTER_NOT_IMPLEMENTED` until an engine/provider contract explicitly supports applying them. LocalAI's
Diffusers documentation describes `lora_adapters` and `lora_scales` as model
configuration parameters; this project does not assume an undocumented
per-request payload. The current local video adapters do not accept LoRA
weights, so the API must not imply that selecting one would affect generated
output. See [LocalAI image generation configuration](https://localai.io/docs/features/image-generation/).

Discovery returns an empty catalog with `discovery_enabled=false` when
`MODEL_PACK_ROOTS` is empty. Configure explicit roots in the local backend
environment; the API returns only sanitized error codes and messages, never
root paths. The frontend reuses a short-lived in-memory inventory cache so
opening the composer does not re-hash large model weights on every panel change.
