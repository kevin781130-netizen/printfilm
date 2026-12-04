# Universal Director — Provider Adapter Protocol (UNI-02C)

## Scope

UNI-02C defines the stable boundary between a pinned provider route and a
provider-specific implementation. It does not replace the logical model router,
media strategy registry, task scheduler, billing, asset store, or generation
handlers. Existing Ark, TokenFree, and LM Studio call paths remain unchanged
until a concrete adapter is separately implemented and accepted.

## Contract

Implementations subclass \`ProviderAdapter\` in
\`backend/app/services/provider_adapters.py\` and declare:

- \`adapter_id\`: stable, unique implementation identity.
- \`protocols\`: concrete protocol identifiers; \`auto\` is never registered.
- \`api_formats\`: concrete request/response formats.
- \`supported_capabilities\`: exact capabilities supported by the adapter.

The lifecycle methods are:

1. \`probe(connection)\`: read-only reachability/authentication check.
2. \`capabilities(connection, model_id)\`: report model-specific features.
3. \`submit(connection, request)\`: submit one admitted operation with its idempotency key.
4. \`poll(connection, provider_task_id)\`: optional asynchronous task observation.
5. \`cancel(connection, provider_task_id)\`: optional provider-side cancellation.
6. \`deliver(connection, result)\`: normalize text/assets for platform delivery.

Synchronous providers return a terminal \`ProviderSubmission\` with an inline
\`ProviderResult\`; they do not need to implement polling or cancellation.
Adapters that claim polling/cancellation support must override those methods.

## Invariants

- Registry lookup is exact on \`protocol + api_format + capability\`. No
  guessed adapter, protocol fallback, or implicit provider failover.
- \`auto\` must be resolved by the existing route resolver before adapter lookup.
- \`ProviderConnection\` is built from the task-pinned route. Its API key is
  excluded from repr and public metadata; credentials never belong in a
  manifest, request parameters, task metadata, or logs.
- Remote HTTP endpoints are rejected; plain HTTP is allowed only for loopback
  local inference endpoints. URLs containing credentials, query strings, or
  fragments are rejected.
- Model ID in the operation must exactly match the pinned upstream model.
- Only reviewed application code can register adapters. Model packs remain
  passive data and cannot import or execute provider plugins.
- Adapters do not own scheduling, task persistence, retries, billing, GPU
  leasing, project/asset identity, or storage writes. Existing PrintFilm
  services remain the authority for those concerns.
- Missing adapter fails closed with \`PROVIDER_ADAPTER_REQUIRED\`; unsupported
  optional lifecycle operations fail with \`PROVIDER_OPERATION_UNSUPPORTED\`.

## Current implementation boundary

The contract, value objects, exact-match registry, route conversion, and
protocol tests are implemented. The default provider registry intentionally
contains no production adapters yet. This prevents the presence of an abstract
contract from being mistaken for live provider support. The next implementation
must wrap one existing path at a time (starting with OpenAI-compatible text),
prove routing/credential isolation, then add image/video adapters without
moving ownership away from existing handlers and durable task runtime.

## Acceptance boundary

Protocol-only tests verify registry collisions, exact matching, secret redaction,
loopback endpoint rules, pinned model identity, synchronous and asynchronous
lifecycles, and fail-closed behavior. They do not prove live network access or
actual model inference.
