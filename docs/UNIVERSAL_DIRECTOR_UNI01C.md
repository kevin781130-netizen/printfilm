# UNI-01C — provider-neutral text channel management

- Added generic provider channels to the existing SystemModelChannel table and existing routing/admin API; no parallel provider database.
- TokenFree remains a fixed optional legacy media/text channel. It no longer disables other provider channels, and other provider credentials are never migrated into TokenFree.
- Generic text providers can be added in the admin routing page. Local HTTP is permitted only for localhost/127.0.0.1/::1 and can be unauthenticated. Remote endpoints require HTTPS and a separate encrypted API key.
- `GET /api/admin/settings/routing` returns all saved channels. `PATCH` upserts channels without deleting or disabling omitted providers. Use enabled=false to disable; credentials are retained unless clear_api_key is explicitly set.
- `POST /api/admin/settings/upstream/models` reads a saved custom text provider's /models endpoint. Discovery is unverified and does not execute generation. Endpoint/key overrides are rejected for saved custom text providers.
- Model IDs from non-TokenFree providers are namespaced as `channel-id:upstream-model-id`. Equal upstream IDs across providers remain separate choices and do not become implicit failover. TokenFree model IDs retain legacy names.
- Text defaults are no longer clamped to the static site preset. Media model presets remain unchanged.
- Agent model selection reads the actual logical model list and the configured default. The admin UI now supports dynamic text model rows and keeps TokenFree optional.
- Existing image/video/audio provider and task behavior remains unchanged. The text-provider panel only registers text models.
- Security: credentials remain encrypted at rest; API keys are not returned to the UI; no key is shared between channels.
- Validation still required: run backend provider/routing tests, admin TypeScript build and routing helper tests, then live LM Studio and one custom HTTPS API smoke test. This commit is not runtime acceptance.
