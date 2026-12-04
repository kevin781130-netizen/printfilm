# UNI-01A: local text routing seam

Implemented an explicit backend-only text route, independent of the saved TokenFree channel and credentials. The existing logical router, batch LLM client, streaming client and Agent text catalog consume the runtime snapshot. Only the configured exact model is accepted. Missing configuration, non-loopback endpoint and unknown model fail closed. Optional local auth; loopback HTTP clients ignore environment proxies. Default disabled preserves upstream behavior. Restart with the following operator-owned backend environment configuration (use the exact model ID exposed by LM Studio):

```env
LOCAL_TEXT_ENABLED=true
LOCAL_TEXT_BASE_URL=http://127.0.0.1:1234/v1
LOCAL_TEXT_MODEL=<exact local model ID>
LOCAL_TEXT_API_KEY=
```

This is not yet full UNI-01. Existing TokenFree DB bootstrap, pricing, admin UI and image/video/audio routes remain intact; this switch does NOT disable cloud media or billing and does not guarantee offline startup. No local media adapter is installed. Runtime-only overlay intentionally does not mutate cloud settings. The admin model settings/catalogs still require review, as do all other direct LLM callers, local model discovery, and real Agent runs. Local LM Studio service must be running on the backend host. No credentials or weights committed.

Regression command (from backend): `pytest -q tests/test_universal_local_text.py tests/test_llm_model_availability.py tests/test_generic_text_model_routing.py`. Tests are added but NOT_RUN at commit time. A real LM Studio streaming/nonstreaming and Agent smoke test is still required before claiming UNI-01 complete.
