/** FP-G3：三視圖接線純契約（錯誤映射／URL／请求體／回應解析）。
 *
 *  本檔無網路、無 React、無環境全域依賴（可離線測試與突變）；REST 呼叫在
 *  src/api/dramaTurnaround.ts（director-console 目錄守衛禁止功能檔含寫入呼叫）。
 */
import type { TurnaroundRequestInput } from './turnaroundContract'

/** 接線錯誤：保留後端穩定碼（detail.code）與 HTTP status，供面板誠實顯示。 */
export class TurnaroundWireError extends Error {
  code: string
  status: number

  constructor(message: string, code: string, status: number) {
    super(message)
    this.name = 'TurnaroundWireError'
    this.code = code
    this.status = status
  }
}

/** 由 HTTP 回應（status + FastAPI detail）建立帶機器碼的錯誤；detail 可為 {code,message} 或字串。 */
export function wireErrorFromResponse(status: number, detail: unknown): TurnaroundWireError {
  const d = detail as { code?: unknown; message?: unknown } | string | null | undefined
  if (d && typeof d === 'object') {
    return new TurnaroundWireError(
      String(d.message || '三視圖請求失敗'),
      String(d.code || `HTTP_${status}`),
      status,
    )
  }
  return new TurnaroundWireError(
    typeof d === 'string' && d ? d : '三視圖請求失敗',
    `HTTP_${status}`,
    status,
  )
}

/** 從例外取出接線錯誤；非接線例外（網路層）一律 NETWORK_ERROR，不虛構成功。 */
export function toWireError(cause: unknown): TurnaroundWireError {
  if (cause instanceof TurnaroundWireError) return cause
  const err = cause as { status?: number; message?: string } | null
  return new TurnaroundWireError(
    err?.message || '三視圖請求失敗',
    err?.status ? `HTTP_${err.status}` : 'NETWORK_ERROR',
    Number(err?.status || 0),
  )
}

function requireString(record: Record<string, unknown> | null | undefined, key: string, what: string): string {
  const value = record?.[key]
  if (typeof value !== 'string' || !value) {
    throw new TurnaroundWireError(`${what}缺少 ${key}`, 'BAD_RESPONSE', 0)
  }
  return value
}

export const cardsUrl = (projectId: number) => `/api/drama/projects/${projectId}/confirmation-cards`
export const turnaroundUrl = (projectId: number) => `/api/drama/projects/${projectId}/turnaround`

export type TurnaroundCard = { card_id: string; status: string }
export type TurnaroundRequestResult = {
  status: string
  task_id: string
  prompt_ids: string[]
  project_id: number
  character_id: number
}
export type ApproveLockResult = {
  status: string
  lock_hash: string
  project_id: number
  character_id: number
}
export type TurnaroundStatusResult = {
  status: 'pending' | 'completed'
  task_id: string
  image_paths: string[]
}

/** 建卡請求體：operation／payload 與後端 consume 雜湊鍵一致（FP-G2 钉死之契約）。 */
export function buildCreateCardBody(
  payload: TurnaroundRequestInput,
  options?: { expires_in_sec?: number; idempotency_key?: string },
): Record<string, unknown> {
  return {
    operation: 'generation_schedule',
    payload,
    ...(options?.expires_in_sec !== undefined ? { expires_in_sec: options.expires_in_sec } : {}),
    ...(options?.idempotency_key !== undefined ? { idempotency_key: options.idempotency_key } : {}),
  }
}

export function parseCardResponse(raw: Record<string, unknown> | null | undefined): TurnaroundCard {
  return { card_id: requireString(raw, 'card_id', '建卡回應'), status: String(raw?.status ?? '') }
}

/** 核准回應必須含一次性 approval_token；缺少即_bad_，不得當成已核准。 */
export function parseApproveResponse(raw: Record<string, unknown> | null | undefined): string {
  return requireString(raw, 'approval_token', '核准回應')
}

export function parseRequestResponse(
  raw: Record<string, unknown> | null | undefined,
  fallbackProjectId: number,
  fallbackCharacterId: number,
): TurnaroundRequestResult {
  const promptIds = raw?.prompt_ids
  return {
    status: requireString(raw, 'status', '請求回應'),
    task_id: requireString(raw, 'task_id', '請求回應'),
    prompt_ids: Array.isArray(promptIds) ? promptIds.map(String) : [],
    project_id: Number(raw?.project_id ?? fallbackProjectId),
    character_id: Number(raw?.character_id ?? fallbackCharacterId),
  }
}

export function parseLockResponse(
  raw: Record<string, unknown> | null | undefined,
  fallbackProjectId: number,
  fallbackCharacterId: number,
): ApproveLockResult {
  return {
    status: requireString(raw, 'status', '鎖定回應'),
    lock_hash: requireString(raw, 'lock_hash', '鎖定回應'),
    project_id: Number(raw?.project_id ?? fallbackProjectId),
    character_id: Number(raw?.character_id ?? fallbackCharacterId),
  }
}

/** 狀態回應僅接受 pending/completed；其他值視為異常（不猜測）。 */
export function parseStatusResponse(
  raw: Record<string, unknown> | null | undefined,
  taskId: string,
): TurnaroundStatusResult {
  const status = raw?.status
  if (status !== 'pending' && status !== 'completed') {
    throw new TurnaroundWireError('狀態回應無法辨識', 'BAD_RESPONSE', 0)
  }
  const paths = raw?.image_paths
  return {
    status,
    task_id: typeof raw?.task_id === 'string' ? raw.task_id : taskId,
    image_paths: Array.isArray(paths) ? paths.filter((item): item is string => typeof item === 'string') : [],
  }
}

/** 請求體：與建卡 payload 同一物件＋token（後端 consume 綁 payload 雜湊）。 */
export function buildRequestTurnaroundBody(
  input: TurnaroundRequestInput,
  approvalToken: string,
): Record<string, unknown> {
  return { ...input, approval_token: approvalToken }
}

/** 鎖定請求體。 */
export function buildLockBody(
  characterId: number,
  costumeVersion: string,
  approvedImages: { filename: string; sha256: string }[],
): Record<string, unknown> {
  return { character_id: characterId, costume_version: costumeVersion, approved_images: approvedImages }
}