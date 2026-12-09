import test from "node:test";
import assert from "node:assert/strict";
import { buildImportBody, formFields, suggestMapping, validateMapping } from "../src/lib/workflowMapping.ts";

const OBJECT_INFO = { SaveImage: { output_node: true }, KSampler: {}, UNETLoader: {}, CLIPTextEncode: {}, LoadImage: {} };
const prompt = () => ({
  1: { class_type: "UNETLoader", inputs: { unet_name: "a.safetensors" } },
  2: { class_type: "CLIPTextEncode", inputs: { text: "hi", clip: ["9", 0] } },
  7: { class_type: "KSampler", inputs: { model: ["1", 0], seed: 1, steps: 6, cfg: 1, positive: ["2", 0] } },
  9: { class_type: "SaveImage", inputs: { images: ["7", 0], filename_prefix: "x" } },
});

test("由 API Prompt 推導預設映射：提示詞、Seed、步數、模型、LoRA 插入點與輸出節點", () => {
  const m = suggestMapping(prompt(), OBJECT_INFO);
  assert.deepEqual(m.parameters.prompt.targets, [["2", "text"]]);
  assert.deepEqual(m.parameters.steps.targets, [["7", "steps"]]);
  assert.equal(m.parameters.steps.default, 6);
  assert.deepEqual(m.required_models, [{ node: "1", input: "unet_name", role: "diffusion_model", folder: "diffusion_models" }]);
  assert.deepEqual(m.lora_anchors[0].model, ["1", 0]);
  assert.equal(m.lora_anchors[0].kind, "model_only");
  assert.deepEqual(m.outputs, [{ node: "9", kind: "image" }]);
  assert.equal(m.task_category, "text_to_image");
});

test("有 LoadImage 時預設為圖片編輯並建立參考圖錨點", () => {
  const p = prompt();
  p[3] = { class_type: "LoadImage", inputs: { image: "x.png" } };
  const m = suggestMapping(p, OBJECT_INFO);
  assert.equal(m.task_category, "image_edit");
  assert.equal(m.reference_media[0].node, "3");
});

test("本地檢查：缺模型 ID、連線錨點、不存在的錨點都會被擋下", () => {
  const p = prompt();
  const m = suggestMapping(p, OBJECT_INFO);
  assert.ok(validateMapping("my-flow", p, m).some((x) => x.includes("本機模型")));
  m.served_model_ids = ["m"];
  assert.deepEqual(validateMapping("my-flow", p, m), []);
  m.parameters.steps.targets = [["7", "model"]];
  assert.ok(validateMapping("my-flow", p, m).some((x) => x.includes("是連線")));
  m.parameters.steps.targets = [["7", "nope"]];
  assert.ok(validateMapping("my-flow", p, m).some((x) => x.includes("不存在")));
  assert.ok(validateMapping("Bad ID", p, m).some((x) => x.includes("Workflow ID")));
});

test("動態參數表單：提示詞優先、進階參數在後，且不暴露錨點", () => {
  const fields = formFields(suggestMapping(prompt(), OBJECT_INFO).parameters);
  assert.equal(fields[0].name, "prompt");
  assert.equal(fields.at(-1).advanced, true);
  assert.ok(fields.every((f) => !("targets" in f)));
});

test("匯入請求只含映射與 Prompt", () => {
  const p = prompt();
  const body = buildImportBody("my-flow", "名稱", "api", p, suggestMapping(p, OBJECT_INFO));
  assert.deepEqual(Object.keys(body).sort(), ["import_format", "mapping", "name", "prompt", "workflow_id"]);
});
