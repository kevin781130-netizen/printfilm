/**
 * Authoritative local provider, model readiness, engine hook, GPU residency,
 * and QC status view-model backed strictly by backend runtime APIs.
 *
 * Invariants:
 * - Backend `/api/capabilities/runtime-status` is the sole source of truth.
 * - Never fabricates READY / PASS when status is NOT_PROBED, NOT_RUN,
 *   EXTERNAL_BLOCKED, UNAVAILABLE, or ENGINE_NOT_CONFIGURED.
 */

export type ModelReadinessState =
  | "READY"
  | "AVAILABLE"
  | "UNAVAILABLE"
  | "EXTERNAL_BLOCKED"
  | "NOT_PROBED"
  | "DISABLED"
  | string;

export type QcState = "PASS" | "FAIL" | "NOT_RUN" | "EXTERNAL_BLOCKED" | string;

export interface LocalModelRuntimeItem {
  model_id: string;
  capability: string;
  readiness: ModelReadinessState;
  reachable: boolean | null;
  error_code: string;
  latency_ms?: number;
}

export interface LocalProviderRuntimeItem {
  channel_id: string;
  name: string;
  protocol: string;
  enabled: boolean;
  capabilities: string[];
  models: LocalModelRuntimeItem[];
}

export interface EngineHookRuntimeItem {
  engine: string;
  configured: boolean;
  mode: string;
  error: string;
}

export interface GpuResidencyRuntimeItem {
  engine: string;
  model_id: string;
  handoff_count: number;
  updated_at: number;
  verified: boolean;
  status: string;
}

export interface RuntimeStatusPayload {
  engine_hooks: Record<string, EngineHookRuntimeItem>;
  gpu: {
    active_lease_count: number;
    manual_recovery_required_count: number;
    recovery_state: string;
    residency: Record<string, GpuResidencyRuntimeItem>;
  };
  local_providers: LocalProviderRuntimeItem[];
  mcp: {
    default_readonly: boolean;
    tool_count: number;
  };
}

export interface StatusPresentation {
  label: string;
  tone: "ok" | "warn" | "error" | "muted";
  canGenerate: boolean;
}

export function presentModelReadiness(readiness: ModelReadinessState): StatusPresentation {
  switch (String(readiness || "").toUpperCase()) {
    case "READY":
      return { label: "已就绪 (READY)", tone: "ok", canGenerate: true };
    case "AVAILABLE":
      return { label: "可用 (AVAILABLE)", tone: "ok", canGenerate: true };
    case "UNAVAILABLE":
      return { label: "模型不可用 (UNAVAILABLE)", tone: "error", canGenerate: false };
    case "EXTERNAL_BLOCKED":
      return { label: "服务不可达 (EXTERNAL_BLOCKED)", tone: "error", canGenerate: false };
    case "DISABLED":
      return { label: "已停用 (DISABLED)", tone: "muted", canGenerate: false };
    default:
      return { label: "未探测 (NOT_PROBED)", tone: "warn", canGenerate: false };
  }
}

export function presentQcStatus(status: QcState): StatusPresentation {
  switch (String(status || "").toUpperCase()) {
    case "PASS":
      return { label: "QC 通过 (PASS)", tone: "ok", canGenerate: true };
    case "FAIL":
      return { label: "QC 失败 (FAIL)", tone: "error", canGenerate: false };
    case "EXTERNAL_BLOCKED":
      return { label: "QC 受外部阻塞 (EXTERNAL_BLOCKED)", tone: "warn", canGenerate: false };
    default:
      return { label: "QC 未执行 (NOT_RUN)", tone: "muted", canGenerate: false };
  }
}

export function summarizeRuntimeHealth(payload: RuntimeStatusPayload | null, error: string | null): {
  tone: "ok" | "warn" | "error";
  headline: string;
  issues: string[];
} {
  if (error) {
    return {
      tone: "error",
      headline: "无法获取本地运行状态",
      issues: [error],
    };
  }
  if (!payload) {
    return {
      tone: "warn",
      headline: "运行状态尚未加载",
      issues: [],
    };
  }

  const issues: string[] = [];
  if (payload.gpu.manual_recovery_required_count > 0) {
    issues.push(
      `存在 ${payload.gpu.manual_recovery_required_count} 个需要人工核查的 GPU 租约 (MANUAL_RECOVERY_REQUIRED)`,
    );
  }
  for (const hook of Object.values(payload.engine_hooks)) {
    if (!hook.configured) {
      issues.push(`引擎 ${hook.engine} 未配置 Hook (${hook.error || "ENGINE_NOT_CONFIGURED"})`);
    }
  }
  if (!payload.local_providers.some(provider => provider.enabled && provider.models.length)) {
    issues.push("沒有已啟用且列出模型的本機引擎");
  }
  for (const provider of payload.local_providers) {
    if (!provider.enabled) continue;
    for (const model of provider.models) {
      const pres = presentModelReadiness(model.readiness);
      if (!pres.canGenerate) {
        issues.push(`${provider.channel_id}/${model.model_id}: ${pres.label}`);
      }
    }
  }

  if (payload.gpu.manual_recovery_required_count > 0) {
    return { tone: "error", headline: "GPU 租约需要人工核查", issues };
  }
  if (issues.length > 0) {
    return { tone: "warn", headline: "本地引擎/模型未完全就绪", issues };
  }
  return { tone: "ok", headline: "本地引擎与模型状态正常", issues: [] };
}

export async function fetchRuntimeStatus(
  fetcher: (url: string) => Promise<Response>,
  options?: { probe?: boolean },
): Promise<{ data: RuntimeStatusPayload | null; error: string | null }> {
  const url = options?.probe
    ? "/api/capabilities/runtime-status?probe=true"
    : "/api/capabilities/runtime-status";
  try {
    const resp = await fetcher(url);
    if (!resp.ok) {
      return { data: null, error: `HTTP ${resp.status}` };
    }
    const data = (await resp.json()) as RuntimeStatusPayload;
    if (!data || typeof data !== "object" || !data.gpu || !Number.isInteger(data.gpu.active_lease_count)
        || !Number.isInteger(data.gpu.manual_recovery_required_count)
        || !data.engine_hooks || typeof data.engine_hooks !== "object"
        || Object.values(data.engine_hooks).some(hook => !hook || typeof hook.configured !== "boolean")
        || !Array.isArray(data.local_providers)
        || data.local_providers.some(p => !p || typeof p.enabled !== "boolean" || !Array.isArray(p.models)
          || p.models.some(m => !m || typeof m.readiness !== "string"))) {
      return { data: null, error: "INVALID_RUNTIME_STATUS_PAYLOAD" };
    }
    return { data, error: null };
  } catch (err) {
    return {
      data: null,
      error: err instanceof Error && err.message ? err.message : "NETWORK_ERROR",
    };
  }
}
