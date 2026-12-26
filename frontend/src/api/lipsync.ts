/** S-x3 Lipsync 觸發面 REST：觸發局部對嘴契約面（僅專案擁有者；後端最終裁決；不啟動 GPU）。
 *
 *  放在 src/api/：director-console 目錄守衛禁止功能目錄內出現寫入呼叫；
 *  狀態機（features/director-console/lipsyncPanel.ts）只消费本模組。
 *  誠實降級：後端 503 LIPSYNC_NOT_AVAILABLE（reason＝穩定碼）如實呈現，不假成功。
 */
import { createJsonRequester } from './client'

export class LipsyncApiError extends Error {
  code: string
  status: number
  reason: string

  constructor(message: string, code: string, status: number, reason = '') {
    super(message)
    this.name = 'LipsyncApiError'
    this.code = code
    this.status = status
    this.reason = reason
  }
}

function lipsyncErrorFromResponse(status: number, detail: unknown): LipsyncApiError {
  const d = detail as { code?: unknown; message?: unknown; reason?: unknown } | string | null | undefined
  if (d && typeof d === 'object') {
    return new LipsyncApiError(
      String(d.message || 'Lipsync 請求失敗'),
      String(d.code || `HTTP_${status}`),
      status,
      d.reason === undefined ? '' : String(d.reason),
    )
  }
  return new LipsyncApiError(
    typeof d === 'string' && d ? d : 'Lipsync 請求失敗',
    `HTTP_${status}`,
    status,
  )
}

const jsonRequest = createJsonRequester((response, detail) => {
  throw lipsyncErrorFromResponse(response.status, detail)
})

export type LipsyncDialogueLine = {
  speaker_id: string
  text: string
  start_ms: number
  end_ms: number
  subtitle_text?: string | null
  subtitle_start_ms?: number | null
  subtitle_end_ms?: number | null
}

export type LipsyncTriggerRequest = {
  dialogues: LipsyncDialogueLine[]
  audio_track_id: string
  audio_start_ms?: number | null
  audio_end_ms?: number | null
  offset_ms?: number
}

export type LipsyncTriggerResult = {
  status: string
  shot_id: string
  output_count: number
  outputs: string[]
}

export async function triggerLipsync(
  projectId: number,
  shotId: string,
  request: LipsyncTriggerRequest,
): Promise<LipsyncTriggerResult> {
  return jsonRequest<LipsyncTriggerResult>(
    `/api/projects/${projectId}/shots/${encodeURIComponent(shotId)}/lipsync`,
    { method: 'POST', body: JSON.stringify(request) },
  )
}