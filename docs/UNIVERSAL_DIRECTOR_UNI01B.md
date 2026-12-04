# UNI-01B — local + independent cloud text channels

Local inference is preferred when enabled. A separately configured OpenAI-compatible cloud text provider can coexist with it. Use the existing Agent model selector/API to choose the logical ID `cloud:<upstream-model-id>` explicitly. Both may use the same upstream model ID without mixing credentials. The optional original TokenFree text list is exposed only if UNIVERSAL_TEXT_INCLUDE_TOKENFREE=true in universal mode. If both new provider switches are disabled, original behavior is retained. No automatic local-to-cloud retry.

```env
LOCAL_TEXT_ENABLED=true
LOCAL_TEXT_BASE_URL=http://127.0.0.1:1234/v1
LOCAL_TEXT_MODEL=<exact local ID>
LOCAL_TEXT_API_KEY=
CLOUD_TEXT_ENABLED=true
CLOUD_TEXT_BASE_URL=https://<your-provider>/v1
CLOUD_TEXT_MODEL=<exact cloud ID>
CLOUD_TEXT_API_KEY=<your own key>
UNIVERSAL_TEXT_INCLUDE_TOKENFREE=false
```

Configuration is operator-owned backend environment, not the existing TokenFree-specific admin form; restart after editing. The cloud endpoint must use HTTPS, and cloud credentials are separate from local and legacy credentials. The local service remains loopback-only. No secrets or models committed.

Reuse the existing authenticated admin POST /api/admin/settings/upstream/models with `{"channel_id":"universal-local-text","capability":"text"}` or `universal-cloud-text` to list configured provider candidates. Discovery is UNVERIFIED, never automatic activation; endpoint and key overrides are rejected for those channels. No TokenFree pricing fetch in that discovery path. The Agent model list uses the existing routing snapshot and actual default. Exact model IDs are retained rather than rewritten to legacy presets.

Scope limits: this does not yet generalize image/video/audio cloud provider protocols, remove TokenFree bootstrap/pricing from unrelated application startup, replace the existing admin configuration UI, or prove all direct LLM call sites. Original cloud media API paths remain unchanged. UNI-02 must implement capability-specific provider dispatch; arbitrary media API protocols cannot be inferred from /models. Full UNI-01 not yet accepted.

Tests added: `pytest -q tests/test_universal_local_text.py tests/test_universal_dual_text.py tests/test_llm_model_availability.py tests/test_generic_text_model_routing.py` from backend. NOT_RUN at commit time; live LM Studio, external API, agent and admin integration remain unverified.
