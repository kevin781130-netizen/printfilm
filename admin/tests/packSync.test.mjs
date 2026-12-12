import test from "node:test";
import assert from "node:assert/strict";
import { syncSummary } from "../src/lib/packSync.ts";

test("sync distinguishes configuration and lock states", () => {
  assert.match(syncSummary({ state: "DISABLED" }), /MODEL_SYNC_CATALOG/);
  assert.match(syncSummary({ state: "BUSY" }), /正在執行/);
  assert.match(syncSummary({ state: "DONE", packs: [] }), /清單為空/);
});

test("partial sync preserves adapter requirements and download errors", () => {
  const summary = syncSummary({ state: "INCOMPLETE", packs: [
    { id: "demo", installed: false, state: "ADAPTER_REQUIRED" },
    { index: 1, state: "FAILED", code: "HASH_MISMATCH" },
  ] });
  assert.match(summary, /demo（已存在，ADAPTER_REQUIRED）/);
  assert.match(summary, /第 2 項失敗（HASH_MISMATCH）/);
});
