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
  | 'failed'
  | 'cancelled'
  | 'timeout'
  | 'denied'
  | 'unverified'

export type GpuLoopOutcome =
  | { phase: 'denied'; reason: 'NOT_OWNER' | 'OWNER_UNKNOWN' }
  | { phase: 'unverified'; reason: 'NO_DISPATCHABLE_SHOTS' | 'NO_BATCH_PLAN' }
  | { phase: 'completed'; dispatched: string[]; polled: Record<string, string> }
  | { phase: 'failed'; error: string; dispatched: string[] }
  | { phase: 'cancelled'; dispatched: string[] }
  | { phase: 'timeout'; dispatched: string[]; pending: string[] }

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
 * 驅動一次閉環：owner gate → 取 view → 逐鏡派發 → 輪詢至終態。
 * 非擁有者／所有權未知一律 `denied` 且不呼叫任何派發 API；
 * 無可派發綁定時 `unverified`（NOT VERIFIED，不假裝派發成功）。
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
    return { phase: 'failed', error: cause instanceof Error ? cause.message : String(cause), dispatched: [] }
  }
  const targets = dispatchableShots(view, modelId)
  if (targets.length === 0) {
    emit('unverified')
    return { phase: 'unverified', reason: 'NO_DISPATCHABLE_SHOTS' }
  }
  const dispatched: string[] = []
  const polled: Record<string, string> = {}
  const results: DispatchResult[] = []
  try {
    emit('dispatching')
    for (const { shot, params } of targets) {
      if (deps.shouldStop?.()) return { phase: 'cancelled', dispatched }
      const result = await deps.dispatch(shot.shot_id, params)
      results.push(result)
      dispatched.push(shot.shot_id)
    }
  } catch (cause) {
    emit('failed')
    return { phase: 'failed', error: cause instanceof Error ? cause.message : String(cause), dispatched }
  }
  emit('polling')
  for (const result of results) {
    for (let attempt = 0; attempt < maxPolls; attempt += 1) {
      if (deps.shouldStop?.()) {
        try { await deps.cancel?.(result.shot_id, result.task_id) } catch { /* 取消請求失敗不掩蓋終態 */ }
        return { phase: 'cancelled', dispatched }
      }
      let status: TaskStatusView
      try {
        status = await deps.task(result.shot_id)
      } catch {
        await sleep(deps.pollIntervalMs ?? 1000)
        continue
      }
      const phase = classifyTaskStatus(status)
      if (phase === 'completed') {
        polled[result.shot_id] = 'completed'
        break
      }
      if (phase === 'cancelled') {
        emit(phase)
        return { phase: 'cancelled', dispatched }
      }
      if (phase === 'failed') {
        emit(phase)
        return { phase: 'failed', error: status.failure?.error_message || status.shot_task?.error_message || 'task failed', dispatched }
      }
      if (attempt < maxPolls - 1) await sleep(deps.pollIntervalMs ?? 1000)
    }
    if (!polled[result.shot_id]) {
      emit('timeout')
      return { phase: 'timeout', dispatched, pending: [result.shot_id] }
    }
  }
  emit('completed')
  return { phase: 'completed', dispatched, polled }
}
