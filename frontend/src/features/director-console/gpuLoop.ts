/**
 * GPU 核准 → 派發 → 進度閉環（S-a，CPU only / mock 測試）。
 *
 * 後端契約（唯讀證據）：
 * - batch-generate 只落盤計畫，狀態固定 `queued_awaiting_gpu_approval`、
 *   `gpu_started=false`（`backend/app/services/batch_plan.py`）。
 * - 真正的 GPU 派發是 Printfilm Studio 的 per-shot REST
 *   `POST /api/printfilm-studio/projects/{id}/production/shots/{id}/video`
 *   （`production_routes.py`），必填 `model_id`、`expected_previs_sha256`、
 *   `expected_storyboard_revision`（綁定由後端依畫布推導，前端不得捏造）；
 *   查詢 `GET .../shots/{id}/task`（`production_lifecycle.get_task_status`）。
 * - 所有權：`_project_and_owner` 以 `require_canvas_access` 驗權限並確認
 *   Project Owner；前端 owner gate 只作「不假裝成功」的防線，後端 403 仍為最終裁決。
 *
 * 本模組只做狀態分類、綁定篩選與可注入的驅動器；不呼叫真 GPU。
 */
import type { ProductionShot, ProductionView, TaskStatusView } from '../printfilm-studio/production/productionModel.ts'
import type { DispatchParams, DispatchResult } from '../printfilm-studio/production/productionApi.ts'

export type GpuLoopPhase =
  | 'idle'
  | 'awaiting_approval'
  | 'dispatching'
  | 'polling'
  | 'completed'
  | 'partial'
  | 'failed'
  | 'cancelled'
  | 'denied'
  | 'unverified'

/** S-x4 W5：逐鏡結果（派發＋終態聚合）；ok=false 必帶穩定碼，錯誤不静默吞。 */
export type ShotDispatchResult = { shot_id: string; ok: boolean; code?: string; message?: string }
export type GpuLoopOverall = 'all_succeeded' | 'partial' | 'all_failed'

export type GpuLoopOutcome =
  | { phase: 'denied'; reason: 'NOT_OWNER' | 'OWNER_UNKNOWN' }
  | { phase: 'unverified'; reason: 'NO_DISPATCHABLE_SHOTS' | 'NO_BATCH_PLAN' }
  | { phase: 'completed'; dispatched: string[]; polled: Record<string, string>; results: ShotDispatchResult[]; overall: GpuLoopOverall }
  | { phase: 'partial'; dispatched: string[]; polled: Record<string, string>; results: ShotDispatchResult[]; overall: 'partial' }
  | { phase: 'failed'; error: string; dispatched: string[]; results: ShotDispatchResult[]; overall: 'all_failed' }
  | { phase: 'cancelled'; dispatched: string[]; results: ShotDispatchResult[] }

/** shot 是否具備可派發的 previs 綁定（與 productionModel.previsStage 同規則）。 */
export function hasDispatchBinding(shot: ProductionShot): boolean {
  if (!shot.previs || shot.previs.stale || shot.stale) return false
  if (Number(shot.previs.storyboard_revision) !== Number(shot.revision)) return false
  if (shot.execution_mode === 'skip') return false
  // S-x2 W3：首幀綁定必填——缺首幀／stale／無 sha256 一律不可派發（backend FIRST_FRAME_REQUIRED fail-closed）。
  if (!shot.first_frame || shot.first_frame.stale || !shot.first_frame.sha256) return false
  const active = shot.video_task && ['pending', 'generating'].includes(shot.video_task.status)
  return !active
}

/** 依 ProductionView 篩出可派發鏡頭，並組出後端綁定參數（不捏造 sha/revision）。 */
export function dispatchableShots(
  view: ProductionView,
  modelId: string | null | undefined,
): { shot: ProductionShot; params: DispatchParams }[] {
  if (!modelId) return []
  return Object.values(view.shots ?? {})
    .filter(hasDispatchBinding)
    .sort((a, b) => a.order - b.order)
    .map((shot) => ({
      shot,
      params: {
        model_id: modelId,
        expected_previs_sha256: shot.previs!.sha256,
        expected_storyboard_revision: shot.previs!.storyboard_revision,
        // S-x2 W3：首幀綁定隨派發帶入（hasDispatchBinding 已滤；後端仍為權威 fail-closed）。
        expected_first_frame_sha256: shot.first_frame?.sha256 ?? undefined,
        client_request_id: `gpu-loop-${shot.shot_id}`,
      },
    }))
}

/** 由後端 TaskStatusView 分類為閉環相位；無任務視為未派發。 */
export function classifyTaskStatus(view: TaskStatusView | null | undefined): GpuLoopPhase {
  if (!view) return 'idle'
  const status = view.shot_task?.status ?? view.task?.status ?? null
  if (!status) return 'idle'
  switch (status) {
    case 'pending':
    case 'generating':
      return 'polling'
    case 'completed':
      return 'completed'
    case 'cancelled':
      return 'cancelled'
    case 'qc_failed':
    case 'failed':
    case 'stale':
      return 'failed'
    default:
      return 'unverified'
  }
}

export interface GpuLoopDeps {
  isOwner: () => boolean | null | undefined
  fetchView: () => Promise<ProductionView>
  dispatch: (shotId: string, params: DispatchParams) => Promise<DispatchResult>
  task: (shotId: string) => Promise<TaskStatusView>
  cancel?: (shotId: string, taskId?: string) => Promise<unknown>
  shouldStop?: () => boolean
  sleep?: (ms: number) => Promise<void>
  pollIntervalMs?: number
  maxPolls?: number
  onPhase?: (phase: GpuLoopPhase) => void
}

const defaultSleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms))

/**
 * 驅動一次閉環：owner gate → 取 view → 逐鏡派發 → 逐鏡輪詢至終態 → 聚合回報。
 * 非擁有者／所有權未知一律 `denied` 且不呼叫任何派發 API；
 * 無可派發綁定時 `unverified`（NOT VERIFIED，不假裝派發成功）。
 *
 * S-x4 W5（批量韌性）：單鏡失敗不拖垮整批——派發／輪詢逐鏡收集結果（catch 並續跑），
 * 错误不静默吞（每筆失敗帶穩定碼）；結束時聚合 overall：
 * 全成功 `completed`／部分成功 `partial`／全失敗 `failed`。逾時不再整批中止，
 * 而是該鏡 `TASK_TIMEOUT`（其他鏡繼續）。
 */
export async function runGpuLoop(deps: GpuLoopDeps, modelId: string | null | undefined): Promise<GpuLoopOutcome> {
  const emit = (phase: GpuLoopPhase) => deps.onPhase?.(phase)
  if (deps.isOwner() !== true) {
    emit('denied')
    return { phase: 'denied', reason: deps.isOwner() === false ? 'NOT_OWNER' : 'OWNER_UNKNOWN' }
  }
  const sleep = deps.sleep ?? defaultSleep
  const maxPolls = deps.maxPolls ?? 30
  let view: ProductionView
  try {
    view = await deps.fetchView()
  } catch (cause) {
    emit('failed')
    return { phase: 'failed', error: cause instanceof Error ? cause.message : String(cause), dispatched: [], results: [], overall: 'all_failed' }
  }
  const targets = dispatchableShots(view, modelId)
  if (targets.length === 0) {
    emit('unverified')
    return { phase: 'unverified', reason: 'NO_DISPATCHABLE_SHOTS' }
  }
  const dispatched: string[] = []
  const polled: Record<string, string> = {}
  const taskIds: Record<string, string> = {}
  const results: ShotDispatchResult[] = []
  // S-x4 W5：逐鏡派發——單鏡失敗 catch 並續跑（不拖垮整批），失敗帶穩定碼（不静默吞）。
  emit('dispatching')
  for (const { shot, params } of targets) {
    if (deps.shouldStop?.()) {
      emit('cancelled')
      return { phase: 'cancelled', dispatched, results }
    }
    try {
      const result = await deps.dispatch(shot.shot_id, params)
      dispatched.push(shot.shot_id)
      taskIds[shot.shot_id] = result?.task_id ?? ''
      results.push({ shot_id: shot.shot_id, ok: true })
    } catch (cause) {
      const err = cause as { code?: unknown; message?: unknown } | null
      results.push({
        shot_id: shot.shot_id,
        ok: false,
        code: typeof err?.code === 'string' && err.code ? err.code : 'DISPATCH_FAILED',
        message: typeof err?.message === 'string' && err.message ? err.message : 'dispatch failed',
      })
    }
  }
  // S-x4 W5：逐鏡輪詢——每鏡收集終態（completed／failed／cancelled／timeout），單鏡失敗不中止其他鏡。
  emit('polling')
  for (const result of results) {
    if (!result.ok) continue
    const shotId = result.shot_id
    let terminal = false
    for (let attempt = 0; attempt < maxPolls; attempt += 1) {
      if (deps.shouldStop?.()) {
        try { await deps.cancel?.(shotId, taskIds[shotId]) } catch { /* 取消請求失敗不掩蓋終態 */ }
        emit('cancelled')
        return { phase: 'cancelled', dispatched, results }
      }
      let status: TaskStatusView
      try {
        status = await deps.task(shotId)
      } catch {
        await sleep(deps.pollIntervalMs ?? 1000)
        continue
      }
      const phase = classifyTaskStatus(status)
      if (phase === 'completed') {
        polled[shotId] = 'completed'
        terminal = true
        break
      }
      if (phase === 'failed') {
        result.ok = false
        result.code = status.failure?.error_type || status.shot_task?.error_type || 'TASK_FAILED'
        result.message = status.failure?.error_message || status.shot_task?.error_message || 'task failed'
        terminal = true
        break
      }
      if (phase === 'cancelled') {
        result.ok = false
        result.code = 'TASK_CANCELLED'
        result.message = 'task cancelled'
        terminal = true
        break
      }
      if (attempt < maxPolls - 1) await sleep(deps.pollIntervalMs ?? 1000)
    }
    if (!terminal) {
      // S-x4 W5：逾時是該鏡的終態碼（TASK_TIMEOUT），不再整批 timeout 中止。
      result.ok = false
      result.code = 'TASK_TIMEOUT'
      result.message = 'task did not reach a terminal state'
    }
  }
  // S-x4 W5：聚合——部分失敗绝不吞成全成功。
  const succeeded = results.filter((entry) => entry.ok).length
  const total = results.length
  if (succeeded === total) {
    emit('completed')
    return { phase: 'completed', dispatched, polled, results, overall: 'all_succeeded' }
  }
  if (succeeded === 0) {
    emit('failed')
    return { phase: 'failed', error: `${total} of ${total} shots failed`, dispatched, results, overall: 'all_failed' }
  }
  emit('partial')
  return { phase: 'partial', dispatched, polled, results, overall: 'partial' }
}
