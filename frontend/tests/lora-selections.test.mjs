import test from "node:test";
import assert from "node:assert/strict";
import { firstIncompatible, moveLora, restoreLoraSelections, setLoraEnabled, setLoraWeight, toRequestSelections, toggleLora } from "../src/features/printfilm-studio/loraSelections.ts";

const opts = [{ id: "a", name: "A", dispatchable: true }, { id: "b", name: "B", dispatchable: true }, { id: "c", name: "C", dispatchable: false, dispatch_blocker: "RUNTIME_NOT_VERIFIED" }];

test("勾選順序即注入順序，可上下移動，邊界不動", () => {
  let s = toggleLora(toggleLora(toggleLora([], "a", true), "b", true), "c", true);
  assert.deepEqual(s.map((x) => x.id), ["a", "b", "c"]);
  s = moveLora(s, "c", -1);
  assert.deepEqual(s.map((x) => x.id), ["a", "c", "b"]);
  assert.equal(moveLora(s, "a", -1), s);
  assert.equal(moveLora(s, "b", 1), s);
  assert.deepEqual(toggleLora(s, "c", false).map((x) => x.id), ["a", "b"]);
  assert.equal(toggleLora(s, "a", true), s, "重複勾選不新增");
});

test("權重限制在 0～2，停用保留項目", () => {
  let s = toggleLora([], "a", true);
  assert.equal(setLoraWeight(s, "a", 5)[0].weight, 2);
  assert.equal(setLoraWeight(s, "a", -1)[0].weight, 0);
  assert.equal(setLoraWeight(s, "a", Number.NaN)[0].weight, 1);
  s = setLoraEnabled(s, "a", false);
  assert.equal(s.length, 1);
  assert.deepEqual(toRequestSelections(s), [{ id: "a", weight: 1, enabled: false }]);
});

test("相容性：只檢查啟用項目；停用的不相容 LoRA 不擋派發", () => {
  const s = [{ id: "a", weight: 1, enabled: true }, { id: "c", weight: 1, enabled: true }];
  const bad = firstIncompatible(s, opts);
  assert.equal(bad.index, 1);
  assert.equal(bad.reason, "RUNTIME_NOT_VERIFIED");
  assert.equal(firstIncompatible(setLoraEnabled(s, "c", false), opts), null);
  assert.ok(firstIncompatible([{ id: "zzz", weight: 1 }], opts).reason.includes("不在"));
});

test("儲存後重新開啟：保留順序、權重與停用狀態，丟棄格式錯誤與重複項（不依清單過濾）", () => {
  const saved = [{ id: "b", weight: 0.5, enabled: false }, { id: "a", weight: 1.5 }, { id: "b", weight: 1 }, { id: "gone", weight: 1 }, { id: "a" }, null];
  assert.deepEqual(restoreLoraSelections(saved), [{ id: "b", weight: 0.5, enabled: false }, { id: "a", weight: 1.5, enabled: true }, { id: "gone", weight: 1, enabled: true }]);
  assert.deepEqual(restoreLoraSelections("x"), []);
});
