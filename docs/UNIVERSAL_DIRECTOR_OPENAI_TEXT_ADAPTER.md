# Universal Director — OpenAI-Compatible Text Adapter (UNI-02D)

## Implemented

The trusted \`openai-compatible.text.v1\` adapter is registered from reviewed
application code and resolves only the exact tuple:

\`protocol=openai + api_format=openai + capability=text\`

It uses the existing logical model router and pinned \`ResolvedModelRoute\`.
Both \`llm_client.chat_completions()\` and Studio SSE streaming now dispatch
through the same adapter. Existing \`prepare_chat_request()\` remains available
as a backward-compatible wire-request builder.

## Supported operations

- Read-only \`GET /models\` reachability/authentication probe.
- Non-streaming \`POST /chat/completions\`.
- SSE streaming \`POST /chat/completions\`.
- Synchronous normalized text delivery.
- Kimi temperature normalization and existing Kimi/DeepSeek thinking policy.
- Strict-output checks, response-size limits, malformed response and HTML endpoint errors.

## Preserved boundaries

- LM Studio and explicitly configured cloud text channels remain distinct.
- The selected logical route supplies the endpoint, upstream model and credential.
- Local requests disable inherited proxy environment variables.
- A local provider failure never triggers a cloud retry.
- Credentials are excluded from request parameters, logs and public connection metadata.
- Existing Agent/task admission, billing guards, task runtime and output ownership remain authoritative.
- The adapter does not claim image, video, polling or cancellation support.

## Verification

Focused CI adds MockTransport tests for exact local/cloud routing, credential
isolation, local-failure no-fallback, SSE streaming, strict-output rejection,
and provider probing. These tests verify protocol integration only; they do
not prove live model inference.

Live LM Studio, live cloud credentials, and the complete Agent tool loop remain
\`NOT_RUN\` and require runtime acceptance on the target environment.
