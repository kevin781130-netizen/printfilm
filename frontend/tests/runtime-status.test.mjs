import test from "node:test";
import assert from "node:assert/strict";
import {
  fetchRuntimeStatus,
  presentModelReadiness,
  presentQcStatus,
  summarizeRuntimeHealth,
} from "../src/features/printfilm-studio/runtimeStatus.ts";

test("presentModelReadiness never treats NOT_PROBED, UNAVAILABLE, or EXTERNAL_BLOCKED as ready", () => {
  assert.equal(presentModelReadiness("READY").canGenerate, true);
  assert.equal(presentModelReadiness("AVAILABLE").canGenerate, true);
  assert.equal(presentModelReadiness("NOT_PROBED").canGenerate, false);
  assert.equal(presentModelReadiness("UNAVAILABLE").canGenerate, false);
  assert.equal(presentModelReadiness("EXTERNAL_BLOCKED").canGenerate, false);
  assert.equal(presentModelReadiness("DISABLED").canGenerate, false);
});

test("presentQcStatus strictly distinguishes PASS, FAIL, NOT_RUN, and EXTERNAL_BLOCKED", () => {
  assert.equal(presentQcStatus("PASS").tone, "ok");
  assert.equal(presentQcStatus("FAIL").tone, "error");
  assert.equal(presentQcStatus("EXTERNAL_BLOCKED").tone, "warn");
  assert.equal(presentQcStatus("NOT_RUN").tone, "muted");
  assert.equal(presentQcStatus("NOT_RUN").canGenerate, false);
});

test("summarizeRuntimeHealth surfaces ENGINE_NOT_CONFIGURED, MANUAL_RECOVERY_REQUIRED, and unavailable models", () => {
  const payload = {
    engine_hooks: {
      "local-video": {
        engine: "local-video",
        configured: false,
        mode: "not_configured",
        error: "ENGINE_NOT_CONFIGURED",
      },
    },
    gpu: {
      active_lease_count: 1,
      manual_recovery_required_count: 1,
      recovery_state: "READY",
      residency: {},
    },
    local_providers: [
      {
        channel_id: "local-video",
        name: "Local Video",
        protocol: "sdcpp",
        enabled: true,
        capabilities: ["video"],
        models: [
          {
            model_id: "sd-cpp-local",
            capability: "video",
            readiness: "EXTERNAL_BLOCKED",
            reachable: false,
            error_code: "ConnectError",
          },
        ],
      },
    ],
    mcp: { default_readonly: true, tool_count: 12 },
  };
  const summary = summarizeRuntimeHealth(payload, null);
  assert.equal(summary.tone, "error");
  assert.ok(summary.issues.some((i) => i.includes("MANUAL_RECOVERY_REQUIRED")));
  assert.ok(summary.issues.some((i) => i.includes("ENGINE_NOT_CONFIGURED")));
  assert.ok(summary.issues.some((i) => i.includes("EXTERNAL_BLOCKED")));
});

test("fetchRuntimeStatus surfaces HTTP errors and malformed payloads without fabricating healthy state", async () => {
  const httpFail = await fetchRuntimeStatus(async () => new Response("err", { status: 503 }));
  assert.equal(httpFail.data, null);
  assert.equal(httpFail.error, "HTTP 503");

  const badJson = await fetchRuntimeStatus(
    async () => new Response(JSON.stringify({}), { status: 200 }),
  );
  assert.equal(badJson.data, null);
  assert.equal(badJson.error, "INVALID_RUNTIME_STATUS_PAYLOAD");

  const valid = await fetchRuntimeStatus(
    async (url) => {
      assert.equal(url, "/api/capabilities/runtime-status?probe=true");
      return new Response(
        JSON.stringify({
          engine_hooks: {},
          gpu: {
            active_lease_count: 0,
            manual_recovery_required_count: 0,
            recovery_state: "READY",
            residency: {},
          },
          local_providers: [],
          mcp: { default_readonly: true, tool_count: 12 },
        }),
        { status: 200 },
      );
    },
    { probe: true },
  );
  assert.equal(valid.error, null);
  assert.equal(valid.data?.gpu.recovery_state, "READY");
});

test('empty engines and malformed provider rows never show healthy status', async () => {
  const payload = {gpu: {active_lease_count: 0, manual_recovery_required_count: 0}, engine_hooks: {}, local_providers: []}
  assert.equal(summarizeRuntimeHealth(payload, null).tone, 'warn')
  for (const row of [null, {enabled:true}, {enabled:true, models:[null]}]) {
    const result = await fetchRuntimeStatus(async () => Response.json({...payload, local_providers:[row]}))
    assert.equal(result.error, 'INVALID_RUNTIME_STATUS_PAYLOAD')
  }
})
