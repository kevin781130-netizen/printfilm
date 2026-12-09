// PRINTFILM 自有程式碼：由 API Prompt 與 ComfyUI /object_info 推導 Workflow 錨點映射建議，並組成匯入請求。
// 全部是純函數：建議只是預設值，管理員可以逐項修改；後端仍會逐項重新驗證（錨點必須是存在的純量輸入、輸出節點、必要模型）。

export type ApiNode = { class_type: string; inputs: Record<string, unknown> };
export type ApiPromptMap = Record<string, ApiNode>;
type ObjectInfo = Record<string, any>;

export type ParamSpec = {
  type: "string" | "int" | "float" | "enum" | "seed";
  label: string;
  required?: boolean;
  default?: unknown;
  min?: number;
  max?: number;
  multiple_of?: number;
  choices?: string[];
  max_length?: number;
  advanced?: boolean;
  targets: [string, string][];
};

export type RequiredModel = { node: string; input: string; role: string; folder: string };
export type LoraAnchor = { id: string; kind: "model_only" | "model_clip"; model: [string, number]; clip?: [string, number]; label: string };

export type WorkflowMapping = {
  task_category: string;
  output_type: "image" | "video";
  model_family: string;
  served_model_ids: string[];
  required_models: RequiredModel[];
  parameters: Record<string, ParamSpec>;
  reference_media: { param: string; node: string; input: string; required: boolean; label: string }[];
  lora_anchors: LoraAnchor[];
  lora_policy: { compatible_loras: string[] };
  outputs: { node: string; kind: string }[];
};

export const TASK_CATEGORIES: { value: string; label: string; output: "image" | "video" }[] = [
  { value: "text_to_image", label: "文生圖", output: "image" },
  { value: "image_edit", label: "圖片編輯（參考圖）", output: "image" },
  { value: "image_to_image", label: "圖生圖", output: "image" },
  { value: "text_to_video", label: "文生影片", output: "video" },
  { value: "image_to_video", label: "圖生影片", output: "video" },
];

/** 載入模型檔案的輸入名稱 → ComfyUI 模型資料夾（用於依賴檢查與模型庫狀態）。 */
const MODEL_INPUTS: Record<string, { folder: string; role: string }> = {
  ckpt_name: { folder: "checkpoints", role: "checkpoint" },
  unet_name: { folder: "diffusion_models", role: "diffusion_model" },
  clip_name: { folder: "text_encoders", role: "text_encoder" },
  vae_name: { folder: "vae", role: "vae" },
  control_net_name: { folder: "controlnet", role: "controlnet" },
};

export const isLink = (value: unknown): boolean => Array.isArray(value) && value.length === 2 && typeof value[0] === "string" && typeof value[1] === "number";

/** 節點是否為輸出節點（依 /object_info 的 output_node）。 */
export function outputNodeIds(prompt: ApiPromptMap, objectInfo: ObjectInfo): string[] {
  return Object.entries(prompt).filter(([, n]) => objectInfo[n.class_type]?.output_node === true).map(([id]) => id);
}

/** 可作為參數錨點的純量輸入（非連線）。 */
export function scalarInputs(prompt: ApiPromptMap): { node: string; cls: string; input: string; value: unknown }[] {
  const rows: { node: string; cls: string; input: string; value: unknown }[] = [];
  for (const [id, n] of Object.entries(prompt)) {
    for (const [input, value] of Object.entries(n.inputs ?? {})) if (!isLink(value)) rows.push({ node: id, cls: n.class_type, input, value });
  }
  return rows;
}

/** 目前載入模型檔案的節點輸入（必要模型候選）。 */
export function modelInputs(prompt: ApiPromptMap): RequiredModel[] {
  const rows: RequiredModel[] = [];
  for (const [id, n] of Object.entries(prompt)) {
    for (const input of Object.keys(n.inputs ?? {})) {
      const meta = MODEL_INPUTS[input];
      if (meta && !isLink(n.inputs[input])) rows.push({ node: id, input, role: meta.role, folder: meta.folder });
    }
  }
  return rows;
}

const PARAM_GUESS: { name: string; match: (cls: string, input: string, value: unknown) => boolean; spec: Omit<ParamSpec, "targets"> }[] = [
  { name: "prompt", match: (c, i) => (i === "prompt" || (c === "CLIPTextEncode" && i === "text")) , spec: { type: "string", label: "提示詞", required: true, max_length: 7000 } },
  { name: "seed", match: (_c, i) => i === "seed" || i === "noise_seed", spec: { type: "seed", label: "Seed" } },
  { name: "steps", match: (_c, i) => i === "steps", spec: { type: "int", label: "步數", min: 1, max: 100, advanced: true } },
  { name: "cfg", match: (_c, i) => i === "cfg", spec: { type: "float", label: "CFG", min: 0, max: 30, advanced: true } },
  { name: "width", match: (_c, i) => i === "width", spec: { type: "int", label: "寬度", min: 256, max: 4096, multiple_of: 8 } },
  { name: "height", match: (_c, i) => i === "height", spec: { type: "int", label: "高度", min: 256, max: 4096, multiple_of: 8 } },
];

/** 推導參數錨點預設：每個參數取第一個符合的純量輸入；已有預設值的（steps/cfg/寬高）帶入目前值。 */
export function suggestParameters(prompt: ApiPromptMap): Record<string, ParamSpec> {
  const out: Record<string, ParamSpec> = {};
  const scalars = scalarInputs(prompt);
  for (const guess of PARAM_GUESS) {
    const hit = scalars.find((s) => guess.match(s.cls, s.input, s.value));
    if (!hit) continue;
    const spec: ParamSpec = { ...guess.spec, targets: [[hit.node, hit.input]] };
    if (typeof hit.value === "number" && guess.name !== "seed") spec.default = hit.value;
    out[guess.name] = spec;
  }
  return out;
}

/** LoRA 插入點建議：第一個載入主模型（Checkpoint／UNET）的節點輸出。 */
export function suggestLoraAnchors(prompt: ApiPromptMap): LoraAnchor[] {
  for (const [id, n] of Object.entries(prompt)) {
    if (n.class_type === "CheckpointLoaderSimple") {
      return [{ id: "model", kind: "model_clip", model: [id, 0], clip: [id, 1], label: "Checkpoint（MODEL＋CLIP）" }];
    }
    if (n.class_type === "UNETLoader") return [{ id: "model", kind: "model_only", model: [id, 0], label: "Diffusion 模型（僅 MODEL）" }];
  }
  return [];
}

/** 參考圖錨點建議：每個 LoadImage 節點一個參考槽。 */
export function suggestReferences(prompt: ApiPromptMap): WorkflowMapping["reference_media"] {
  return Object.entries(prompt).filter(([, n]) => n.class_type === "LoadImage")
    .map(([id], i) => ({ param: `reference_${i + 1}`, node: id, input: "image", required: true, label: `參考圖 ${i + 1}` }));
}

/** 整份映射的預設建議。 */
export function suggestMapping(prompt: ApiPromptMap, objectInfo: ObjectInfo): WorkflowMapping {
  const outputs = outputNodeIds(prompt, objectInfo);
  const isVideo = outputs.some((id) => /video/i.test(prompt[id].class_type));
  const refs = suggestReferences(prompt);
  return {
    task_category: isVideo ? (refs.length ? "image_to_video" : "text_to_video") : (refs.length ? "image_edit" : "text_to_image"),
    output_type: isVideo ? "video" : "image",
    model_family: "", served_model_ids: [],
    required_models: modelInputs(prompt),
    parameters: suggestParameters(prompt),
    reference_media: refs,
    lora_anchors: suggestLoraAnchors(prompt),
    lora_policy: { compatible_loras: [] },
    outputs: outputs.slice(0, 1).map((node) => ({ node, kind: isVideo ? "video" : "image" })),
  };
}

/** 本地檢查：回傳繁體中文問題清單（空代表可送出；後端仍會重新驗證）。 */
export function validateMapping(workflowId: string, prompt: ApiPromptMap, mapping: WorkflowMapping): string[] {
  const problems: string[] = [];
  if (!/^[a-z0-9][a-z0-9._-]{2,63}$/.test(workflowId)) problems.push("Workflow ID 只能使用小寫英數與 . _ -，長度 3～64");
  if (!mapping.served_model_ids.length) problems.push("請填寫對應的本機模型 ID（served model）");
  if (!mapping.outputs.length) problems.push("請選擇輸出節點");
  if (!mapping.required_models.length) problems.push("請至少標示一個必要模型");
  if (mapping.task_category.includes("edit") || mapping.task_category.startsWith("image_to")) {
    if (!mapping.reference_media.length) problems.push("此任務類型需要參考圖錨點（LoadImage 節點）");
  }
  for (const [name, spec] of Object.entries(mapping.parameters)) {
    for (const [node, input] of spec.targets) {
      const value = prompt[node]?.inputs?.[input];
      if (!prompt[node] || !(input in prompt[node].inputs)) problems.push(`參數「${name}」的錨點 ${node}.${input} 不存在`);
      else if (isLink(value)) problems.push(`參數「${name}」的錨點 ${node}.${input} 是連線，不能當作參數`);
    }
  }
  if (!mapping.parameters.prompt) problems.push("缺少提示詞（prompt）參數錨點");
  return problems;
}

/** 組成 POST /api/admin/workflows/import 的請求內容。 */
export function buildImportBody(workflowId: string, name: string, format: "api" | "litegraph", prompt: ApiPromptMap, mapping: WorkflowMapping) {
  return { workflow_id: workflowId, name, import_format: format, prompt, mapping };
}

/** 依參數規格產生表單欄位描述（動態參數 UI 與預覽共用）。 */
export function formFields(parameters: Record<string, Omit<ParamSpec, "targets"> & { targets?: unknown }>) {
  return Object.entries(parameters).map(([name, spec]) => ({
    name, label: spec.label || name, type: spec.type, required: !!spec.required, advanced: !!spec.advanced,
    default: spec.default, min: spec.min, max: spec.max, step: spec.multiple_of, choices: spec.choices,
  })).sort((a, b) => Number(a.advanced) - Number(b.advanced) || (a.name === "prompt" ? -1 : b.name === "prompt" ? 1 : 0));
}
