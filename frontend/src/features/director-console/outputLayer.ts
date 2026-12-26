/**
 * S-b 輸出層閉環：觸發 build/concat → 輪詢狀態 → 完成/失敗回報（CPU only / mock 測試）。
 *
 * 重用 S-a gpuLoop 的狀態機模式（owner gate → 觸發 → 輪詢 → 終態；取消/逾時不視為完成；
 * 無綁定/非擁有者 fail-closed），不重複實作派發邏輯——輸出層沒有 per-shot 派發，
 * 後端 `POST /api/projects/{id}/output-layer` 一次觸發 concat＋handoff，
 * `GET .../output-layer?batch_job_id=` 回報 none/running/completed/failed。
 *
 * 本模組只做狀態分類與可注入的驅動器；不呼叫真 ffmpeg/GPU。
 */
import type {
  OutputLayerOptions,
  OutputLayerStatusView,
  OutputLayerSubtitles,
} from '../../api/outputLayer.ts'

export type OutputLayerPhase =
  | 'idle'
  | 'triggering'
  | 'polling'
  | 'completed'
  | 'failed'
  | 'cancelled'
  | 'timeout'
  | 'denied'
  | 'unverified'

/** 後端觸發被拒且屬「產物未就緒/不適用」——unverified，绝不假裝成功。 */
const UNVERIFIED_TRIGGER_CODES = new Set([
  'SHOT_VIDEOS_UNAVAILABLE',
  'SHOT_VIDEO_FILE_MISSING',
  'SHOT_NOT_IN_PRODUCTION',
  'PRODUCTION_CANVAS_NOT_FOUND',
  'VIDEO_PARAMS_UNAVAILABLE',
  'INCONSISTENT_VIDEO_PARAMS',
  'OUTPUT_NOT_APPLICABLE_BURNED',
  'OUTPUT_JOB_ACTIVE',
  'OUTPUT_JOB_COMPLETED',
  // W7：字幕軌缺失／缺陷／硬燒不可用——產物未就緒，不假裝完成。
  'SUBTITLE_TRACK_MISSING',
  'SUBTITLE_TRACK_INVALID',
  'SUBTITLE_BURN_UNAVAILABLE',
])

const SUBTITLE_MODES = new Set(['none', 'sidecar', 'burn', 'both'])
const SIDECAR_FORMATS = new Set(['srt', 'vtt', 'both'])

/** W7：字幕決策白名單（與後端枚舉一致；未知值 fail-closed，不送出請求）。 */
function subtitleOptionsValid(options: OutputLayerOptions | undefined): boolean {
  if (options === undefined) return true
  if (options.subtitleMode !== undefined && !SUBTITLE_MODES.has(options.subtitleMode)) return false
  if (options.sidecarFormat !== undefined && !SIDECAR_FORMATS.has(options.sidecarFormat)) return false
  return true
}

export type OutputLayerOutcome =
  | { phase: 'denied'; reason: 'NOT_OWNER' | 'OWNER_UNKNOWN' }
  | { phase: 'unverified'; code: string }
  | { phase: 'completed'; shotCount: number; handoffFile: string | null; subtitles?: OutputLayerSubtitles }
  | { phase: 'failed'; code: string; message: string }
  | { phase: 'cancelled' }
  | { phase: 'timeout' }

export interface OutputLayerDeps {
  isOwner: () => boolean | null | undefined
  trigger: (batchJobId: string, options?: OutputLayerOptions) => Promise<unknown>
  status: (batchJobId: string) => Promise<OutputLayerStatusView>
  shouldStop?: () => boolean
  sleep?: (ms: number) => Promise<void>
  pollIntervalMs?: number
  maxPolls?: number
  onPhase?: (phase: OutputLayerPhase) => void
}

const defaultSleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms))

function codeOf(cause: unknown): string {
  const code = (cause as { code?: unknown } | null)?.code
  return typeof code === 'string' && code ? code : 'OUTPUT_LAYER_REQUEST_FAILED'
}

/**
 * 驅動一次輸出層閉環：owner gate → 觸發 → 輪詢至終態。
 * 非擁有者／所有權未知一律 `denied` 且不呼叫任何 API；
 * 觸發被拒（產物未就緒等）→ `unverified`（NOT VERIFIED，不假裝完成）；
 * 逾時/取消如實回報，不視為完成（後端工作可能仍在進行）。
 */
export async function runOutputLayer(
  deps: OutputLayerDeps,
  batchJobId: string,
  options?: OutputLayerOptions,
): Promise<OutputLayerOutcome> {
  const emit = (phase: OutputLayerPhase) => deps.onPhase?.(phase)
  if (deps.isOwner() !== true) {
    emit('denied')
    return { phase: 'denied', reason: deps.isOwner() === false ? 'NOT_OWNER' : 'OWNER_UNKNOWN' }
  }
  if (!subtitleOptionsValid(options)) {
    emit('failed')
    return { phase: 'failed', code: 'SUBTITLE_OPTIONS_INVALID', message: 'invalid subtitle options' }
  }
  const sleep = deps.sleep ?? defaultSleep
  const maxPolls = deps.maxPolls ?? 30
  emit('triggering')
  try {
    await deps.trigger(batchJobId, options)
  } catch (cause) {
    const code = codeOf(cause)
    if (UNVERIFIED_TRIGGER_CODES.has(code)) {
      emit('unverified')
      return { phase: 'unverified', code }
    }
    emit('failed')
    return { phase: 'failed', code, message: cause instanceof Error ? cause.message : String(cause) }
  }
  emit('polling')
  for (let attempt = 0; attempt < maxPolls; attempt += 1) {
    if (deps.shouldStop?.()) {
      emit('cancelled')
      return { phase: 'cancelled' }
    }
    let view: OutputLayerStatusView
    try {
      view = await deps.status(batchJobId)
    } catch {
      // 輪詢失敗不掩蓋終態：稍後重試（與 gpuLoop 同語意）。
      await sleep(deps.pollIntervalMs ?? 1000)
      continue
    }
    if (view.status === 'completed') {
      emit('completed')
      return {
        phase: 'completed',
        shotCount: Number(view.shot_count ?? view.handoff?.shot_count ?? 0),
        handoffFile: view.handoff?.file ?? null,
        ...(view.subtitles ? { subtitles: view.subtitles } : {}),
      }
    }
    if (view.status === 'failed') {
      emit('failed')
      return {
        phase: 'failed',
        code: view.code ?? 'OUTPUT_JOB_FAILED',
        message: view.message ?? 'output job failed',
      }
    }
    // none/running：繼續輪詢。
    if (attempt < maxPolls - 1) await sleep(deps.pollIntervalMs ?? 1000)
  }
  emit('timeout')
  return { phase: 'timeout' }
}