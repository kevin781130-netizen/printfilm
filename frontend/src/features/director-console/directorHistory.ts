/**
 * S-d director_core 歷史/稽核狀態機：shot commands（shot.read 讀指令）＋ revision history 查詢。
 *
 * 重用 S-a/S-b/S-c 模式：owner gate（非擁有者 denied 且零 API 呼叫）、缺資料如實
 * （空 shot id → failed；404 → failed 帶碼；readCurrent 失敗誠實降級、不假裝）、
 * 取消如實。後端契約：history 端點 IDOR 防護（不存在與被拒同 404 body）；
 * store 預設記憶體（無記錄時 history 為空——面板如實顯示空態，不假裝）。
 *
 * 本模組只做狀態分類與可注入的驅動器；不呼叫真後端。
 */
import type { ShotHistoryView } from '../../api/directorHistory.ts'

export type DirectorHistoryPhase =
  | 'idle'
  | 'loading'
  | 'loaded'
  | 'failed'
  | 'cancelled'
  | 'denied'

export type DirectorHistoryOutcome =
  | { phase: 'denied'; reason: 'NOT_OWNER' | 'OWNER_UNKNOWN' }
  | { phase: 'failed'; code: string; message: string }
  | {
      phase: 'loaded'
      history: ShotHistoryView
      currentShot: Record<string, unknown> | null
      /** readCurrent 失敗的穩定碼（誠實降級：history 仍顯示，不假裝 current shot 存在）。 */
      currentShotFailed: string | null
    }
  | { phase: 'cancelled' }

export interface DirectorHistoryDeps {
  isOwner: () => boolean | null | undefined
  history: (shotId: string) => Promise<ShotHistoryView>
  /** 可選：shot.read 指令取目前狀態（失敗時誠實降級，不拖垮 history）。 */
  readCurrent?: (shotId: string) => Promise<Record<string, unknown>>
  shouldStop?: () => boolean
  onPhase?: (phase: DirectorHistoryPhase) => void
}

function codeOf(cause: unknown): string {
  const code = (cause as { code?: unknown } | null)?.code
  return typeof code === 'string' && code ? code : 'DIRECTOR_HISTORY_REQUEST_FAILED'
}

/**
 * 驅動一次歷史/稽核查詢：owner gate →（空 id 誠實拒）→ history →（可選 current shot）。
 * 非擁有者／所有權未知一律 denied 且零 API 呼叫；空 shot id 不發假查詢；
 * readCurrent 失敗 → 誠實降級（currentShot=null＋code），history 照常顯示。
 */
export async function runDirectorHistory(
  deps: DirectorHistoryDeps,
  shotId: string,
): Promise<DirectorHistoryOutcome> {
  const emit = (phase: DirectorHistoryPhase) => deps.onPhase?.(phase)
  if (deps.isOwner() !== true) {
    emit('denied')
    return { phase: 'denied', reason: deps.isOwner() === false ? 'NOT_OWNER' : 'OWNER_UNKNOWN' }
  }
  const trimmed = typeof shotId === 'string' ? shotId.trim() : ''
  if (!trimmed) {
    emit('failed')
    return { phase: 'failed', code: 'SHOT_ID_REQUIRED', message: '請輸入 shot id' }
  }
  if (deps.shouldStop?.()) {
    emit('cancelled')
    return { phase: 'cancelled' }
  }
  emit('loading')
  let history: ShotHistoryView
  try {
    history = await deps.history(trimmed)
  } catch (cause) {
    emit('failed')
    return { phase: 'failed', code: codeOf(cause), message: cause instanceof Error ? cause.message : String(cause) }
  }
  let currentShot: Record<string, unknown> | null = null
  let currentShotFailed: string | null = null
  if (deps.readCurrent) {
    try {
      const result = await deps.readCurrent(trimmed)
      const shot = (result as { shot?: Record<string, unknown> } | null)?.shot
      currentShot = shot && typeof shot === 'object' ? shot : null
      if (currentShot === null) currentShotFailed = 'SHOT_STATE_UNAVAILABLE'
    } catch (cause) {
      currentShotFailed = codeOf(cause) // 誠實降級：不拖垮 history、不假裝
    }
  }
  emit('loaded')
  return { phase: 'loaded', history, currentShot, currentShotFailed }
}