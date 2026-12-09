import { api } from "@/api/client";
import type { ApiPromptMap, WorkflowMapping } from "@/lib/workflowMapping";

// ---- 型別：對應 backend/app/api/admin/workflows.py ----

export type WorkflowProblem = { code: string; node?: string; message: string };

export type WorkflowVersion = {
  key: string;
  workflow_id: string;
  version: string;
  name: string | null;
  status: "BUILTIN" | "PENDING_REVIEW" | "APPROVED" | "REJECTED";
  enabled: boolean;
  task_category: string;
  output_type: string;
  served_model_ids: string[];
  import_format: string;
  template_sha256?: string;
  parameters: Record<string, { type: "string" | "int" | "float" | "enum" | "seed"; label: string; required?: boolean; default?: unknown; min?: number; max?: number; multiple_of?: number; choices?: string[]; advanced?: boolean }>;
  lora_policy?: { compatible_loras: string[] };
  outputs?: { node: string; kind: string }[];
  required_models?: { node: string; input: string; role: string; folder: string }[];
  import_report?: { checked: boolean; problems: WorkflowProblem[]; node_count?: number } | null;
  review_note?: string;
  reviewed_at?: string | null;
  created_at?: string | null;
  prompt?: ApiPromptMap;
};

export type WorkflowList = {
  builtin: WorkflowVersion[];
  imported: WorkflowVersion[];
  meta: { page: number; page_size: number; total: number };
  trusted_custom_nodes: string[];
};

export type ObjectInfoResponse = { online: boolean; runtime: string | null; node_count: number; object_info: Record<string, any>; trusted_custom_nodes: string[] };

const base = "/api/admin/workflows";
const json = (body: unknown) => ({ body: JSON.stringify(body) });
const seg = (workflowId: string, version: string) => `${base}/${encodeURIComponent(workflowId)}/${encodeURIComponent(version)}`;

export const workflowsApi = {
  list: (page: number, pageSize: number, status?: string) =>
    api<WorkflowList>(`${base}?page=${page}&page_size=${pageSize}${status ? `&status=${status}` : ""}`),
  objectInfo: () => api<ObjectInfoResponse>(`${base}/object-info`),
  detail: (workflowId: string, version: string) => api<WorkflowVersion>(seg(workflowId, version)),
  importWorkflow: (body: { workflow_id: string; name: string; import_format: "api" | "litegraph"; prompt: ApiPromptMap; mapping: WorkflowMapping }) =>
    api<WorkflowVersion>(`${base}/import`, { method: "POST", ...json(body) }),
  approve: (workflowId: string, version: string, note: string, enable: boolean) =>
    api<WorkflowVersion>(`${seg(workflowId, version)}/approve`, { method: "POST", ...json({ note, enable }) }),
  reject: (workflowId: string, version: string, note: string) =>
    api<WorkflowVersion>(`${seg(workflowId, version)}/reject`, { method: "POST", ...json({ note }) }),
  setEnabled: (workflowId: string, version: string, enabled: boolean) =>
    api<WorkflowVersion>(`${seg(workflowId, version)}/${enabled ? "enable" : "disable"}`, { method: "POST", ...json({}) }),
};
