# UNI-01C — provider-neutral text channel management

## Scope

- Reuse PrintFilm's existing `SystemModelChannel` table, logical model router, admin routing API, LLM client and Agent model selector.
- No second provider database, router, Agent or scheduler.
- TokenFree remains an optional compatibility channel; it no longer owns the only provider slot or disables other channels.
- Generic text providers can be added in the admin routing page. Local LM Studio and remote OpenAI-compatible endpoints have independent Base URLs, credentials and model IDs.
- Remote channels require HTTPS and a separate API Key. Unauthenticated HTTP is allowed only for loopback hosts. Credentials are encrypted at rest and never returned to the UI.
- The provider model list is discovered from `/models`; discovery is explicitly UNVERIFIED and does not imply generation compatibility.
- Text logical IDs are provider-scoped as `channel-id:upstream-model-id`. Two providers exposing the same upstream ID remain separate choices and cannot silently fail over into one another.
- Text model IDs are no longer clamped to a static preset. Image/video/audio presets and their existing strategies remain unchanged.
- Existing channels omitted from a PATCH are preserved. Use `enabled=false` to disable a provider; credentials remain until explicitly cleared.
- The Agent model selector and admin default selector consume the actual dynamic text model catalog.

## Credential isolation

- `OPENAI_API_KEY` / `OPENAI_BASE_URL` are independent OpenAI-compatible credentials and default to the OpenAI API root.
- `ARK_API_KEY` / `ARK_BASE_URL` are independent Ark media credentials and default to the Ark API root.
- TokenFree has its own optional `TOKENFREE_API_KEY` or encrypted TokenFree channel key.
- Legacy OPENAI/ARK credentials migrate to TokenFree only when their corresponding legacy Base URL explicitly points at `tokenfree.com`.
- TokenFree's legacy media overlay fills the Ark slot only when no independent Ark key is configured. It never rewrites OpenAI text credentials.
- TokenFree public pricing is fetched only when its own channel credential is active; with no TokenFree key, settings/bootstrap do not make TokenFree network calls.
- Generic provider secrets are never copied into TokenFree.

## Admin workflow

1. Add a channel ID, display name, Base URL and its own API Key (local loopback may omit the key).
2. Save the channel.
3. Read `/models`, select the required model IDs and add them to the channel.
4. Save again. The dynamic text model selector now offers provider-scoped entries.
5. Select the default text model explicitly.

A cloud API key can be rotated independently. To clear a remote channel key, disable that channel first; re-enable it only after adding a replacement key. Disabling a channel does not delete it or its history.

## Acceptance status

Code and focused regression tests have been added, but tests and production builds have NOT_RUN in this remote-edit session. Before UNI-01 is accepted, run:

```bash
cd backend
pip install -r requirements-dev.txt
pytest -q tests/test_universal_local_text.py tests/test_universal_dual_text.py tests/test_universal_provider_channels.py tests/test_tokenfree_credential_isolation.py tests/test_generic_text_model_routing.py tests/test_llm_model_availability.py
```

```bash
cd admin
npm ci
npm test
npm run build
```

Then perform live LM Studio streaming/non-streaming and Agent-tool smoke tests, plus one independent HTTPS cloud API smoke test. UNI-01 remains IN_PROGRESS until these checks pass.

- When TokenFree has no own credential, its bootstrap channel remains dormant with an empty model list. This keeps direct OpenAI/Ark credentials usable instead of creating an unavailable managed route that blocks legacy direct APIs.
- Media fallback checks now consider only configured channels that actually advertise the requested media capability; a text-only provider no longer blocks direct Ark media routing.
