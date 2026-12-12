import test from "node:test";
import assert from "node:assert/strict";
import { inferenceMatches, componentPathsFor, engineStateInfo, formatBytes, isTerminalTask, profileDisplayState, testTaskInfo } from "../src/lib/engineStatus.ts";

test("engine states map to Traditional Chinese labels required by the spec", () => {
  const expected = {
    NOT_CONFIGURED: "尚未設定", PATH_NOT_FOUND: "路徑不存在", VALIDATING: "路徑驗證中", CONFIG_INCOMPLETE: "模型配置不完整",
    WAITING_START: "等待啟動", LOADING: "正在載入", LOADED: "已載入", RUNNING: "正常運行", INFERRING: "推論中",
    INFERENCE_FAILED: "推論失敗", UNLOADED: "已卸載", RUNTIME_UNREACHABLE: "Runtime 無法連線",
  };
  for (const [state, label] of Object.entries(expected)) assert.equal(engineStateInfo(state).label, label);
  assert.equal(engineStateInfo("SOMETHING_NEW").label, "SOMETHING_NEW");
  assert.equal(engineStateInfo(null).label, "未知");
});

test("incompatible manifests are never displayed as runnable", () => {
  assert.equal(profileDisplayState({ config_state: "CONFIGURED", compatibility: { compatible: false } }), "ADAPTER_REQUIRED");
  assert.equal(profileDisplayState({ config_state: "CONFIG_INCOMPLETE", compatibility: { compatible: true } }), "CONFIG_INCOMPLETE");
  assert.equal(profileDisplayState({}), "NOT_CONFIGURED");
});

test("test task status helpers", () => {
  assert.equal(testTaskInfo("succeeded").tone, "success");
  assert.equal(testTaskInfo("awaiting_poll").label, "推論中");
  assert.ok(isTerminalTask("failed") && !isTerminalTask("running"));
});

test("component paths follow the manifest and keep unknown keys", () => {
  const result = componentPathsFor([{ id: "llm" }, { id: "vae" }], { llm: "E:/a.gguf", legacy: "x" });
  assert.deepEqual(result, { llm: "E:/a.gguf", legacy: "x", vae: "" });
  assert.equal(formatBytes(19_800_000_000), "18.4 GB");
  assert.equal(formatBytes(null), "—");
});

test("inference requires matching task, model and a nonempty success artifact", () => {
  const task = {task_id: 4, model_id: "local:h3", status: "succeeded", urls: ["out.png"]};
  assert.ok(inferenceMatches(task, 4, "local:h3"));
  assert.ok(!inferenceMatches(task, 5, "local:h3"));
  assert.ok(!inferenceMatches(task, 4, "local:other"));
  assert.ok(!inferenceMatches({...task, urls:[" "]}, 4, "local:h3"));
  assert.ok(inferenceMatches({...task, status:"pending", urls:[]}, 4, "local:h3"));
});
