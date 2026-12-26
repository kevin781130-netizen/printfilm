/** S-d director_core 歷史/稽核 REST：revision history 查詢＋shot.read 指令讀取。
 *
 *  既有端點（唯讀盤點，不捏造）：
 *  - ``GET  /api/director-core/shots/{shot_id}/history`` → {shot_id, history: entries[]}
 *    （IDOR 防護；shot 不存在與被拒回完全相同 404 body，不洩漏存在性）
 *  - ``POST /api/director-core/commands`` operation=``shot.read``（既有讀指令、不改狀態）
 *    → {execution_status, replayed, result: {shot}}
 *  history entry 實際欄位（revisions._log）：{kind, revision, actor, at, ...extra}。
 *
 *  放在 src/api/：director-console 目錄守衛禁止功能目錄內出現寫入呼叫；
 *  狀態機（features/director-console/directorHistory.ts）只消费本模組。
 */
import { createJsonRequester } from './client'

export class DirectorHistoryApiError extends Error {
  code: string
  status: number

  constructor(message: string, code: string, status: number) {
    super(message)
    this.name = 'DirectorHistoryApiError'
    this.code = code
    this.status = status
  }
}

function directorHistoryErrorFromResponse(status: number, detail: unknown): DirectorHistoryApiError {
  const d = detail as { code?: unknown; message?: unknown } | string | null | undefined
  if (d && typeof d === 'object') {
    return new DirectorHistoryApiError(
      String(d.message || '歷史查詢請求失敗'),
      String(d.code || `HTTP_${status}`),
      status,
    )
  }
  return new DirectorHistoryApiError(
    typeof d === 'string' && d ? d : '歷史查詢請求失敗',
    `HTTP_${status}`,
    status,
  )
}

const jsonRequest = createJsonRequester((response, detail) => {
  throw directorHistoryErrorFromResponse(response.status, detail)
})

export type ShotHistoryEntry = {
  kind?: string
  revision?: number
  actor?: string | null
  at?: string | number | null
  changes?: Record<string, unknown>
  [key: string]: unknown
}

export type ShotHistoryView = {
  shot_id: string
  history: ShotHistoryEntry[]
}

export type ShotCommandResult = {
  execution_status?: string
  replayed?: boolean
  result?: { shot?: Record<string, unknown> }
}

export async function fetchShotHistory(shotId: string): Promise<ShotHistoryView> {
  return jsonRequest<ShotHistoryView>(
    `/api/director-core/shots/${encodeURIComponent(shotId)}/history`,
  )
}

export async function readShotViaCommand(shotId: string): Promise<ShotCommandResult> {
  return jsonRequest<ShotCommandResult>('/api/director-core/commands', {
    method: 'POST',
    body: JSON.stringify({
      command_id: `sd-history-${shotId}-${Date.now()}`,
      target_object_id: shotId,
      operation: 'shot.read',
    }),
  })
}