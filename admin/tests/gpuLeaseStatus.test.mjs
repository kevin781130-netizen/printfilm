import test from "node:test";
import assert from "node:assert/strict";
import { formatEngineHookBadge, loadGpuLeaseSnapshot } from "../src/lib/gpuLeaseStatus.ts";

test("loadGpuLeaseSnapshot surfaces errors explicitly instead of swallowing them as null", async () => {
  const failed = await loadGpuLeaseSnapshot(async () => {
    throw new Error("HTTP 503: GPU lease state unavailable");
  });
  assert.equal(failed.snapshot, null);
  assert.equal(failed.error, "HTTP 503: GPU lease state unavailable");

  const emptyErr = await loadGpuLeaseSnapshot(async () => {
    throw "unknown";
  });
  assert.equal(emptyErr.snapshot, null);
  assert.ok(emptyErr.error && emptyErr.error.length > 0);
});

test("loadGpuLeaseSnapshot returns authoritative snapshot with null error on success", async () => {
  const sample = {
    active_leases: {},
    manual_recovery_leases: [],
    residency: {
      "gpu:0": {
        engine: "local-video",
        model_id: "sd-cpp-local",
        handoff_count: 1,
        updated_at: 1700000000,
        verified: true,
        status: "LOADED",
      },
    },
    registered_hooks: {},
    engine_hooks: {
      "local-video": {
        engine: "local-video",
        configured: false,
        mode: "not_configured",
        endpoint: "",
        error: "ENGINE_NOT_CONFIGURED",
      },
    },
    recovery_readiness: { state: "READY" },
    audit_records: [],
    history_count: 0,
  };
  const ok = await loadGpuLeaseSnapshot(async () => sample);
  assert.equal(ok.error, null);
  assert.deepEqual(ok.snapshot, sample);
  const badge = formatEngineHookBadge(sample.engine_hooks["local-video"]);
  assert.equal(badge.tone, "error");
  assert.match(badge.label, /ENGINE_NOT_CONFIGURED/);
});
