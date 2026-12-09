// PRINTFILM 自有程式碼（非 Neko 原始碼）：包裝 Neko 的 compileLiteGraphToApiPrompt，提供 fail-closed 的 Workflow 匯入。
//
// 實測（143 組 ComfyUI 原生 PNG 內嵌 workflow/prompt 對照）發現 Neko 編譯器在以下情況與原生前端輸出不一致，
// 因此這些情況一律回報問題碼並拒絕，不猜測、不輸出「看起來可以跑」的 Graph：
//   - Subgraph 的 promoted widgets（properties.proxyWidgets）不會套用到內部節點 → SUBGRAPH_PROMOTED_WIDGETS_UNSUPPORTED
//   - V3 動態輸入（COMFY_DYNAMICCOMBO_V3／COMFY_AUTOGROW_V3）的子欄位不會輸出 → DYNAMIC_INPUT_UNSUPPORTED
//   - 連到虛擬 PrimitiveNode 等的連線會殘留成懸空連線 → DANGLING_LINK
//   - 原生前端會展開的 dynamicPrompts `{a|b}` 語法不會處理 → DYNAMIC_PROMPT_UNSUPPORTED
//   - KJNodes 的 SetNode／GetNode 不在編譯器處理範圍：由本檔先降解；無法唯一解析 → SET_GET_UNRESOLVED
//   - 編譯器會把找不到的模型檔名「模糊比對」成另一個存在的檔案、或在 widgets 版面不符時錯位填值：
//     編譯後的每個純量輸入都必須與原 workflow 儲存的值完全相同 → WIDGET_VALUE_CHANGED
// 遇到上述任一狀況時，請改從 ComfyUI「Export (API)」取得 API JSON 匯入（format=api 直接驗證）。
import { compileLiteGraphToApiPrompt, type ApiPrompt } from './workflowCompiler.ts';

export type ImportProblemCode =
  | 'INVALID_WORKFLOW'
  | 'MISSING_NODE'
  | 'MISSING_INPUT'
  | 'DANGLING_LINK'
  | 'DYNAMIC_INPUT_UNSUPPORTED'
  | 'DYNAMIC_PROMPT_UNSUPPORTED'
  | 'SUBGRAPH_PROMOTED_WIDGETS_UNSUPPORTED'
  | 'SET_GET_UNRESOLVED'
  | 'WIDGET_VALUE_CHANGED'
  | 'VALUE_NOT_AVAILABLE'
  | 'COMPILE_FAILED'
  | 'OBJECT_INFO_REQUIRED';

export interface ImportProblem {
  code: ImportProblemCode;
  node?: string;
  message: string;
}

export interface WorkflowImportResult {
  ok: boolean;
  format: 'api' | 'litegraph' | 'unknown';
  prompt: ApiPrompt | null;
  problems: ImportProblem[];
}

type ObjectInfo = Record<string, any>;
type LiteNode = { id: number | string; type: string; mode?: number; inputs?: any[]; outputs?: any[]; widgets_values?: unknown; properties?: Record<string, any> };
type LiteLink = [number, number | string, number, number | string, number, string];

const DYNAMIC_INPUT_TYPES = new Set(['COMFY_DYNAMICCOMBO_V3', 'COMFY_AUTOGROW_V3']);
const SET_GET_TYPES = new Set(['SetNode', 'GetNode']);
const DYNAMIC_PROMPT_RE = /\{[^{}]*\|[^{}]*\}/;

/** 判斷是否為 ComfyUI API 格式（{ id: { class_type, inputs } }）。 */
export function isApiPrompt(raw: unknown): raw is ApiPrompt {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return false;
  const values = Object.values(raw as Record<string, unknown>);
  return values.length > 0 && values.every((v) => !!v && typeof v === 'object' && typeof (v as any).class_type === 'string');
}

/** 判斷是否為 LiteGraph（UI）格式。 */
function isLiteGraph(raw: unknown): raw is { nodes: LiteNode[]; links: LiteLink[]; definitions?: any } {
  return !!raw && typeof raw === 'object' && Array.isArray((raw as any).nodes) && Array.isArray((raw as any).links ?? []);
}

/** object_info 中某節點的輸入規格（required + optional）。 */
function inputSpecs(def: any): Record<string, any> {
  return { ...(def?.input?.required ?? {}), ...(def?.input?.optional ?? {}) };
}

/** 規格中的輸入型別名稱（舊格式 list 代表 COMBO）。 */
function specType(spec: unknown): string {
  if (!Array.isArray(spec)) return '';
  return Array.isArray(spec[0]) ? 'COMBO' : String(spec[0] ?? '');
}

/**
 * 將 SetNode／GetNode 降解為直接連線（不修改輸入物件）。
 * 每個 GetNode 依名稱對應唯一的 SetNode，連線改接 SetNode 的上游來源；名稱缺失、重複或成環一律回報問題。
 */
export function lowerSetGetNodes(workflow: { nodes: LiteNode[]; links: LiteLink[] }): { workflow: { nodes: LiteNode[]; links: LiteLink[] }; problems: ImportProblem[] } {
  const problems: ImportProblem[] = [];
  const nodes = workflow.nodes.filter(Boolean);
  if (!nodes.some((n) => SET_GET_TYPES.has(n.type))) return { workflow, problems };
  const links = (workflow.links ?? []).map((l) => [...l] as LiteLink);
  const linkById = new Map(links.map((l) => [Number(l[0]), l]));
  const nameOf = (n: LiteNode) => (Array.isArray(n.widgets_values) ? String(n.widgets_values[0] ?? '') : '').trim();
  const setters = new Map<string, LiteNode>();
  for (const n of nodes.filter((x) => x.type === 'SetNode')) {
    const name = nameOf(n);
    if (!name || setters.has(name)) {
      problems.push({ code: 'SET_GET_UNRESOLVED', node: String(n.id), message: name ? `SetNode 名稱重複：${name}` : 'SetNode 沒有名稱' });
      continue;
    }
    setters.set(name, n);
  }
  const byId = new Map(nodes.map((n) => [String(n.id), n]));
  /** 追溯 GetNode 的實際來源（可能經過多層 Set/Get）。 */
  const resolve = (getter: LiteNode, depth = 0): [number | string, number, string] | null => {
    if (depth > 32) return null;
    const setter = setters.get(nameOf(getter));
    const inLink = setter?.inputs?.find((i: any) => i?.link != null)?.link;
    const src = inLink != null ? linkById.get(Number(inLink)) : undefined;
    if (!src) return null;
    const origin = byId.get(String(src[1]));
    if (origin?.type === 'GetNode') return resolve(origin, depth + 1);
    if (origin?.type === 'SetNode') return null;
    return [src[1], src[2], src[5]];
  };
  for (const link of links) {
    const origin = byId.get(String(link[1]));
    if (origin?.type !== 'GetNode') continue;
    const target = resolve(origin);
    if (!target) {
      problems.push({ code: 'SET_GET_UNRESOLVED', node: String(origin.id), message: `GetNode「${nameOf(origin) || '?'}」找不到唯一的 SetNode 來源` });
      continue;
    }
    link[1] = target[0];
    link[2] = target[1];
  }
  const removed = new Set(nodes.filter((n) => SET_GET_TYPES.has(n.type)).map((n) => String(n.id)));
  const keptLinks = links.filter((l) => !removed.has(String(l[3])));
  return { workflow: { ...workflow, nodes: nodes.filter((n) => !removed.has(String(n.id))), links: keptLinks }, problems };
}

/** 編譯前檢查：Subgraph promoted widgets、V3 動態輸入、缺少節點規格。 */
function precheck(workflow: { nodes: LiteNode[]; definitions?: any }, objectInfo: ObjectInfo): ImportProblem[] {
  const problems: ImportProblem[] = [];
  const subgraphs = new Map<string, any>((workflow.definitions?.subgraphs ?? []).filter((s: any) => s?.id).map((s: any) => [s.id, s]));
  const all: LiteNode[] = [...workflow.nodes, ...[...subgraphs.values()].flatMap((s: any) => (Array.isArray(s.nodes) ? s.nodes : []))];
  const virtual = new Set(['Note', 'MarkdownNote', 'PrimitiveNode', 'Reroute', 'Label (rgthree)']);
  for (const node of all) {
    if (!node || node.mode === 2 || node.mode === 4 || virtual.has(node.type)) continue;
    if (subgraphs.has(node.type)) {
      // 兩種 promoted widgets 格式：舊版 properties.proxyWidgets；新版實例 inputs 帶 widget 並在 widgets_values 存值
      const proxy = node.properties?.proxyWidgets;
      const wv = node.widgets_values;
      const hasValues = Array.isArray(wv) ? wv.length > 0 : !!wv && typeof wv === 'object' && Object.keys(wv as object).length > 0;
      const widgetInputs = (node.inputs ?? []).some((i: any) => i && i.widget);
      if ((Array.isArray(proxy) && proxy.length) || hasValues || widgetInputs) {
        problems.push({ code: 'SUBGRAPH_PROMOTED_WIDGETS_UNSUPPORTED', node: String(node.id), message: 'Subgraph 有提升到外層的參數（promoted widgets），無法可靠編譯；請改用 API JSON' });
      }
      continue;
    }
    const def = objectInfo[node.type];
    if (!def) {
      problems.push({ code: 'MISSING_NODE', node: String(node.id), message: `ComfyUI 沒有節點 ${node.type}（缺少 Custom Node 或版本不符）` });
      continue;
    }
    for (const [name, spec] of Object.entries(inputSpecs(def))) {
      if (DYNAMIC_INPUT_TYPES.has(specType(spec))) {
        problems.push({ code: 'DYNAMIC_INPUT_UNSUPPORTED', node: String(node.id), message: `${node.type}.${name} 是 V3 動態輸入，請改用 API JSON` });
      }
    }
  }
  return problems;
}

/** COMBO 選項（支援舊格式 [[...], {}] 與新格式 ["COMBO", {options: [...]}]）。 */
function comboOptions(spec: unknown): unknown[] | null {
  if (!Array.isArray(spec)) return null;
  if (Array.isArray(spec[0])) return spec[0];
  const options = (spec[1] as any)?.options;
  return Array.isArray(options) ? options : null;
}

/** 規格是否為「連線型」輸入（MODEL、IMAGE 等大寫型別，非 widget）。 */
function isLinkSpec(spec: unknown): boolean {
  const type = specType(spec);
  return !!type && !['INT', 'FLOAT', 'STRING', 'BOOLEAN', 'COMBO'].includes(type) && !DYNAMIC_INPUT_TYPES.has(type);
}

/**
 * Widget 往返檢查：編譯結果中每個非連線輸入的值，都必須「完全等於」原節點 widgets_values 裡的某個值。
 * 用來攔截模型檔名被模糊替換、widgets 錯位、型別被改寫（數字變字串）等情況；dynamicPrompts 欄位含 `{}` 也拒絕。
 */
function verifyWidgetRoundTrip(workflow: { nodes: LiteNode[] }, prompt: ApiPrompt, objectInfo: ObjectInfo): ImportProblem[] {
  const problems: ImportProblem[] = [];
  const byId = new Map(workflow.nodes.filter(Boolean).map((n) => [String(n.id), n]));
  for (const [id, compiled] of Object.entries(prompt)) {
    const original = byId.get(id);
    if (!original || original.type !== compiled.class_type) continue;
    const saved = Array.isArray(original.widgets_values)
      ? original.widgets_values
      : original.widgets_values && typeof original.widgets_values === 'object' ? Object.values(original.widgets_values as Record<string, unknown>) : [];
    const allowed = new Set(saved.map((v) => JSON.stringify(v)));
    const specs = inputSpecs(objectInfo[compiled.class_type]);
    for (const [name, value] of Object.entries(compiled.inputs ?? {})) {
      if (Array.isArray(value) && value.length === 2 && typeof value[0] === 'string') continue;
      const spec = specs[name];
      if (!spec || isLinkSpec(spec)) continue;
      if (!allowed.has(JSON.stringify(value))) {
        problems.push({ code: 'WIDGET_VALUE_CHANGED', node: id, message: `${compiled.class_type}.${name} 編譯後的值與原 Workflow 不同（可能是模型檔名被替換或 widgets 錯位）` });
      } else if (typeof value === 'string' && /[{}]/.test(value) && Array.isArray(spec) && spec[1]?.dynamicPrompts) {
        problems.push({ code: 'DYNAMIC_PROMPT_UNSUPPORTED', node: id, message: `${compiled.class_type}.${name} 含 {} 語法，原生前端會先展開；請改為不含大括號的文字或使用 API JSON` });
      }
    }
  }
  return problems;
}

/** 驗證 API Prompt：節點存在、必填輸入、連線目標與輸出槽位、dynamicPrompts 語法。 */
export function validateApiPrompt(prompt: ApiPrompt, objectInfo: ObjectInfo): ImportProblem[] {
  const problems: ImportProblem[] = [];
  for (const [id, node] of Object.entries(prompt)) {
    const def = objectInfo[node.class_type];
    if (!def) {
      problems.push({ code: 'MISSING_NODE', node: id, message: `ComfyUI 沒有節點 ${node.class_type}` });
      continue;
    }
    const specs = inputSpecs(def);
    for (const name of Object.keys(def?.input?.required ?? {})) {
      if (!(name in (node.inputs ?? {})) && !DYNAMIC_INPUT_TYPES.has(specType(specs[name]))) {
        problems.push({ code: 'MISSING_INPUT', node: id, message: `${node.class_type} 缺少必填輸入 ${name}` });
      }
    }
    for (const [name, value] of Object.entries(node.inputs ?? {})) {
      if (DYNAMIC_INPUT_TYPES.has(specType(specs[name]))) {
        problems.push({ code: 'DYNAMIC_INPUT_UNSUPPORTED', node: id, message: `${node.class_type}.${name} 是 V3 動態輸入` });
      }
      if (Array.isArray(value) && value.length === 2 && typeof value[0] === 'string' && typeof value[1] === 'number') {
        const target = prompt[value[0]];
        const outputs = target ? objectInfo[target.class_type]?.output : undefined;
        if (!target || (Array.isArray(outputs) && value[1] >= outputs.length)) {
          problems.push({ code: 'DANGLING_LINK', node: id, message: `${node.class_type}.${name} 連到不存在的輸出 ${value[0]}:${value[1]}` });
        }
      } else if (specType(specs[name]) === 'COMBO' && !specs[name]?.[1]?.image_upload) {
        const options = comboOptions(specs[name]);
        if (options && !options.some((o) => JSON.stringify(o) === JSON.stringify(value))) {
          problems.push({ code: 'VALUE_NOT_AVAILABLE', node: id, message: `${node.class_type}.${name} 的值不在 ComfyUI 可用清單（缺少模型檔或選項）` });
        }
      } else if (typeof value === 'string' && DYNAMIC_PROMPT_RE.test(value) && specType(specs[name]) === 'STRING') {
        problems.push({ code: 'DYNAMIC_PROMPT_UNSUPPORTED', node: id, message: `${node.class_type}.${name} 含 {a|b} 隨機語法，原生前端會先展開；請改為固定文字` });
      }
    }
  }
  return problems;
}

/**
 * 匯入 Workflow：API JSON 直接驗證；LiteGraph 先降解 Set/Get、做前置檢查，再交由 Neko 編譯並驗證結果。
 * 只要有任何問題 ok=false，prompt 仍回傳供除錯顯示，但呼叫端不可派發。
 */
export function importWorkflow(raw: unknown, objectInfo: ObjectInfo | null): WorkflowImportResult {
  if (!objectInfo || !Object.keys(objectInfo).length) {
    return { ok: false, format: 'unknown', prompt: null, problems: [{ code: 'OBJECT_INFO_REQUIRED', message: '需要 ComfyUI /object_info 才能驗證 Workflow' }] };
  }
  if (isApiPrompt(raw)) {
    const problems = validateApiPrompt(raw, objectInfo);
    return { ok: problems.length === 0, format: 'api', prompt: raw, problems };
  }
  if (!isLiteGraph(raw)) {
    return { ok: false, format: 'unknown', prompt: null, problems: [{ code: 'INVALID_WORKFLOW', message: '不是 ComfyUI Workflow（UI 或 API 格式）' }] };
  }
  const lowered = lowerSetGetNodes({ ...(raw as any), nodes: raw.nodes, links: raw.links ?? [] });
  const problems = [...lowered.problems, ...precheck(lowered.workflow as any, objectInfo)];
  let prompt: ApiPrompt | null = null;
  try {
    prompt = compileLiteGraphToApiPrompt(lowered.workflow, objectInfo);
  } catch (error) {
    problems.push({ code: 'COMPILE_FAILED', message: `編譯失敗：${error instanceof Error ? error.message : String(error)}` });
  }
  if (prompt) {
    const seen = new Set(problems.map((p) => `${p.code}:${p.node ?? ''}`));
    for (const p of [...verifyWidgetRoundTrip(lowered.workflow, prompt, objectInfo), ...validateApiPrompt(prompt, objectInfo)]) {
      if (!seen.has(`${p.code}:${p.node ?? ''}`)) problems.push(p);
    }
  }
  return { ok: problems.length === 0 && !!prompt, format: 'litegraph', prompt, problems };
}
