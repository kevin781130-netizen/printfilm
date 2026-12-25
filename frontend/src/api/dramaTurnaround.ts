/** FP-G3：三視圖接線 REST 層（確認卡建卡／核准／請求／鎖定／狀態）。
 *
 *  放在 src/api/（全站寫入 API 的既有惯例位置）：director-console 目錄守衛測試
 * （directorConsoleMount「導演台全目錄沒有任何存檔呼叫」）禁止功能目錄內出現
 *  寫入呼叫，本切片不改動該守衛，改由本檔承載 REST 呼叫；面板僅消费。
 *  純契約（錯誤映射／请求體／回應解析）見 features/director-console/turnaroundWire.ts。
 */
import { API_BASE, createJsonRequester } from './client'
import type { TurnaroundRequestInput } from '../features/director-console/turnaroundContract'
import {
  TurnaroundWireError,
  buildCreateCardBody,
  buildLockBody,
  buildRequestTurnaroundBody,
  cardsUrl,
  parseApproveResponse,
  parseCardResponse,
  parseLockResponse,
  parseRequestResponse,
  parseStatusResponse,
  toWireError,
  turnaroundUrl,
  wireErrorFromResponse,
} from '../features/director-console/turnaroundWire'

export {
  TurnaroundWireError,
  type ApproveLockResult,
  type TurnaroundCard,
  type TurnaroundRequestResult,
  type TurnaroundStatusResult,
} from '../features/director-console/turnaroundWire'

const jsonRequest = createJsonRequester((response, detail) => {
  throw wireErrorFromResponse(response.status, detail)
})

/** 建立 pending 確認卡（operation／payload 與後端 consume 雜湊鍵一致）；不簽發 token。 */
export async function createTurnaroundCard(
  projectId: number,
  payload: TurnaroundRequestInput,
  options?: { expires_in_sec?: number; idempotency_key?: string },
) {
  try {
    const raw = await jsonRequest<Record<string, unknown>>(cardsUrl(projectId), {
      method: 'POST',
      body: JSON.stringify(buildCreateCardBody(payload, options)),
    })
    return parseCardResponse(raw)
  } catch (cause) {
    throw toWireError(cause)
  }
}

/** 人類核准卡片；回一次性 approval_token（只回這一次，後端 no-store）。 */
export async function approveTurnaroundCard(projectId: number, cardId: string) {
  try {
    const raw = await jsonRequest<Record<string, unknown>>(
      `${cardsUrl(projectId)}/${encodeURIComponent(cardId)}/approve`,
      { method: 'POST' },
    )
    return parseApproveResponse(raw)
  } catch (cause) {
    throw toWireError(cause)
  }
}

/** 以核准 token 提交三視圖請求（後端 consume 後才委 service；真實產圖依後端部署）。 */
export async function requestTurnaroundGeneration(
  projectId: number,
  input: TurnaroundRequestInput,
  approvalToken: string,
) {
  try {
    const raw = await jsonRequest<Record<string, unknown>>(`${turnaroundUrl(projectId)}/request`, {
      method: 'POST',
      body: JSON.stringify(buildRequestTurnaroundBody(input, approvalToken)),
    })
    return parseRequestResponse(raw, projectId, input.character_id)
  } catch (cause) {
    throw toWireError(cause)
  }
}

/** 通過並鎖定：寫不可變 sha256 鎖（後端要求既有 spec＋costume_version 一致）。 */
export async function approveAndLockTurnaround(
  projectId: number,
  body: {
    character_id: number
    costume_version: string
    approved_images: { filename: string; sha256: string }[]
  },
) {
  try {
    const raw = await jsonRequest<Record<string, unknown>>(`${turnaroundUrl(projectId)}/approve-and-lock`, {
      method: 'POST',
      body: JSON.stringify(buildLockBody(body.character_id, body.costume_version, body.approved_images)),
    })
    return parseLockResponse(raw, projectId, body.character_id)
  } catch (cause) {
    throw toWireError(cause)
  }
}

/** 三視圖任務狀態（basename 清單；status 僅 pending/completed，其他值視為異常回應）。 */
export async function fetchTurnaroundStatus(projectId: number, taskId: string) {
  try {
    const raw = await jsonRequest<Record<string, unknown>>(
      `${turnaroundUrl(projectId)}/status?task_id=${encodeURIComponent(taskId)}`,
    )
    return parseStatusResponse(raw, taskId)
  } catch (cause) {
    throw toWireError(cause)
  }
}

/** 讀取圖片實際位元組（鎖定 sha256 用）；呼叫端必須先以 sanitizeMediaUrl 過濾。 */
export async function fetchTurnaroundImageBytes(url: string): Promise<Uint8Array> {
  const absolute = url.startsWith('/') ? `${API_BASE}${url}` : url
  const response = await fetch(absolute)
  if (!response.ok) {
    throw new TurnaroundWireError('圖片讀取失敗', `HTTP_${response.status}`, response.status)
  }
  return new Uint8Array(await response.arrayBuffer())
}