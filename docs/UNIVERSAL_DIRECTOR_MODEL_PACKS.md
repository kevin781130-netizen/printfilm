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
MODEL_PACK_ROOTS=["E:/FRAXORYN/models/llm","E:/FRAXORYN/models/image","E:/FRAXORYN/models/video"]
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

Capabilities are explicit declarations, not guesses from model names:
llm, text, image, video, 3d, audio, vision. Component kinds are versioned in
the schema and include GGUF, ONNX, Safetensors, checkpoint, UNet, LoRA, VAE,
text/vision/audio encoders, vocoder, ControlNet, tokenizer, CLIP, embeddings,
3D assets, adapters, and config files.

Component dependencies must reference existing component IDs and form an
acyclic graph. Unknown manifest fields are rejected. The scanner hashes only
regular files declared by the manifest and reports their byte size and SHA-256.

## Deterministic statuses

- DISCOVERED: manifest is valid and every required component exists and can be hashed.
- MISSING_COMPONENTS: at least one required component is missing.
- UNSAFE_PATH: a component or manifest uses a symlink, reparse point, absolute path, or traversal path.
- UNREADABLE_COMPONENT: a declared component cannot be safely read.
- UNSTABLE_COMPONENT: a component changed while being hashed.
- INVALID_MANIFEST: invalid JSON, schema, dependency graph, or manifest file.
- Root-level errors are returned separately: ROOT_UNAVAILABLE, UNSAFE_ROOT,
  UNSAFE_PACK_DIRECTORY, ROOT_UNREADABLE, TOO_MANY_ROOTS.

No status from this stage claims that a model can run on a particular backend,
GPU, or driver. That requires UNI-02B/02C and later runtime verification.
