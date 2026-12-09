import test from "node:test";
import assert from "node:assert/strict";
import { importWorkflow, lowerSetGetNodes, validateApiPrompt } from "../src/lib/neko/workflowImport.ts";

// 合成 fixture（不含任何使用者 Workflow）：最小 object_info 與 LiteGraph 圖。
const OBJECT_INFO = {
  Loader: { input: { required: { ckpt: [["m.safetensors"], {}] } }, output: ["MODEL"], output_name: ["MODEL"] },
  Sampler: { input: { required: { model: ["MODEL", {}], steps: ["INT", { default: 20 }], text: ["STRING", { multiline: true }] } }, output: ["LATENT"] },
  Saver: { input: { required: { samples: ["LATENT", {}], prefix: ["STRING", {}] } }, output: [] },
  Grow: { input: { required: { images: ["COMFY_AUTOGROW_V3", {}] } }, output: ["IMAGE"] },
};

const node = (id, type, inputs, outputs, widgets) => ({ id, type, mode: 0, inputs, outputs, widgets_values: widgets, properties: {} });
const inp = (name, type, link = null, widget = false) => ({ name, type, link, ...(widget ? { widget: { name } } : {}) });
const out = (name, type, links = []) => ({ name, type, links });

/** Loader(1) → Sampler(2) → Saver(3) */
function simpleGraph() {
  return {
    nodes: [
      node(1, "Loader", [inp("ckpt", "COMBO", null, true)], [out("MODEL", "MODEL", [1])], ["m.safetensors"]),
      node(2, "Sampler", [inp("model", "MODEL", 1), inp("steps", "INT", null, true), inp("text", "STRING", null, true)], [out("LATENT", "LATENT", [2])], [8, "紅色紙船"]),
      node(3, "Saver", [inp("samples", "LATENT", 2), inp("prefix", "STRING", null, true)], [], ["out"]),
    ],
    links: [[1, 1, 0, 2, 0, "MODEL"], [2, 2, 0, 3, 0, "LATENT"]],
  };
}

test("LiteGraph 基本圖可編譯且與手寫 API Prompt 一致", () => {
  const result = importWorkflow(simpleGraph(), OBJECT_INFO);
  assert.equal(result.format, "litegraph");
  assert.deepEqual(result.problems, []);
  assert.equal(result.ok, true);
  assert.deepEqual(result.prompt["2"].inputs.model, ["1", 0]);
  assert.equal(result.prompt["2"].inputs.steps, 8);
  assert.equal(result.prompt["2"].inputs.text, "紅色紙船");
  assert.deepEqual(result.prompt["3"].inputs.samples, ["2", 0]);
});

test("SetNode／GetNode 降解為直接連線，且不修改輸入物件", () => {
  const graph = {
    nodes: [
      node(1, "Loader", [inp("ckpt", "COMBO", null, true)], [out("MODEL", "MODEL", [1])], ["m.safetensors"]),
      node(10, "SetNode", [inp("MODEL", "MODEL", 1)], [out("*", "*", [])], ["主模型"]),
      node(11, "GetNode", [], [out("MODEL", "MODEL", [3])], ["主模型"]),
      node(2, "Sampler", [inp("model", "MODEL", 3), inp("steps", "INT", null, true), inp("text", "STRING", null, true)], [out("LATENT", "LATENT", [2])], [4, "x"]),
      node(3, "Saver", [inp("samples", "LATENT", 2), inp("prefix", "STRING", null, true)], [], ["out"]),
    ],
    links: [[1, 1, 0, 10, 0, "MODEL"], [3, 11, 0, 2, 0, "MODEL"], [2, 2, 0, 3, 0, "LATENT"]],
  };
  const before = JSON.stringify(graph);
  const result = importWorkflow(graph, OBJECT_INFO);
  assert.deepEqual(result.problems, []);
  assert.deepEqual(result.prompt["2"].inputs.model, ["1", 0]);
  assert.ok(!Object.values(result.prompt).some((n) => n.class_type === "SetNode" || n.class_type === "GetNode"));
  assert.equal(JSON.stringify(graph), before);
});

test("GetNode 找不到或對應到重複 SetNode 時 fail closed", () => {
  const orphan = {
    nodes: [node(11, "GetNode", [], [out("MODEL", "MODEL", [3])], ["不存在"]),
      node(2, "Sampler", [inp("model", "MODEL", 3), inp("steps", "INT", null, true), inp("text", "STRING", null, true)], [out("LATENT", "LATENT", [])], [4, "x"])],
    links: [[3, 11, 0, 2, 0, "MODEL"]],
  };
  const result = importWorkflow(orphan, OBJECT_INFO);
  assert.equal(result.ok, false);
  assert.ok(result.problems.some((p) => p.code === "SET_GET_UNRESOLVED"));
  const dup = lowerSetGetNodes({ nodes: [node(1, "SetNode", [], [], ["A"]), node(2, "SetNode", [], [], ["A"])], links: [] });
  assert.ok(dup.problems.some((p) => p.code === "SET_GET_UNRESOLVED" && p.message.includes("重複")));
});

test("Subgraph 有 promoted widgets 時拒絕（Neko 不會套用外層參數）", () => {
  const graph = simpleGraph();
  const sgId = "0f0e0d0c-0000-4000-8000-000000000001";
  graph.definitions = { subgraphs: [{ id: sgId, nodes: [node(5, "Loader", [], [out("MODEL", "MODEL", [])], ["m.safetensors"])], links: [], inputs: [], outputs: [] }] };
  graph.nodes.push({ ...node(20, sgId, [], [], []), properties: { proxyWidgets: [["5", "ckpt"]] } });
  const result = importWorkflow(graph, OBJECT_INFO);
  assert.equal(result.ok, false);
  assert.ok(result.problems.some((p) => p.code === "SUBGRAPH_PROMOTED_WIDGETS_UNSUPPORTED"));
});

test("新版 Subgraph promoted widgets（實例 inputs 帶 widget、widgets_values 存值）也拒絕", () => {
  const graph = simpleGraph();
  const sgId = "0f0e0d0c-0000-4000-8000-000000000003";
  graph.definitions = { subgraphs: [{ id: sgId, nodes: [node(5, "Loader", [], [out("MODEL", "MODEL", [])], ["m.safetensors"])], links: [], inputs: [], outputs: [] }] };
  graph.nodes.push(node(22, sgId, [inp("ckpt", "COMBO", null, true)], [], ["other.safetensors"]));
  const result = importWorkflow(graph, OBJECT_INFO);
  assert.equal(result.ok, false);
  assert.ok(result.problems.some((p) => p.code === "SUBGRAPH_PROMOTED_WIDGETS_UNSUPPORTED"));
});

test("編譯後值與儲存值不同（例如模型檔名被替換）時回報 WIDGET_VALUE_CHANGED", () => {
  const graph = simpleGraph();
  graph.nodes[0].widgets_values = ["m_old_variant.safetensors"];
  const info = structuredClone(OBJECT_INFO);
  info.Loader.input.required.ckpt = [["m_new_variant.safetensors", "m.safetensors"], {}];
  const result = importWorkflow(graph, info);
  assert.equal(result.ok, false);
  assert.ok(result.problems.some((p) => p.code === "WIDGET_VALUE_CHANGED" || p.code === "VALUE_NOT_AVAILABLE" || p.code === "MISSING_INPUT"));
});

test("Subgraph 內缺少節點規格時回報 MISSING_NODE", () => {
  const graph = simpleGraph();
  const sgId = "0f0e0d0c-0000-4000-8000-000000000002";
  graph.definitions = { subgraphs: [{ id: sgId, nodes: [node(6, "CustomOnlyNode", [], [], [])], links: [], inputs: [], outputs: [] }] };
  graph.nodes.push(node(21, sgId, [], [], []));
  const result = importWorkflow(graph, OBJECT_INFO);
  assert.equal(result.ok, false);
  assert.ok(result.problems.some((p) => p.code === "MISSING_NODE" && p.message.includes("CustomOnlyNode")));
});

test("V3 動態輸入節點一律要求改用 API JSON", () => {
  const graph = simpleGraph();
  graph.nodes.push(node(30, "Grow", [inp("images", "IMAGE", null)], [out("IMAGE", "IMAGE", [])], []));
  const result = importWorkflow(graph, OBJECT_INFO);
  assert.equal(result.ok, false);
  assert.ok(result.problems.some((p) => p.code === "DYNAMIC_INPUT_UNSUPPORTED"));
});

test("API JSON：合法者通過；懸空連線、缺輸入、隨機提示詞語法、未知節點都被拒絕", () => {
  const good = {
    "1": { class_type: "Loader", inputs: { ckpt: "m.safetensors" } },
    "2": { class_type: "Sampler", inputs: { model: ["1", 0], steps: 6, text: "固定文字" } },
    "3": { class_type: "Saver", inputs: { samples: ["2", 0], prefix: "o" } },
  };
  const ok = importWorkflow(good, OBJECT_INFO);
  assert.equal(ok.format, "api");
  assert.equal(ok.ok, true);
  const bad = structuredClone(good);
  bad["2"].inputs.model = ["99", 0];
  bad["2"].inputs.text = "{紅色|藍色}紙船";
  delete bad["3"].inputs.prefix;
  bad["4"] = { class_type: "NotInstalled", inputs: {} };
  bad["5"] = { class_type: "Saver", inputs: { samples: ["1", 3], prefix: "x" } };
  const codes = validateApiPrompt(bad, OBJECT_INFO).map((p) => p.code).sort();
  assert.deepEqual(codes, ["DANGLING_LINK", "DANGLING_LINK", "DYNAMIC_PROMPT_UNSUPPORTED", "MISSING_INPUT", "MISSING_NODE"]);
  assert.equal(importWorkflow(bad, OBJECT_INFO).ok, false);
});

test("沒有 object_info 或格式不明時 fail closed", () => {
  assert.equal(importWorkflow(simpleGraph(), null).problems[0].code, "OBJECT_INFO_REQUIRED");
  assert.equal(importWorkflow({ hello: 1 }, OBJECT_INFO).problems[0].code, "INVALID_WORKFLOW");
  assert.equal(importWorkflow("not json", OBJECT_INFO).ok, false);
});
