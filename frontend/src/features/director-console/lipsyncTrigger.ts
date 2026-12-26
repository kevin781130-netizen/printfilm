/** S-x3 Lipsync 觸發面狀態機（純函式＋可注入 deps；node:test 可載入）。
 *
 *  owner gate 先行（非擁有者／未知 → denied 且零 API 呼叫）；客戶端誠實前置檢查
 *  （缺 shot／對白／Speaker／音軌来源／無效區間 → rejected，不發請求；後端為最終裁決）。
 *  後端 503 LIPSYNC_NOT_AVAILABLE → not_available（誠實降級，不假成功）；
 *  409/422 → rejected（稳定碼透傳）；其餘例外 → failed。
 */
import type { LipsyncApiError } from '../../api/lipsync'

export type LipsyncTriggerInput = {
  shotId: string
  speakerId: string
  text: string
  startMs: number
  endMs: number
  audioTrackId: string
}

export type LipsyncPanelOutcome =
  | { phase: 'denied'; reason: 'NOT_OWNER' | 'OWNER_UNKNOWN' }
  | { phase: 'rejected'; code: string; message: string }
  | { phase: 'not_available'; reason: string; message: string }
  | { phase: 'processed'; outputs: string[] }
  | { phase: 'failed'; code: string; message: string }

export type LipsyncPanelDeps = {
  isOwner: () => boolean | null | undefined
  trigger: (input: LipsyncTriggerInput) => Promise<{ status: string; outputs: string[] }>
}

export async function runLipsyncTrigger(
  deps: LipsyncPanelDeps,
  input: LipsyncTriggerInput,
): Promise<LipsyncPanelOutcome> {
  if (deps.isOwner() !== true) {
    return { phase: 'denied', reason: deps.isOwner() === false ? 'NOT_OWNER' : 'OWNER_UNKNOWN' }
  }
  if (!input.shotId.trim()) return { phase: 'rejected', code: 'LIPSYNC_SHOT_ID_REQUIRED', message: '請輸入 shot id' }
  if (!input.speakerId.trim()) return { phase: 'rejected', code: 'LIPSYNC_SPEAKER_REQUIRED', message: '請輸入角色（speaker）id' }
  if (!input.text.trim()) return { phase: 'rejected', code: 'LIPSYNC_DIALOGUE_REQUIRED', message: '請輸入對白文字' }
  if (!input.audioTrackId.trim()) return { phase: 'rejected', code: 'LIPSYNC_AUDIO_REQUIRED', message: '請輸入音軌来源（audio track）' }
  if (!Number.isFinite(input.startMs) || !Number.isFinite(input.endMs)
    || input.startMs < 0 || input.endMs <= input.startMs) {
    return { phase: 'rejected', code: 'LIPSYNC_INVALID_INTERVAL', message: '請輸入有效的對白區間（毫秒，end>start≥0）' }
  }
  try {
    const result = await deps.trigger(input)
    return { phase: 'processed', outputs: result.outputs ?? [] }
  } catch (err) {
    const e = err as LipsyncApiError
    const status = typeof e?.status === 'number' ? e.status : 0
    if (status === 503) {
      return {
        phase: 'not_available',
        reason: e?.reason || e?.code || 'LIPSYNC_NOT_AVAILABLE',
        message: e?.message || 'Lipsync 服務無法使用',
      }
    }
    if (status === 409 || status === 422) {
      return { phase: 'rejected', code: e?.code || `HTTP_${status}`, message: e?.message || '請求被拒絕' }
    }
    return { phase: 'failed', code: e?.code || `HTTP_${status}`, message: e?.message || 'Lipsync 請求失敗' }
  }
}