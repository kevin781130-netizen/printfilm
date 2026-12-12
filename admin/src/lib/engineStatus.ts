/**
 * 模型管理的狀態文案與顯示規則（純函式，無 React 依賴，可直接以 node --test 驗證）。
 * 狀態只根據後端回報顯示；前端不自行推論「成功」。
 */

export type BadgeTone = "success" | "warning" | "destructive" | "info" | "secondary" | "outline";

type StateInfo = { label: string; tone: BadgeTone };

/** 引擎／設定檔狀態 → 繁體中文標籤與顏色。 */
export const ENGINE_STATES: Record<string, StateInfo> = {
  NOT_CONFIGURED: { label: "尚未設定", tone: "secondary" },
  PATH_NOT_FOUND: { label: "路徑不存在", tone: "destructive" },
  PATH_INVALID: { label: "路徑不存在或格式錯誤", tone: "destructive" },
  VALIDATING: { label: "路徑驗證中", tone: "info" },
  CONFIG_INCOMPLETE: { label: "模型配置不完整", tone: "warning" },
  CONFIGURED: { label: "已設定（尚未驗證）", tone: "outline" },
  CONFIG_VALID: { label: "配置有效（檔案未驗證）", tone: "info" },
  VALIDATED: { label: "路徑與配置已驗證", tone: "success" },
  WAITING_START: { label: "等待啟動", tone: "secondary" },
  LOADING: { label: "正在載入", tone: "info" },
  LOADED: { label: "已載入", tone: "success" },
  RUNNING: { label: "正常運行", tone: "success" },
  INFERRING: { label: "推論中", tone: "info" },
  INFERENCE_FAILED: { label: "推論失敗", tone: "destructive" },
  UNLOADED: { label: "已卸載", tone: "secondary" },
  UNLOADING: { label: "正在卸載", tone: "info" },
  RUNTIME_UNREACHABLE: { label: "Runtime 無法連線", tone: "destructive" },
  MODEL_NOT_FOUND: { label: "Runtime 未列出模型", tone: "destructive" },
  LOAD_FAILED: { label: "載入失敗", tone: "destructive" },
  UNLOAD_FAILED: { label: "卸載失敗", tone: "destructive" },
  CONTROLLER_NOT_CONFIGURED: { label: "未設定 Engine Controller", tone: "warning" },
  CONTROLLER_UNREACHABLE: { label: "Engine Controller 無法連線", tone: "destructive" },
  CONTROLLER_UNAUTHORIZED: { label: "Controller Token 驗證失敗", tone: "destructive" },
  INCOMPATIBLE: { label: "Adapter／Runtime 不相容", tone: "destructive" },
  MANIFEST_MISSING: { label: "找不到 Manifest", tone: "destructive" },
  ADAPTER_REQUIRED: { label: "尚無 Adapter（無法推論）", tone: "warning" },
};

export function engineStateInfo(state: string | null | undefined): StateInfo {
  if (!state) return { label: "未知", tone: "outline" };
  return ENGINE_STATES[state] ?? { label: state, tone: "outline" };
}

/** 單項檢查結果 → 標籤（固定使用 PASS／FAIL／WARN／BLOCKED／NOT_RUN）。 */
export const CHECK_LABELS: Record<string, StateInfo> = {
  PASS: { label: "通過", tone: "success" },
  FAIL: { label: "失敗", tone: "destructive" },
  WARN: { label: "注意", tone: "warning" },
  BLOCKED: { label: "受阻", tone: "warning" },
  NOT_RUN: { label: "未執行", tone: "secondary" },
};

export function checkInfo(status: string): StateInfo {
  return CHECK_LABELS[status] ?? { label: status, tone: "outline" };
}

/** 元件檔案狀態（Controller /fs/validate 的 status）。 */
export const COMPONENT_STATUS: Record<string, string> = {
  OK: "已驗證",
  NOT_SET: "尚未設定",
  PATH_NOT_FOUND: "路徑不存在",
  PATH_OUTSIDE_ROOTS: "不在允許目錄內",
  PATH_NOT_ABSOLUTE: "需為絕對路徑",
  PATH_INVALID: "路徑格式無效",
  KIND_MISMATCH: "檔案／資料夾種類不符",
  EXTENSION_MISMATCH: "副檔名不符",
  FORMAT_MISMATCH: "檔案格式不符",
  NO_ALLOWED_ROOTS: "Controller 未設定允許目錄",
};

/** 設定檔可否執行：Manifest 不相容時回傳 ADAPTER_REQUIRED，否則使用後端給的設定狀態。 */
export function profileDisplayState(profile: { config_state?: string; compatibility?: { compatible: boolean } }): string {
  if (profile.compatibility && !profile.compatibility.compatible) return "ADAPTER_REQUIRED";
  return profile.config_state || "NOT_CONFIGURED";
}

/** 測試任務狀態 → 顯示（TaskRun 的 status）。 */
export function testTaskInfo(status: string): StateInfo {
  switch (status) {
    case "succeeded":
      return { label: "推論成功", tone: "success" };
    case "failed":
      return { label: "推論失敗", tone: "destructive" };
    case "cancelled":
      return { label: "已取消", tone: "secondary" };
    case "awaiting_poll":
    case "running":
    case "leased":
      return { label: "推論中", tone: "info" };
    case "pending":
    case "queued":
      return { label: "排隊中", tone: "secondary" };
    default:
      return { label: status, tone: "outline" };
  }
}

export function isTerminalTask(status: string): boolean {
  return status === "succeeded" || status === "failed" || status === "cancelled";
}

/** 位元組 → 人類可讀大小。 */
export function formatBytes(bytes: number | null | undefined): string {
  if (bytes == null || !Number.isFinite(bytes)) return "—";
  if (bytes < 1024) return `${bytes} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let value = bytes / 1024;
  let index = 0;
  while (value >= 1024 && index < units.length - 1) {
    value /= 1024;
    index += 1;
  }
  return `${value.toFixed(value >= 100 ? 0 : value >= 10 ? 1 : 2)} ${units[index]}`;
}

/** 運算來源標籤。 */
export function sourceLabel(source: string): string {
  return source === "local" ? "本機模型" : "雲端 API";
}

/** 依 Manifest 元件定義建立空白路徑表，保留既有值（包含 Manifest 未定義的鍵）。 */
export function componentPathsFor(components: { id: string }[], current: Record<string, string> = {}): Record<string, string> {
  const result: Record<string, string> = { ...current };
  for (const component of components) result[component.id] = current[component.id] ?? "";
  return result;
}

export function inferenceMatches(task: { task_id: number; model_id: string | null; status: string; urls: string[] },
                                 id: number, model: string): boolean {
  return task.task_id === id && task.model_id === model &&
    (task.status !== "succeeded" || !!task.urls[0]?.trim());
}
