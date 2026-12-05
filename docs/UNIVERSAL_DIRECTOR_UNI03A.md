# UNI-03A — LocalAI Image Adapter

## Decision

Use **LocalAI** as PrintFilm's first local image execution service. PrintFilm
integrates through LocalAI's OpenAI-compatible Images API and keeps ownership of
routing, model selection, task lifecycle, project assets, billing and storage.

This does not require ComfyUI. LocalAI may be installed as a standalone service;
PrintFilm does not require Docker or import LocalAI's internal inference code.

Official documentation:
- https://localai.io/docs/models/capabilities/vision/image-generation/
- https://localai.io/docs/features/image-generation/

LocalAI documents the \`POST /v1/images/generations\` endpoint and image backends
including Stable Diffusion.cpp (\`stablediffusion-ggml\`) and Diffusers. The
\`ref_images\` parameter is model-specific; Flux Kontext is an official example.
A model that does not support reference-image input must fail explicitly rather
than silently switching to another provider.

## PrintFilm routing contract

Create one provider channel in Admin → Model Routing:

~~~yaml
id: localai-image
name: LocalAI Image
protocol: openai
api_format: openai
base_url: http://127.0.0.1:8080/v1
models:
  - flux.1-dev-ggml
advanced_config:
  supported_capabilities:
    - image
~~~

The model ID must be the exact alias exposed by LocalAI and should be a simple
identifier containing letters, numbers, dots, underscores or hyphens. Loopback
HTTP does not require an API key. A non-loopback endpoint must use the existing
secure connection rules and be explicitly configured by the operator.

The channel is opt-in. PrintFilm does not create it automatically and does not
fall back to TokenFree or another cloud provider if LocalAI is unavailable.

## Model Pack contract

Supported trusted architecture IDs:

- \`localai.stablediffusion-ggml\`
- \`localai.diffusers\`

Example metadata:

~~~json
{
  "schema_version": 1,
  "id": "flux.1-dev-ggml",
  "name": "Flux.1 Dev GGML",
  "version": "operator-installed",
  "family": "flux",
  "architecture": "localai.stablediffusion-ggml",
  "capabilities": ["image"],
  "components": [
    {
      "id": "weights",
      "kind": "gguf",
      "path": "weights/flux1-dev-Q6_K.gguf",
      "required": true
    }
  ]
}
~~~

The example component path is illustrative; the actual manifest must list the
files required by the selected LocalAI model configuration. Model Pack scanning
hashes declared files but does not download, load or execute them.

The architecture adapter creates only a trusted PrintFilm media strategy.
Discovery does not mark the pack READY. Runtime compatibility remains
\`NOT_VERIFIED\` until the real model is loaded and a capability-specific smoke
test succeeds.

## Request and delivery behavior

- Sends \`model\`, \`prompt\`, pixel \`size\`, \`n=1\`, optional
  \`negative_prompt\`, and optional \`ref_images\`.
- Accepts an image URL or OpenAI-style \`b64_json\` result.
- Stores output using existing PrintFilm project storage and asset identity.
- Does not use TokenFree credentials or the Ark/Seedream request path.
- Local inference has zero upstream API cost; existing PrintFilm retail pricing
  remains a separate operator policy.
- Provider failures are surfaced. No implicit cloud fallback or duplicate
  generation retry is introduced.

## Validation status

- Strategy registration and channel synchronization: covered by focused tests.
- Provider probe, request payload, credentials isolation, URL/base64 response:
  covered by HTTP MockTransport tests.
- ArkGateway dispatch and project storage delivery: covered by integration test.
- GitHub CI: **PASS** — backend focused suite 136 passed, 1 skipped; Admin tests and production build passed. [Run 47563662920](https://github.com/kevin781130-netizen/printfilm/actions/runs/47563662920).
- Real LocalAI model load, RTX 5090 VRAM, image quality, model-specific reference-image
  mode, cancellation/queue behavior and GPU residency: **NOT RUN**, intentionally
  deferred until all engineering phases are complete. LocalAI documents `ref_images`
  for Flux Kontext; Diffusers image-to-image uses a different input form, so the
  PrintFilm reference-input mapping remains a follow-up compatibility item.
