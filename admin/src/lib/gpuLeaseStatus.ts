import type { AdminGpuLeaseSnapshot } from "@/api/client";

export interface GpuPanelLoadResult {
  snapshot: AdminGpuLeaseSnapshot | null;
  error: string | null;
}

/**
 * Load GPU lease & engine hook snapshot without silently swallowing errors (P-6).
 * Errors are surfaced explicitly so operators never mistake a failed fetch for an idle GPU.
 */
export async function loadGpuLeaseSnapshot(
  fetcher: () => Promise<AdminGpuLeaseSnapshot>,
): Promise<GpuPanelLoadResult> {
  try {
    const snapshot = await fetcher();
    return { snapshot, error: null };
  } catch (err) {
    const message = err instanceof Error && err.message.trim()
      ? err.message.trim()
      : "获取本地 GPU 租约与引擎 Hook 状态失败";
    return { snapshot: null, error: message };
  }
}

export function formatEngineHookBadge(hook: {
  engine: string;
  configured: boolean;
  mode: string;
  error?: string;
}): { label: string; tone: "ok" | "warn" | "error" } {
  if (hook.configured) {
    return { label: `${hook.engine}: ${hook.mode}`, tone: "ok" };
  }
  return {
    label: `${hook.engine}: ${hook.error || "ENGINE_NOT_CONFIGURED"}`,
    tone: "error",
  };
}
