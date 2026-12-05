# Universal Director — Model Pack Discovery (UNI-02A)

## Purpose

UNI-02A adds metadata-only discovery for local model packs. It does not load,
execute, install, download, move, rewrite, or duplicate model weights. A pack
reported as DISCOVERED is **not** runtime-compatible or ready for inference:
runtime compatibility remains NOT_VERIFIED until a later trusted adapter and
hardware-validation stage proves it.

## Explicit roots

Discovery is disabled by default. Configure only the directories that should
be scanned through MODEL_PACK_ROOTS, encoded as a JSON array:

~~~dotenv
MODEL_PACK_ROOTS=["E:/FRAXORYN/models/LLM","E:/FRAXORYN/models/Image","E:/FRAXORYN/models/Video","E:/FRAXORYN/models/3D","E:/FRAXORYN/models/Audio","E:/FRAXORYN/models/Vision","E:/FRAXORYN/models/Components"]
~~~

Each configured directory may itself be one pack, or may contain immediate
child directories that are packs. Discovery is intentionally shallow; it does
not recursively walk arbitrary model/cache directories. Symlink and Windows
reparse-point roots/directories are skipped. Component paths must be relative
POSIX paths contained inside their pack directory.

## Manifest

Place one modelpack.json in each pack directory:

~~~json
{
  "schema_version": 1,
  "id": "qwen-image-q6",
  "name": "Qwen Image Q6",
  "version": "Q6_K",
  "family": "qwen-image",
  "architecture": "qwen-image-transformer",
  "capabilities": ["image", "vision"],
  "components": [
    {
      "id": "weights",
      "kind": "gguf",
      "path": "weights/model.gguf",
      "required": true
    },
    {
      "id": "vae",
      "kind": "vae",
      "path": "vae/diffusion_vae.safetensors",
      "required": false,
      "depends_on": ["weights"]
    },
    {
      "id": "lora",
      "kind": "lora",
      "path": "loras/detail.safetensors",
      "required": false,
      "depends_on": ["weights", "vae"]
    }
  ]
}
~~~

The family identifies the model line; architecture identifies the execution-relevant
model architecture that a future trusted adapter must explicitly support. Both are
metadata only and do not prove runtime compatibility.

Capabilities are explicit declarations, not guesses from model names:
llm, text, image, video, 3d, audio, vision. Component kinds are versioned in
the schema and include GGUF, ONNX, Safetensors, checkpoint, UNet, LoRA, VAE,
text/vision/audio encoders, vocoder, ControlNet, tokenizer, CLIP, embeddings,
3D assets, adapters, and config files.

Component dependencies must reference existing component IDs and form an
acyclic graph. Unknown manifest fields are rejected. The scanner hashes only
regular files declared by the manifest and reports their byte size and SHA-256.

## UNI-02B — trusted strategy and architecture registry

The nine existing image/video strategies are registered explicitly through
MediaStrategyRegistry; aliases and dated provider IDs remain backward
compatible. New strategies are added only by reviewed application code through
register_strategy. Duplicate IDs and aliases are rejected.

Local model architectures use a separate MediaModelAdapter contract. An
adapter declares a stable adapter_id, exact architecture IDs, supported
capabilities, and a create_strategy implementation. It must be imported and
registered by trusted application code through register_architecture_adapter.
The registry never imports modules or executes hooks named by a model pack.
The create_strategy_for_pack helper checks the pack's declared capabilities
and validates the returned strategy identity before use.

A trusted LocalAI image architecture adapter is registered for `localai.diffusers`
and `localai.stablediffusion-ggml`, with the `image` capability only. It creates
a strategy from validated metadata and never loads weights or executes pack code.
The runtime compatibility status remains NOT_VERIFIED until a real engine/model
smoke test succeeds. Existing MiniMax-H3, Seedream, and Seedance strategies do
not prove that local video weights can be loaded or executed.

## Deterministic statuses

- DISCOVERED: manifest and required files are valid, and a trusted adapter is registered for the architecture and all declared capabilities.
- ADAPTER_REQUIRED: manifest and required files are valid, but no trusted adapter supports the architecture/capabilities. discovery_status remains DISCOVERED.
- MISSING_COMPONENTS: at least one required component is missing; adapter_status is reported independently.
- UNSAFE_PATH: a component or manifest uses a symlink, reparse point, absolute path, or traversal path.
- UNREADABLE_COMPONENT: a declared component cannot be safely read.
- UNSTABLE_COMPONENT: a component changed while being hashed.
- INVALID_MANIFEST: invalid JSON, schema, dependency graph, or manifest file.
- Root-level errors are returned separately: ROOT_UNAVAILABLE, UNSAFE_ROOT,
  UNSAFE_PACK_DIRECTORY, ROOT_UNREADABLE, TOO_MANY_ROOTS.

runtime_compatibility remains NOT_VERIFIED even when an adapter is registered;
actual hardware and capability smoke tests are required before a model can be
marked READY. A registered request strategy alone never enables local inference.


## UNI-02A validation evidence

GitHub Actions on the implementation branch passed: backend focused suite **65 passed** (including the model-pack discovery tests); admin tests and production build **passed**. This validates schema and scanner behavior only; no local model was loaded and no inference compatibility is claimed.


## UNI-02B validation evidence

GitHub Actions run [47377484723](https://github.com/kevin781130-netizen/printfilm/actions/runs/47377484723) passed: backend focused regression suite **100 passed**; admin tests and production build **passed**. The tests cover existing strategy compatibility, alias resolution, duplicate-registration rejection, trusted adapter registration, capability matching, unknown-architecture fail-closed behavior, and model-pack adapter status. This does not claim that a local model runtime or GPU inference has been validated.


## UNI-03A — LocalAI image integration

The first local image route uses LocalAI's OpenAI-compatible
`POST /v1/images/generations` endpoint. PrintFilm does not import LocalAI
internals or duplicate its inference pipeline.

- Dedicated admin channel ID: `localai-image`
- Protocol / API format: `openai` / `openai`
- Example base URL: `http://127.0.0.1:8080/v1`
- The channel must explicitly declare `supported_capabilities: ["image"]`
- The channel model alias must match the LocalAI model name and the model-pack ID.
- The trusted architecture IDs are `localai.stablediffusion-ggml` and
  `localai.diffusers`; declared model-pack capability must be `["image"]`.
- The provider adapter accepts URL or `b64_json` image results, stores the image
  through PrintFilm's existing project storage, and reports zero upstream API cost.
- `ref_images` is passed only when references are supplied; support depends on
  the selected LocalAI model/pipeline. Unsupported reference modes fail explicitly.

Official references:
- https://localai.io/docs/models/capabilities/vision/image-generation/
- https://localai.io/docs/features/image-generation/

This is an adapter/CI milestone only. No model weights have been loaded, no GPU
compatibility is claimed, and runtime_compatibility remains NOT_VERIFIED.
