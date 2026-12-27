/**
 * Production 產線的前端模型（純函式，無 React／網路依賴）。
 * 欄位與狀態名稱一律來自後端契約（production_routes.py／production_lifecycle.py）；
 * 這裡只做「顯示語意」映射：NOT_STARTED / READY / RUNNING / COMPLETED / FAILED / BLOCKED。
 */

/** 顯示語意（不是後端狀態字串）。 */
export type StageState = 'NOT_STARTED' | 'READY' | 'RUNNING' | 'COMPLETED' | 'FAILED' | 'BLOCKED'

/** 後端 shot.video_task.status。 */
export type ShotTaskStatus = 'pending' | 'generating' | 'completed' | 'qc_failed' | 'failed' | 'cancelled' | 'stale'
export const ACTIVE_SHOT_TASK = ['pending', 'generating'] as const
export const TERMINAL_SHOT_TASK = ['completed', 'qc_failed', 'failed', 'cancelled', 'stale'] as const

export type ProductionAsset = { asset_id: string; kind: string; name: string; media_url: string; revision: number; status: string; updated_at?: number }
export type ProductionPrevis = { sha256: string; artifact_url: string; storyboard_revision: number; asset_revisions: Record<string, number>; stale: boolean; stale_reason: string; rendered_at?: number; size_bytes?: number }
export type ShotVideoTask = {
  task_id: string; shot_id: string; status: ShotTaskStatus; previs_sha256: string; storyboard_revision: number
  error_type?: string; error_message?: string; qc_report?: unknown; created_at?: number; updated_at?: number
}
export type ShotVideo = {
  task_id: string; output_url: string; model_id?: string; qc_status: string; qc_report?: QcSummary | null
  storyboard_revision: number; previs_sha256: string; stale: boolean; stale_reason: string; completed_at?: number
}
export type QcSummary = { status?: string; checks?: unknown[]; issues?: unknown[]; [key: string]: unknown }
/** 首幀對外視圖（backend _public_first_frame）：S-x2 W3 派發必填綁定的來源。 */
export type PublicFirstFrame = {
  sha256: string | null; media_url?: string | null; width?: number | null; height?: number | null
  approval_state?: string | null; stale?: boolean | null; stale_reason?: string | null
  generation?: { status?: string | null } | null
}
export type ProductionShot = {
  shot_id: string; order: number; title: string; prompt: string; duration: number; camera: string; revision: number
  stale: boolean; stale_reason: string; asset_ids: string[]; asset_revisions: Record<string, number>
  /** 導演審批／派發欄位（向下相容，舊鏡頭缺失時以預設值推斷）。 */
  execution_mode?: 'image' | 'video' | 'skip'
  target_duration_sec?: number
  approval_status?: 'draft' | 'approved' | 'retake_requested'
  previs: ProductionPrevis | null; video_task: ShotVideoTask | null; video: ShotVideo | null
  /** S-x2 W3：首幀綁定（ ProductionView  always serializes；舊 client 可選型以容錯誤值）。 */
  first_frame?: PublicFirstFrame | null
  /** H3-1：鏡位三維＋節拍回溯（舊鏡頭缺失）；traceable＝三維齊全且 beat_id 在現行節拍表。 */
  shot_size?: string | null
  camera_angle?: string | null
  camera_movement?: string | null
  beat_id?: string | null
  traceable?: boolean
  /** H3-2：六段 prompt（缺失＝舊資料／未建）。 */
  six_section?: { status: string; sections: Record<string, string> | null } | null
  /** H3-3：對白／跨切連戲（缺失＝舊資料／未建）。 */
  dialogue?: { status: string; lines: unknown[] } | null
  /** H3-4：9/3/3 參考槽位分配（後端 slot_view；前端以 parseSlotView 重驗）。 */
  reference_slots?: unknown
  continuity?: { status: string; follows_shot_id: string | null; scenetrans: string | null } | null
}
export type ProductionSummary = {
  in_flight_shots: string[]; qc_failed_shots: string[]; failed_shots: string[]; unconfirmed_assets: string[]; stale_shots: string[]
  needs_previs: string[]; needs_video: string[]; completed_shots: string[]; qc_passed_shots: string[]; qc_pending_shots: string[]
  complete: boolean; qc_complete: boolean
}
/** GET …/production/status。 */
export type ProductionView = { document_version: number; status: ProductionSummary; assets: Record<string, ProductionAsset>; shots: Record<string, ProductionShot>
  /** H3-1：節拍表視圖（舊後端缺失＝尚未建表，請以 parseBeatTable 解析）。 */
  beats?: unknown }

export type RetryVerdict = { eligible: boolean; code: string; mode: 'redispatch' | 'recover_giveup' | null; message: string }
export type FailureInfo = { category: string; retryable: boolean; auto_retry: boolean; error_type: string; error_message: string }
export type TaskInfo = {
  task_id: string; platform_task_id: number; status: string; provider_status: string | null; cancel_requested: boolean
  error_code: string | null; error_message: string | null; attempt: number; retry_of: string | null
  billing_owner_id: number | null; operator_user_id: number | null; writeback: string | null; writeback_attempts: number; writeback_error: string | null
}
export type UpstreamInfo = { provider_task_id: string | null; submitted: boolean; terminated: boolean; verified: boolean; lease_state?: string | null }
/** GET …/shots/{id}/task。 */
export type TaskStatusView = {
  project_id: number; shot_id: string; document_version: number; shot_task: ShotVideoTask | null
  task: TaskInfo | null; failure: FailureInfo | null; upstream: UpstreamInfo | null; retry: RetryVerdict; qc_report?: unknown
}

export type StageKey = 'assets' | 'storyboard' | 'previs' | 'video'
export type StageInfo = { key: StageKey; state: StageState; label: string; detail: string }

const STATE_LABEL: Record<StageState, string> = { NOT_STARTED: '未开始', READY: '可进行', RUNNING: '进行中', COMPLETED: '已完成', FAILED: '失败', BLOCKED: '受阻' }
export const stateLabel = (state: StageState) => STATE_LABEL[state]

/** GET …/production/shots/{shotId}/assets：asset_ids 順序；present=false 代表畫布找不到該資產。 */
export type ShotAssetEntry = Partial<ProductionAsset> & { asset_id: string; present: boolean }
export type ShotAssetsResponse = {
  project_id: number; shot_id: string; document_version: number
  asset_ids: string[]; asset_revisions: Record<string, number>; assets: ShotAssetEntry[]
}
/** 由後端單鏡資產回應還原成 shotAssetIssues 所需的輸入（缺少的資產不放進 map，語意維持「缺少」）。 */
export function shotAssetsInput(resp: ShotAssetsResponse): { shot: Pick<ProductionShot, 'asset_ids' | 'asset_revisions'>; assets: Record<string, ProductionAsset> } {
  const assets: Record<string, ProductionAsset> = {}
  for (const entry of resp.assets) if (entry.present) assets[entry.asset_id] = entry as ProductionAsset
  return { shot: { asset_ids: resp.asset_ids, asset_revisions: resp.asset_revisions }, assets }
}

/** 單鏡引用的資產狀態：缺少／未確認／版本過期。 */
export function shotAssetIssues(shot: Pick<ProductionShot, 'asset_ids' | 'asset_revisions'>, assets: Record<string, ProductionAsset>) {
  const missing: string[] = [], unconfirmed: string[] = [], outdated: string[] = []
  for (const id of shot.asset_ids || []) {
    const asset = assets[id]
    if (!asset) { missing.push(id); continue }
    if (asset.status !== 'confirmed') unconfirmed.push(id)
    else if (Number(shot.asset_revisions?.[id]) !== Number(asset.revision)) outdated.push(id)
  }
  return { missing, unconfirmed, outdated }
}

/** GET/POST …/agent/sessions 單一會話摘要（backend agent/routes.py `_session_out` 契約）。 */
export type AgentSessionSummary = { id: string; project_id: number; title: string; model_id: string | null; status: string; created_at?: number; updated_at?: number }
export type AgentSessionsResponse = { sessions: AgentSessionSummary[] }
/** POST /api/tools/estimate 回應（backend api/tools.py）；僅取顯示所需欄位，缺欄位即視為無效。 */
export type ToolEstimate = { estimate_fen: number; estimate_yuan: number; billing_enabled: boolean }
/** 估價請求預設值：與派發層（production_dispatch.py）預設 480p／16:9 一致。 */
export const ESTIMATE_DEFAULT_RESOLUTION = '480p'
export const ESTIMATE_DEFAULT_RATIO = '16:9'
export type ToolEstimateRequest = {
  tool_id: 't2v'; model_id: string; resolution: string; ratio: string; duration: string
  video_mode: 'text_to_video'; references: []
}
/** 由鏡頭目標秒數與所選模型組出估價請求；秒數取整且至少 1 秒。不含參考素材，故僅供參考。 */
export function buildEstimateRequest(shot: ProductionShot | null | undefined, modelId: string): ToolEstimateRequest {
  const sec = Math.max(1, Math.round(shotTargetDurationSec(shot)) || 1)
  return { tool_id: 't2v', model_id: modelId, resolution: ESTIMATE_DEFAULT_RESOLUTION, ratio: ESTIMATE_DEFAULT_RATIO, duration: `${sec}s`, video_mode: 'text_to_video', references: [] }
}
/** 嚴格解析估價回應：缺欄位／型別錯誤／分與元不一致一律丟錯，絕不補假數字。 */
export function parseToolEstimate(raw: unknown): ToolEstimate {
  const o = (raw && typeof raw === 'object' ? raw : {}) as Record<string, unknown>
  const fen = o.estimate_fen
  if (typeof fen !== 'number' || !Number.isFinite(fen) || fen < 0) throw new Error('估價回應缺少有效的 estimate_fen')
  const y = o.estimate_yuan
  const yuan = typeof y === 'number' ? y : (typeof y === 'string' && y.trim() !== '' ? Number(y) : NaN)
  if (!Number.isFinite(yuan) || yuan < 0) throw new Error('估價回應缺少有效的 estimate_yuan')
  if (typeof o.billing_enabled !== 'boolean') throw new Error('估價回應缺少 billing_enabled')
  if (Math.abs(yuan * 100 - fen) > 1) throw new Error('估價回應的分與元不一致')
  return { estimate_fen: fen, estimate_yuan: yuan, billing_enabled: o.billing_enabled }
}
/** 會話狀態顯示字；未知狀態原樣顯示，不臆測語意。 */
export function agentSessionStatusLabel(status: string): string {
  const m: Record<string, string> = { active: '連線中', idle: '閒置', archived: '已封存' }
  return m[status] ?? status
}
/** 估價顯示；無估價時回空字串，未啟用計費時明示而非顯示 ¥0。 */
export function estimateLabel(est: ToolEstimate | null | undefined): string {
  if (!est) return ''
  return est.billing_enabled ? `預估 ¥${est.estimate_yuan.toFixed(2)}` : '目前未啟用計費（預估 ¥0.00）'
}
export const ESTIMATE_DISCLAIMER = '估價僅供參考，實際計費以生成結果為準'


/** 後端判定「Shot 影片已就緒」：completed 任務、QC PASS，且成片屬於該任務（已回寫）。 */
export function isVideoWrittenBack(shot: ProductionShot): boolean {
  const task = shot.video_task, video = shot.video
  return Boolean(task && video && task.status === 'completed' && video.qc_status === 'PASS' && video.task_id === task.task_id && !video.stale)
}

/** Stage 1：資產（整體或單鏡視角）。 */
export function assetsStage(view: ProductionView, shot?: ProductionShot | null): StageInfo {
  const ids = Object.keys(view.assets)
  if (shot) {
    const { missing, unconfirmed, outdated } = shotAssetIssues(shot, view.assets)
    if (missing.length) return { key: 'assets', state: 'BLOCKED', label: stateLabel('BLOCKED'), detail: `缺少资产：${missing.join('、')}` }
    if (outdated.length) return { key: 'assets', state: 'BLOCKED', label: stateLabel('BLOCKED'), detail: `资产版本已更新：${outdated.join('、')}，需重新确认分镜` }
    if (unconfirmed.length) return { key: 'assets', state: 'READY', label: stateLabel('READY'), detail: `待确认：${unconfirmed.join('、')}` }
    if (!(shot.asset_ids || []).length) return { key: 'assets', state: 'BLOCKED', label: stateLabel('BLOCKED'), detail: '分镜未引用任何资产' }
    return { key: 'assets', state: 'COMPLETED', label: stateLabel('COMPLETED'), detail: `${shot.asset_ids.length} 个资产已确认` }
  }
  if (!ids.length) return { key: 'assets', state: 'NOT_STARTED', label: stateLabel('NOT_STARTED'), detail: '尚无角色/场景资产' }
  const pending = view.status.unconfirmed_assets
  if (pending.length) return { key: 'assets', state: 'READY', label: stateLabel('READY'), detail: `${pending.length} 个资产待确认` }
  return { key: 'assets', state: 'COMPLETED', label: stateLabel('COMPLETED'), detail: `${ids.length} 个资产已确认` }
}

/** Stage 2：分鏡。 */
export function storyboardStage(view: ProductionView, shot?: ProductionShot | null): StageInfo {
  if (!shot) {
    const count = Object.keys(view.shots).length
    return count
      ? { key: 'storyboard', state: view.status.stale_shots.length ? 'BLOCKED' : 'COMPLETED', label: stateLabel(view.status.stale_shots.length ? 'BLOCKED' : 'COMPLETED'), detail: `${count} 个镜头` }
      : { key: 'storyboard', state: 'NOT_STARTED', label: stateLabel('NOT_STARTED'), detail: '尚无分镜' }
  }
  if (shot.stale) return { key: 'storyboard', state: 'BLOCKED', label: stateLabel('BLOCKED'), detail: shot.stale_reason || '分镜已过期，需重新确认' }
  return { key: 'storyboard', state: 'COMPLETED', label: stateLabel('COMPLETED'), detail: `分镜版本 r${shot.revision}` }
}

/** Stage 3：Previs（必須與目前分鏡修訂相符且未 stale）。 */
export function previsStage(shot?: ProductionShot | null): StageInfo {
  if (!shot) return { key: 'previs', state: 'NOT_STARTED', label: stateLabel('NOT_STARTED'), detail: '请选择镜头' }
  const previs = shot.previs
  if (!previs) return { key: 'previs', state: shot.stale ? 'BLOCKED' : 'READY', label: stateLabel(shot.stale ? 'BLOCKED' : 'READY'), detail: '尚无 Previs，需先在 Director3D 生成' }
  if (shot.stale || previs.stale) return { key: 'previs', state: 'BLOCKED', label: stateLabel('BLOCKED'), detail: previs.stale_reason || shot.stale_reason || 'Previs 已过期' }
  if (Number(previs.storyboard_revision) !== Number(shot.revision)) return { key: 'previs', state: 'BLOCKED', label: stateLabel('BLOCKED'), detail: `Previs 对应 r${previs.storyboard_revision}，分镜已是 r${shot.revision}` }
  return { key: 'previs', state: 'COMPLETED', label: stateLabel('COMPLETED'), detail: `SHA256 ${previs.sha256.slice(0, 12)}…` }
}

/** Stage 4：影片（以後端持久化的 video_task／video 為準；completed 必須 QC PASS 且已回寫）。 */
export function videoStage(shot: ProductionShot | null | undefined, status?: TaskStatusView | null): StageInfo {
  const mk = (state: StageState, detail: string): StageInfo => ({ key: 'video', state, label: stateLabel(state), detail })
  if (!shot) return mk('NOT_STARTED', '请选择镜头')
  const task = shot.video_task
  const prev = previsStage(shot)
  if (!task) return prev.state === 'COMPLETED' ? mk('READY', '可派发影片生成') : mk(prev.state === 'NOT_STARTED' ? 'NOT_STARTED' : 'BLOCKED', '需要有效的 Previs 才能生成视频')
  const info = status?.task
  // 自動回寫放棄：後端 Shot 仍是進行中（pending），但任務已結束，需人工恢復——不可顯示為進行中
  if (isGiveup(status) && (task.status === 'pending' || task.status === 'generating')) return mk('BLOCKED', '自动回写已放弃，可恢复')
  switch (task.status) {
    case 'pending': case 'generating':
      return mk('RUNNING', info?.cancel_requested || info?.status === 'cancel_requested' ? '取消中，等待上游确认终止' : task.status === 'pending' ? '排队中' : '生成中')
    case 'completed':
      if (isVideoWrittenBack(shot)) return mk('COMPLETED', 'QC PASS，已回写画布')
      return mk('BLOCKED', shot.video?.stale ? '成片已过期，需重新生成' : `QC 状态 ${shot.video?.qc_status || '未知'}，未通过`)
    case 'qc_failed': return mk('FAILED', 'QC 未通过')
    case 'failed':
      return info?.writeback === 'giveup' ? mk('BLOCKED', '自动回写已放弃，可恢复') : mk('FAILED', task.error_message || '生成失败')
    case 'cancelled': return mk('FAILED', '已取消')
    case 'stale': return mk('BLOCKED', '任务已过期（分镜或 Previs 已变更）')
    default: return mk('BLOCKED', `未知任务状态 ${String(task.status)}`)
  }
}

/** 後端任務已結束但自動回寫已放棄（需經 retry 入口恢復）。 */
export function isGiveup(status?: TaskStatusView | null): boolean {
  return Boolean(status?.task && status.task.writeback === 'giveup' && status.retry?.mode === 'recover_giveup')
}

/** 四個階段（單鏡視角）。 */
export function deriveStages(view: ProductionView, shotId: string | null, status?: TaskStatusView | null): StageInfo[] {
  const shot = shotId ? view.shots[shotId] : null
  return [assetsStage(view, shot), storyboardStage(view, shot), previsStage(shot), videoStage(shot, status)]
}

export type ActionState = {
  generate: { enabled: boolean; reason: string }
  cancel: { enabled: boolean; reason: string }
  retry: { enabled: boolean; reason: string; mode: 'redispatch' | 'recover_giveup' | null }
}
/** 按鈕可用性：取消／重試只看後端資格（retry.eligible、任務狀態），不在前端自行推測。 */
export function actionState(shot: ProductionShot | null | undefined, status: TaskStatusView | null | undefined, opts: { canEdit: boolean; busy: boolean; hasModel: boolean }): ActionState {
  const off = (reason: string) => ({ enabled: false, reason })
  const none: ActionState = { generate: off('请选择镜头'), cancel: off('没有进行中的任务'), retry: { ...off('没有可重试的任务'), mode: null } }
  if (!shot) return none
  if (!opts.canEdit) return { generate: off('没有编辑权限'), cancel: off('没有编辑权限'), retry: { ...off('没有编辑权限'), mode: null } }
  if (opts.busy) return { generate: off('操作进行中'), cancel: off('操作进行中'), retry: { ...off('操作进行中'), mode: null } }
  const task = shot.video_task
  const giveup = isGiveup(status)
  // giveup 時後端 Shot 仍是 pending，但任務已結束：不算進行中（不可取消），改走恢復入口
  const active = Boolean(task && (ACTIVE_SHOT_TASK as readonly string[]).includes(task.status)) && !giveup
  const stage3 = previsStage(shot)
  const generatable = !giveup && (!task || task.status === 'completed' || task.status === 'stale')
  const generate = !opts.hasModel ? off('请选择视频模型')
    : active ? off('该镜头已有进行中的任务')
    : !generatable ? off('请使用重试入口')
    : stage3.state !== 'COMPLETED' ? off(stage3.detail)
    : { enabled: true, reason: '' }
  const cancelling = Boolean(status?.task?.cancel_requested || status?.task?.status === 'cancel_requested')
  const cancel = !active ? off('没有进行中的任务') : cancelling ? off('已请求取消，等待上游确认') : { enabled: true, reason: '' }
  const verdict = status?.retry
  const retry = !task || (generatable && !giveup) || active ? { ...off('没有可重试的任务'), mode: null }
    : !verdict ? { ...off('正在读取重试资格'), mode: null }
    : { enabled: verdict.eligible, reason: verdict.eligible ? '' : verdict.message, mode: verdict.eligible ? verdict.mode : null }
  return { generate, cancel, retry }
}

/** 取得可展示的失敗原因（後端失敗分類 + 任務錯誤）。 */
export function failureText(shot: ProductionShot | null | undefined, status?: TaskStatusView | null): string {
  const task = shot?.video_task
  const base = status?.failure?.error_message || task?.error_message || status?.task?.error_message || ''
  if (status?.task?.writeback === 'giveup') return `自动回写已放弃：${status.task.writeback_error || base || '未知原因'}`
  return base
}

/** 版本比對：較舊的文件版本不得覆蓋較新的結果（晚到回應）。 */
export function isNewerOrSame(current: number | null | undefined, incoming: number | null | undefined) {
  return Number(incoming) >= Number(current ?? -1)
}

/** 向下相容：舊鏡頭缺欄位時以預設值推斷（execution_mode 預設 video、approval_status 預設 draft）。 */
export function shotExecutionMode(shot: ProductionShot | null | undefined): 'image' | 'video' | 'skip' {
  return (shot?.execution_mode ?? 'video') as 'image' | 'video' | 'skip'
}
export function shotTargetDurationSec(shot: ProductionShot | null | undefined): number {
  return Number(shot?.target_duration_sec ?? 5.0)
}
export function shotApprovalStatus(shot: ProductionShot | null | undefined): 'draft' | 'approved' | 'retake_requested' {
  return (shot?.approval_status ?? 'draft') as 'draft' | 'approved' | 'retake_requested'
}
export function shotIsDispatchable(shot: ProductionShot | null | undefined): boolean {
  if (!shot) return false
  return shotApprovalStatus(shot) === 'approved' && shotExecutionMode(shot) !== 'skip'
}

/**
 * 合併 Shot 任務狀態時的防回溯規則：同一任務一旦終態，晚到的「進行中」結果不得復活它；
 * 且不同 task_id 的舊任務結果不得覆蓋較新的任務。回傳應採用的 shot_task。
 */
export function reconcileShotTask(prev: ShotVideoTask | null, next: ShotVideoTask | null): ShotVideoTask | null {
  if (!prev || !next) return next ?? prev
  if (prev.task_id === next.task_id) {
    const wasTerminal = (TERMINAL_SHOT_TASK as readonly string[]).includes(prev.status)
    const nowActive = (ACTIVE_SHOT_TASK as readonly string[]).includes(next.status)
    if (wasTerminal && nowActive) return prev
    // 已 qc_failed／stale／cancelled 不可被 completed 覆蓋（completed 只能來自後端 QC PASS 的新任務）
    if ((prev.status === 'qc_failed' || prev.status === 'cancelled' || prev.status === 'stale') && next.status === 'completed') return prev
  }
  return next
}

/** 產生 client_request_id（冪等金鑰）。 */
export function newClientRequestId(prefix = 'pf'): string {
  const c = (globalThis as { crypto?: { randomUUID?: () => string } }).crypto
  return `${prefix}-${c?.randomUUID ? c.randomUUID() : `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`}`
}

/** 冪等意圖鍵：同一個 Shot／綁定／重試目標視為同一個使用者意圖。 */
export function intentKey(op: 'dispatch' | 'retry', shotId: string, previsSha: string, revision: number, retryOf?: string | null) {
  return [op, shotId, previsSha, revision, retryOf || ''].join('|')
}

/* ---------- G9：舊任務輪詢不得覆蓋 Production 管理的節點 ---------- */

type NodeLike = { id: string; data?: Record<string, unknown> }
/** 由後端 Production 回寫／管理的畫布節點：video:{shot}、director3d:{shot}、shot:{shot}、asset:{id}，或帶 shotId／qcStatus 的節點。 */
export function isProductionManagedNode(node: NodeLike): boolean {
  const id = String(node.id || '')
  if (/^(video|director3d|shot|asset):/.test(id)) return true
  const data = node.data || {}
  return typeof data.shotId === 'string' && data.shotId.length > 0 || data.qcStatus !== undefined || typeof data.productionAssetId === 'string'
}

/** 一般任務輪詢（/tasks/query）是否可處理該節點：Production 節點一律以後端持久化結果為準。 */
export function legacyPollEligible(node: NodeLike, terminal: ReadonlySet<string>): boolean {
  const taskId = String(node.data?.taskId || '')
  if (!taskId.startsWith('task-')) return false
  if (isProductionManagedNode(node)) return false
  return !terminal.has(String(node.data?.status || ''))
}
