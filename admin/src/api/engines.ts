import { api } from "@/api/client";

// ---- 型別：對應 backend/app/api/admin/engines.py ----

export type ManifestComponent = {
  id: string;
  label: string;
  role: string;
  kind: "file" | "dir";
  required: boolean;
  extensions: string[];
  formats: string[];
  binding: string;
  description: string;
};

export type ManifestOption = {
  id: string;
  label: string;
  type: "bool" | "int" | "float" | "string" | "enum";
  default: unknown;
  choices: string[];
  min: number | null;
  max: number | null;
  description: string;
};

export type Compatibility = {
  compatible: boolean;
  problems: { code: string; message: string }[];
  adapter_id: string;
  runtime_kind: string;
  engine_slot: string;
};

export type EngineManifest = {
  key: string;
  manifest_id: string;
  manifest_version: string;
  engine_id: string;
  engine_version: string;
  model_id: string;
  model_name: string;
  architecture: string;
  model_format: string;
  capability: "video" | "image";
  adapter_id: string;
  api_protocol: string;
  runtime: { kind: string; served_model_id: string; default_port: number; executable_hint: string; min_version: string };
  components: ManifestComponent[];
  options: ManifestOption[];
  hardware: { accelerator: string; min_vram_gb: number; recommended_vram_gb: number; notes: string };
  quantization: string;
  supported_capabilities: string[];
  input_formats: string[];
  output_formats: string[];
  description: string;
  engine_slot: string;
  compatibility: Compatibility;
};

export type ProfileRuntime = {
  executable: string;
  working_dir: string;
  host: string;
  port: number | null;
  log_file: string;
  extra_args: string[];
  startup_timeout_sec?: number | null;
};

export type EngineProfile = {
  id: string;
  name: string;
  manifest_id: string;
  manifest_version: string;
  component_paths: Record<string, string>;
  options: Record<string, unknown>;
  runtime: ProfileRuntime;
  enabled: boolean;
  revision: number;
  capability?: "video" | "image";
  engine_slot?: string;
  config_state?: string;
  issues?: { component: string; code: string; message: string }[];
  active_for?: string[];
  compatibility?: Compatibility;
};

export type ComputeSelection = {
  capability: "video" | "image";
  source: "local" | "cloud";
  profile_id: string | null;
  cloud_model_id: string;
  applied_profile_revision: number | null;
  updated_at: string | null;
};

export type CheckItem = { id: string; label: string; status: "PASS" | "FAIL" | "WARN" | "BLOCKED" | "NOT_RUN"; message: string; detail: Record<string, unknown> };
export type EngineReport = { ok: boolean; state: string; items: CheckItem[]; [key: string]: unknown };

export type EnginesOverview = {
  manifests: EngineManifest[];
  manifest_issues: { source: string; error: string }[];
  adapters: { adapter_id: string; label: string; capability: string; runtime_kinds: string[]; api_protocols: string[] }[];
  runtimes: { kind: string; label: string; implemented: boolean; provider_protocol: string }[];
  profiles: EngineProfile[];
  selection: Record<"video" | "image", ComputeSelection>;
  default_models: { text_model: string; image_model: string; video_model: string; audio_model: string };
  cloud: {
    channels: { id: string; name: string; base_url: string; has_api_key: boolean; enabled: boolean; protocol: string; model_count: number }[];
    models: Record<"video" | "image", { id: string; name: string }[]>;
  };
  controller: {
    configured: boolean;
    has_token: boolean;
    endpoint: string;
    reachable: boolean | null;
    authorized?: boolean;
    supports_management?: boolean;
    error?: string;
    gpu?: { available: boolean; name: string; memory_used_mib: number | null; memory_total_mib: number | null };
    configured_engines?: string[];
    status?: { state: string; engine: string; model_id: string; pid: number | null; vram_used_mib: number | null };
  };
  engine_hooks: Record<string, { configured: boolean; mode: string; error: string }>;
};

export type FsEntry = { name: string; path: string; type: "file" | "dir"; size_bytes: number | null };
export type FsListing = { path: string; parent: string | null; roots: { path: string; exists: boolean }[]; entries: FsEntry[]; truncated: boolean };

export type TestTask = {
  task_id: number;
  status: string;
  provider_status: string | null;
  provider_task_id: string | null;
  error_code: string | null;
  error: string;
  progress_percent: number;
  started_at: string | null;
  finished_at: string | null;
  urls: string[];
  model_id: string | null;
};

// ---- API ----

const base = "/api/admin/engines";
const json = (body: unknown): RequestInit => ({ body: JSON.stringify(body) });

export const enginesApi = {
  syncPacks: () => api<import("@/lib/packSync").SyncResult>(`${base}/model-packs/sync`, { method: "POST" }),
  overview: () => api<EnginesOverview>(`${base}/overview`),
  createProfile: (body: Partial<EngineProfile> & { manifest_id: string }) =>
    api<EngineProfile>(`${base}/profiles`, { method: "POST", ...json(body) }),
  updateProfile: (id: string, body: Partial<EngineProfile> & { expected_revision?: number }) =>
    api<EngineProfile>(`${base}/profiles/${encodeURIComponent(id)}`, { method: "PATCH", ...json(body) }),
  deleteProfile: (id: string) => api<{ ok: boolean }>(`${base}/profiles/${encodeURIComponent(id)}`, { method: "DELETE" }),
  importController: () => api<{ imported: EngineProfile[] }>(`${base}/profiles/import-controller`, { method: "POST" }),
  validate: (id: string) => api<EngineReport>(`${base}/profiles/${encodeURIComponent(id)}/validate`, { method: "POST" }),
  apply: (id: string) => api<Record<string, unknown>>(`${base}/profiles/${encodeURIComponent(id)}/apply`, { method: "POST" }),
  health: (id: string) => api<EngineReport>(`${base}/profiles/${encodeURIComponent(id)}/health`, { method: "POST" }),
  load: (id: string) => api<EngineReport>(`${base}/profiles/${encodeURIComponent(id)}/load`, { method: "POST" }),
  unload: (id: string) => api<EngineReport>(`${base}/profiles/${encodeURIComponent(id)}/unload`, { method: "POST" }),
  testInference: (id: string, body: { prompt?: string; duration?: number }) =>
    api<{ task_id: number; model_id: string; status: string }>(`${base}/profiles/${encodeURIComponent(id)}/test-inference`, { method: "POST", ...json(body) }),
  testTask: (taskId: number) => api<TestTask>(`${base}/test-tasks/${taskId}`),
  setComputeSource: (capability: "video" | "image", body: { source: "local" | "cloud"; profile_id?: string | null; cloud_model_id?: string | null }) =>
    api<{ capability: string; source: string; default_model: string }>(`${base}/compute-sources/${capability}`, { method: "PUT", ...json(body) }),
  browse: (path: string, extensions: string[] = []) =>
    api<FsListing>(`${base}/fs?path=${encodeURIComponent(path)}&extensions=${encodeURIComponent(extensions.join(","))}`),
};
