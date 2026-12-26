/**
 * S-c 管線儀表狀態機：查詢 H3 交付管線 8 段狀態（CPU only / mock 測試）。
 *
 * 重用 S-a/S-b 模式：owner gate（非擁有者 denied 且零 API 呼叫）、缺資料如實
 * unverified（不假裝）、逾時/取消不視為完成。後端契約：
 * `GET /api/projects/{id}/pipeline/status` 回傳 {status: reported|no_report,
 * stages: 正規 8 段, report|null}；報告僅成功交付才有（run_h3_delivery fail-closed）。
 *
 * 本模組只做狀態分類、8 段映射與可注入的驅動器；不呼叫真 ffmpeg/GPU。
 */
import type { PipelineStatusView } from '../../api/pipelineStatus.ts'

export type PipelineDashboardPhase =
  | 'idle'
  | 'loading'
  | 'loaded'
  | 'failed'
  | 'cancelled'
  | 'timeout'
  | 'denied'

/** 單段狀態：complete（報告內已完成）／pending（正規段但報告未含）／unverified（無報告，如實）。 */
export type PipelineStageState = 'complete' | 'pending' | 'unverified'

export type PipelineStageView = {
  stage: string
  state: PipelineStageState
  /** rife 槽位以跳過變體完成時的真實註記。 */
  note?: string
}

export type PipelineDashboardOutcome =
  | { phase: 'denied'; reason: 'NOT_OWNER' | 'OWNER_UNKNOWN' }
  | { phase: 'failed'; code: string; message: string }
  | { phase: 'loaded'; view: PipelineStatusView }
  | { phase: 'cancelled' }
  | { phase: 'timeout' }

export interface PipelineDashboardDeps {
  isOwner: () => boolean | null | undefined
  status: () => Promise<PipelineStatusView>
  /** watch 模式：no_report 時持續輪詢直到 reported 或逾時（交付进行中）。 */
  watch?: boolean
  shouldStop?: () => boolean
  sleep?: (ms: number) => Promise<void>
  pollIntervalMs?: number
  maxPolls?: number
  onPhase?: (phase: PipelineDashboardPhase) => void
}

const defaultSleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms))

const RIFE_SKIP = 'rife_skipped_already_24fps'

function codeOf(cause: unknown): string {
  const code = (cause as { code?: unknown } | null)?.code
  return typeof code === 'string' && code ? code : 'PIPELINE_STATUS_REQUEST_FAILED'
}

/**
 * 把後端狀態映射為 8 段視圖（純函式）：
 * - no_report → 每段 unverified（誠實，不假裝）；
 * - reported → 報告 stages 含该段（或 rife 跳過變體）為 complete，否則 pending；
 *   rife 槽位以變體完成時附真實註記；報告 stages 若含未知段（理論上不，後端已驗）忽略。
 */
export function mapPipelineStages(view: PipelineStatusView | null | undefined): PipelineStageView[] {
  const canonical = Array.isArray(view?.stages) && view.stages.length > 0
    ? view.stages
    : ['pacing', 'motion', 'tts', 'upscale', 'rife', 'post', 'qc', 'deliver']
  const reported = view?.status === 'reported' && view.report && Array.isArray(view.report.stages)
  const completed = new Set(reported ? (view.report?.stages ?? []) : [])
  return canonical.map((stage) => {
    if (!reported) return { stage, state: 'unverified' as const }
    if (completed.has(stage)) return { stage, state: 'complete' as const }
    if (stage === 'rife' && completed.has(RIFE_SKIP)) {
      return { stage, state: 'complete' as const, note: '源片已為 24fps，跳過補幀' }
    }
    return { stage, state: 'pending' as const }
  })
}

/**
 * 驅動一次儀表查詢：owner gate →（once：單次查詢；watch：輪詢至 reported/逾時）。
 * 非擁有者／所有權未知一律 denied 且零 API 呼叫；no_report 如實 loaded（前端顯示
 * unverified，不假裝）；watch 逾時回 timeout（不假裝完成）；取消如實。
 */
export async function runPipelineDashboard(
  deps: PipelineDashboardDeps,
): Promise<PipelineDashboardOutcome> {
  const emit = (phase: PipelineDashboardPhase) => deps.onPhase?.(phase)
  if (deps.isOwner() !== true) {
    emit('denied')
    return { phase: 'denied', reason: deps.isOwner() === false ? 'NOT_OWNER' : 'OWNER_UNKNOWN' }
  }
  const sleep = deps.sleep ?? defaultSleep
  const maxPolls = deps.maxPolls ?? 30
  emit('loading')
  for (let attempt = 0; attempt < maxPolls; attempt += 1) {
    if (deps.shouldStop?.()) {
      emit('cancelled')
      return { phase: 'cancelled' }
    }
    let view: PipelineStatusView
    try {
      view = await deps.status()
    } catch (cause) {
      emit('failed')
      return { phase: 'failed', code: codeOf(cause), message: cause instanceof Error ? cause.message : String(cause) }
    }
    if (view.status === 'reported') {
      emit('loaded')
      return { phase: 'loaded', view }
    }
    // no_report：once 模式如實返回；watch 模式繼續輪詢。
    if (!deps.watch) {
      emit('loaded')
      return { phase: 'loaded', view }
    }
    if (attempt < maxPolls - 1) await sleep(deps.pollIntervalMs ?? 1000)
  }
  emit('timeout')
  return { phase: 'timeout' }
}