/**
 * Production 產線控制器（無 React 依賴；由 hook／面板驅動）。
 * 責任：載入專案產線視圖、輪詢選定 Shot 的任務、派發／取消／重試／恢復，並保證：
 *  - 以後端持久化結果為準；較舊的 document_version 與晚到結果不覆蓋較新的狀態（含取消後不復活）
 *  - 專案切換隔離：切換後舊專案的在途回應一律丟棄
 *  - 冪等：同一使用者意圖重送沿用同一個 client_request_id，直到後端明確回應
 */
import { actionState, intentKey, isGiveup, isNewerOrSame, newClientRequestId, reconcileShotTask, TERMINAL_SHOT_TASK, ACTIVE_SHOT_TASK, videoNodeIdForShot } from './productionModel.ts'
import type { ProductionView, TaskStatusView, ShotAssetsResponse, AgentSessionSummary, WorkflowQuote } from './productionModel.ts'
import type { ProductionApi, DispatchResult, CancelResult } from './productionApi.ts'
import { ProductionApiError } from './productionApi.ts'

export type ControllerState = {
  projectId: number | null; loading: boolean; error: string; view: ProductionView | null
  shotId: string | null; status: TaskStatusView | null; busy: boolean; notice: string
  /** 後端單鏡資產（GET …/shots/{id}/assets）；assetsError 非空代表讀取失敗（不回退到本地組合）。 */
  shotAssets: ShotAssetsResponse | null; assetsError: string
  /** Agent 會話（GET …/agent/sessions）；sessionsError 非空代表讀取失敗（保留既有列表）。 */
  sessions: AgentSessionSummary[]; sessionsError: string; activeSessionId: string | null
  /** 生成前報價預估（POST …/workflow/quote）；quoteError 非空代表報價失敗或無對應畫布節點。 */
  quote: WorkflowQuote | null; quoteError: string; quoting: boolean
  /** 報價所屬鏡頭與模型：僅當與目前選定鏡頭／模型一致時才可顯示（切鏡／換模型／換專案一律作廢）。 */
  quoteShotId: string | null; quoteModelId: string | null
  /** 報價可用性探查（畫布 video 節點）：no-node=未生成、quotable=有節點無媒體、written-back=已有成片。 */
  quoteAvailability: 'unknown' | 'no-node' | 'quotable' | 'written-back'; quoteAvailabilityShotId: string | null
}
export type ControllerDeps = {
  api: ProductionApi
  setTimer?: (fn: () => void, ms: number) => unknown
  clearTimer?: (handle: unknown) => void
  pollMs?: number
  newRequestId?: () => string
}
export type GenerateOptions = { model_id: string; resolution?: string; aspect_ratio?: string; generate_audio?: boolean }

const initial = (): ControllerState => ({ projectId: null, loading: false, error: '', view: null, shotId: null, status: null, busy: false, notice: '', shotAssets: null, assetsError: '', sessions: [], sessionsError: '', activeSessionId: null, quote: null, quoteError: '', quoting: false, quoteShotId: null, quoteModelId: null, quoteAvailability: 'unknown', quoteAvailabilityShotId: null })

/** 畫布影片節點是否已有成片媒體（與後端 plan_nodes ready() 的 mediaUrl/url/mediaUrls 三欄位一致）。 */
function canvasNodeHasMedia(node: { data?: Record<string, unknown> } | undefined): boolean {
  if (!node) return false
  const data = node.data ?? {}
  return Boolean(data.mediaUrl || data.url || data.mediaUrls)
}

export class ProductionController {
  state: ControllerState = initial()
  private listeners = new Set<() => void>()
  private epoch = 0
  private quoteSeq = 0
  private timer: unknown = null
  private intents = new Map<string, string>()
  private readonly api: ProductionApi
  private readonly setTimer: (fn: () => void, ms: number) => unknown
  private readonly clearTimer: (handle: unknown) => void
  private readonly pollMs: number
  private readonly newId: () => string

  constructor(deps: ControllerDeps) {
    this.api = deps.api
    this.setTimer = deps.setTimer ?? ((fn, ms) => setTimeout(fn, ms))
    this.clearTimer = deps.clearTimer ?? ((h) => clearTimeout(h as ReturnType<typeof setTimeout>))
    this.pollMs = deps.pollMs ?? 3000
    this.newId = deps.newRequestId ?? (() => newClientRequestId('pf'))
  }

  subscribe = (fn: () => void) => { this.listeners.add(fn); return () => { this.listeners.delete(fn) } }
  getSnapshot = () => this.state
  private set(patch: Partial<ControllerState>) { this.state = { ...this.state, ...patch }; this.listeners.forEach((fn) => fn()) }

  /** 開啟（或切換）專案：丟棄舊專案的一切在途結果與意圖。 */
  async open(projectId: number | null, shotId?: string | null): Promise<void> {
    this.epoch += 1
    this.quoteSeq += 1
    this.stopPolling()
    this.intents.clear()
    this.state = { ...initial(), projectId, loading: projectId !== null, shotId: shotId ?? null }
    this.listeners.forEach((fn) => fn())
    if (projectId === null) return
    await this.reload()
  }

  /** 重新載入產線視圖（也用於「重開專案」還原）。 */
  async reload(): Promise<void> {
    const { projectId } = this.state
    if (projectId === null) return
    const epoch = this.epoch
    try {
      const view = await this.api.view(projectId)
      if (epoch !== this.epoch) return
      this.acceptView(view)
      this.set({ loading: false, error: '' })
      const sid = this.pickShot()
      if (sid) await Promise.all([this.refreshTask(sid), this.refreshShotAssets(sid)])
      this.schedulePolling()
    } catch (cause) {
      if (epoch !== this.epoch) return
      this.set({ loading: false, error: message(cause) })
    }
  }

  private pickShot(): string | null {
    const view = this.state.view
    if (!view) return null
    if (this.state.shotId && view.shots[this.state.shotId]) return this.state.shotId
    const first = Object.values(view.shots).sort((a, b) => a.order - b.order)[0]
    return first?.shot_id ?? null
  }

  /** 後端視圖只增不退：較舊的 document_version 直接丟棄；同任務的終態不被進行中結果復活。 */
  private acceptView(view: ProductionView) {
    const prev = this.state.view
    if (prev && !isNewerOrSame(prev.document_version, view.document_version)) return
    if (prev) {
      for (const [sid, shot] of Object.entries(view.shots)) {
        const old = prev.shots[sid]
        if (old) shot.video_task = reconcileShotTask(old.video_task, shot.video_task)
      }
    }
    const shotId = this.state.shotId && view.shots[this.state.shotId] ? this.state.shotId : (Object.values(view.shots).sort((a, b) => a.order - b.order)[0]?.shot_id ?? null)
    this.set({ view, shotId })
  }

  /** 作廢既有報價（切鏡／換模型／換專案共用）：在途報價回來時以 quoteSeq 丟棄；作廢即重置 quoting，避免在途回應被 finally 條件擋住而卡死。 */
  invalidateQuote(): void {
    this.quoteSeq += 1
    this.set({ quote: null, quoteError: '', quoteShotId: null, quoteModelId: null, quoting: false })
  }

  /** 選擇 Shot 並載入其任務狀態；切鏡一律作廢舊報價並重置報價可用性探查。 */
  async selectShot(shotId: string): Promise<void> {
    if (!this.state.view?.shots[shotId]) return
    this.quoteSeq += 1
    this.set({ shotId, status: null, notice: '', shotAssets: null, assetsError: '', quote: null, quoteError: '', quoteShotId: null, quoteModelId: null, quoting: false, quoteAvailability: 'unknown', quoteAvailabilityShotId: null })
    await Promise.all([this.refreshTask(shotId), this.refreshShotAssets(shotId)])
    this.schedulePolling()
  }

  /** 讀取單鏡資產；只有仍是同一專案、同一鏡頭、且版本不退時才採用。失敗只記錯誤，不以 view.assets 代替。 */
  async refreshShotAssets(shotId: string): Promise<void> {
    const { projectId } = this.state
    if (projectId === null) return
    const epoch = this.epoch
    try {
      const resp = await this.api.shotAssets(projectId, shotId)
      if (epoch !== this.epoch || this.state.shotId !== shotId) return
      const cur = this.state.shotAssets
      if (cur && cur.shot_id === shotId && !isNewerOrSame(cur.document_version, resp.document_version)) return
      this.set({ shotAssets: resp, assetsError: '' })
    } catch (cause) {
      if (epoch !== this.epoch || this.state.shotId !== shotId) return
      this.set({ assetsError: message(cause) })
    }
  }

  /** 讀取 Agent 會話列表；失敗只記錯誤、保留既有列表（不清空會話狀態）。 */
  async refreshSessions(): Promise<void> {
    const { projectId } = this.state
    if (projectId === null) return
    const epoch = this.epoch
    try {
      const resp = await this.api.agentSessions(projectId)
      if (epoch !== this.epoch) return
      const active = this.state.activeSessionId && resp.sessions.some((s) => s.id === this.state.activeSessionId) ? this.state.activeSessionId : null
      this.set({ sessions: resp.sessions, sessionsError: '', activeSessionId: active })
    } catch (cause) {
      if (epoch !== this.epoch) return
      this.set({ sessionsError: message(cause) })
    }
  }

  /** 本地切換目前會話（只影響面板顯示，不改後端）。 */
  selectSession(sessionId: string): void {
    if (this.state.sessions.some((s) => s.id === sessionId)) this.set({ activeSessionId: sessionId })
  }

  /** 快速重新連線：建立新會話並設為目前會話，再重新讀取列表。 */
  async reconnectSession(): Promise<AgentSessionSummary | null> {
    const { projectId } = this.state
    if (projectId === null) return null
    const epoch = this.epoch
    try {
      const created = await this.api.createAgentSession(projectId)
      if (epoch !== this.epoch) return null
      this.set({ activeSessionId: created.id, sessionsError: '' })
      await this.refreshSessions()
      return created
    } catch (cause) {
      if (epoch !== this.epoch) return null
      this.set({ sessionsError: message(cause) })
      return null
    }
  }

  /** 探查目前鏡頭的報價可用性（供面板決定是否顯示報價按鈕）；只認目前專案／目前鏡頭的回應。 */
  async refreshQuoteAvailability(shotId: string): Promise<void> {
    const { projectId } = this.state
    if (projectId === null) return
    const epoch = this.epoch
    try {
      const canvas = await this.api.canvas(projectId)
      if (epoch !== this.epoch || this.state.shotId !== shotId) return
      const node = (canvas.document?.nodes ?? []).find((n) => n.id === videoNodeIdForShot(shotId))
      const availability = !node ? 'no-node' : canvasNodeHasMedia(node) ? 'written-back' : 'quotable'
      this.set({ quoteAvailability: availability, quoteAvailabilityShotId: shotId })
    } catch {
      if (epoch !== this.epoch) return
      this.set({ quoteAvailability: 'unknown', quoteAvailabilityShotId: null })
    }
  }

  /**
   * 生成前報價預估：報價端點吃畫布 node id，先取畫布定位 `video:{shot_id}`；
   * 找不到節點時明示錯誤且不呼叫報價（不以 shot_id 冒充 node id）；節點已有成片媒體時
   * 後端 plan_nodes 會回空並 422，前端比照 ready() 以媒體欄位本地攔截、不呼叫端點。
   * 報價僅供參考，不阻塞派發；切鏡／換模型／換專案時在途結果一律丟棄。
   */
  async quoteCurrentShot(modelId: string): Promise<WorkflowQuote | null> {
    const { projectId, shotId, view } = this.state
    if (projectId === null || !shotId || !view) return null
    if (!modelId) { this.set({ quote: null, quoteError: '請先選擇視頻模型' }); return null }
    if (this.state.quoting) return null
    const epoch = this.epoch
    const seq = this.quoteSeq
    this.set({ quoting: true, quoteError: '' })
    try {
      const canvas = await this.api.canvas(projectId)
      if (epoch !== this.epoch || seq !== this.quoteSeq) return null
      const nodeId = videoNodeIdForShot(shotId)
      const node = (canvas.document?.nodes ?? []).find((n) => n.id === nodeId)
      if (!node) {
        this.set({ quote: null, quoteError: '此鏡頭尚未生成，無法預估', quoteShotId: null, quoteModelId: null, quoteAvailability: 'no-node', quoteAvailabilityShotId: shotId })
        return null
      }
      if (canvasNodeHasMedia(node)) {
        this.set({ quote: null, quoteError: '已有成片，無需報價', quoteShotId: null, quoteModelId: null, quoteAvailability: 'written-back', quoteAvailabilityShotId: shotId })
        return null
      }
      this.set({ quoteAvailability: 'quotable', quoteAvailabilityShotId: shotId })
      const quote = await this.api.quoteWorkflow(projectId, {
        target_ids: [nodeId], settings: { videoModel: modelId }, expected_version: view.document_version,
      })
      if (epoch !== this.epoch || seq !== this.quoteSeq || this.state.shotId !== shotId) return null
      this.set({ quote, quoteError: '', quoteShotId: shotId, quoteModelId: modelId })
      return quote
    } catch (cause) {
      if (epoch !== this.epoch || seq !== this.quoteSeq) return null
      this.set({ quote: null, quoteError: message(cause), quoteShotId: null, quoteModelId: null })
      return null
    } finally {
      if (epoch === this.epoch && seq === this.quoteSeq) this.set({ quoting: false })
    }
  }

  /** 讀取單鏡任務狀態；回應只有在「仍是同一專案與同一鏡頭、且版本不退」時才採用。 */
  async refreshTask(shotId: string): Promise<void> {
    const { projectId } = this.state
    if (projectId === null) return
    const epoch = this.epoch
    try {
      const status = await this.api.task(projectId, shotId)
      if (epoch !== this.epoch || this.state.shotId !== shotId) return
      const cur = this.state.status
      if (cur && cur.shot_id === shotId && !isNewerOrSame(cur.document_version, status.document_version)) return
      if (cur && cur.shot_id === shotId && cur.shot_task && status.shot_task && cur.shot_task.task_id === status.shot_task.task_id) {
        const kept = reconcileShotTask(cur.shot_task, status.shot_task)
        if (kept !== status.shot_task) return
      }
      this.set({ status })
    } catch (cause) {
      if (epoch !== this.epoch) return
      this.set({ error: message(cause) })
    }
  }

  /** 輪詢：只在選定 Shot 有進行中任務、或正在等待取消／回寫時繼續；終態後自動停止。 */
  private schedulePolling() {
    this.stopPolling()
    if (!this.shouldPoll()) return
    const epoch = this.epoch
    this.timer = this.setTimer(() => { void this.tick(epoch) }, this.pollMs)
  }
  private shouldPoll(): boolean {
    const { view, shotId, status } = this.state
    const task = shotId ? view?.shots[shotId]?.video_task : null
    if (!task) return false
    if (isGiveup(status)) return false // 回寫已放棄：等待人工恢復，不再輪詢
    if ((ACTIVE_SHOT_TASK as readonly string[]).includes(task.status)) return true
    // 任務已終態但自動回寫尚未完成（Shot 仍在進行中視圖外）：status.task.writeback 為空代表仍待回寫
    return Boolean(status?.task && status.task.status === 'succeeded' && !status.task.writeback)
  }
  private async tick(epoch: number) {
    if (epoch !== this.epoch) return
    const { projectId, shotId } = this.state
    if (projectId === null || !shotId) return
    try {
      const view = await this.api.view(projectId)
      if (epoch !== this.epoch) return
      this.acceptView(view)
    } catch { /* 暫時性失敗：下一輪再試 */ }
    if (epoch !== this.epoch) return
    await this.refreshTask(shotId)
    if (epoch === this.epoch) this.schedulePolling()
  }
  stopPolling() { if (this.timer !== null) { this.clearTimer(this.timer); this.timer = null } }
  /** 作廢所有在途請求並停止輪詢（不清訂閱：元件重掛後可再 open）。 */
  dispose() { this.epoch += 1; this.stopPolling() }

  /** 取得（或沿用）同一意圖的 client_request_id。 */
  private requestId(key: string) {
    let id = this.intents.get(key)
    if (!id) { id = this.newId(); this.intents.set(key, id) }
    return id
  }

  private current() {
    const { view, shotId, projectId } = this.state
    const shot = shotId && view ? view.shots[shotId] : null
    return { projectId, shotId, shot }
  }

  /** 首次派發（Previs 為首幀的 I2V）。綁定值取自畫面上的後端視圖，過期則後端回 409。 */
  async generate(options: GenerateOptions): Promise<DispatchResult | null> {
    const { projectId, shotId, shot } = this.current()
    if (projectId === null || !shotId || !shot?.previs || this.state.busy) return null
    const key = intentKey('dispatch', shotId, shot.previs.sha256, shot.revision)
    return this.submit(key, (client_request_id) => this.api.dispatch(projectId, shotId, {
      ...options, expected_previs_sha256: shot.previs!.sha256, expected_storyboard_revision: shot.revision, client_request_id,
    }), '已派发影片生成')
  }

  /** 正式重試（失敗／QC 失敗／已取消）或恢復（自動回寫放棄）；沿用 retry 端點與 client_request_id。 */
  async retry(options: GenerateOptions): Promise<DispatchResult | null> {
    const { projectId, shotId, shot } = this.current()
    const task = shot?.video_task
    if (projectId === null || !shotId || !shot?.previs || !task || this.state.busy) return null
    const key = intentKey('retry', shotId, shot.previs.sha256, shot.revision, task.task_id)
    const recover = this.state.status?.retry.mode === 'recover_giveup'
    return this.submit(key, (client_request_id) => this.api.retry(projectId, shotId, {
      ...options, expected_previs_sha256: shot.previs!.sha256, expected_storyboard_revision: shot.revision, client_request_id, retry_of: task.task_id,
    }), recover ? '已恢复并重新派发' : '已重新派发（新任务）')
  }

  private async submit(key: string, call: (clientRequestId: string) => Promise<DispatchResult>, notice: string): Promise<DispatchResult | null> {
    const epoch = this.epoch
    const shotId = this.state.shotId!
    const id = this.requestId(key)
    this.set({ busy: true, error: '', notice: '' })
    try {
      const result = await call(id)
      if (epoch !== this.epoch) return null
      this.intents.delete(key)
      this.set({ notice: result.replayed ? '请求已受理（重复请求未重复计费）' : notice })
      await this.afterAction(shotId, epoch)
      return result
    } catch (cause) {
      if (epoch !== this.epoch) return null
      // 後端明確回應（4xx/5xx 且有 status）：意圖結束，下次重新送出使用新的 id；網路層未知結果：保留 id 以便重送回放
      if (cause instanceof ProductionApiError && cause.status > 0) this.intents.delete(key)
      this.set({ error: message(cause) })
      await this.afterAction(shotId, epoch).catch(() => undefined)
      return null
    } finally {
      if (epoch === this.epoch) this.set({ busy: false })
    }
  }

  /** 請求取消目前進行中的任務（冪等）；終止由後端確認後才會顯示為已取消。 */
  async cancel(): Promise<CancelResult | null> {
    const { projectId, shotId, shot } = this.current()
    const task = shot?.video_task
    if (projectId === null || !shotId || !task || this.state.busy) return null
    const epoch = this.epoch
    this.set({ busy: true, error: '', notice: '' })
    try {
      const result = await this.api.cancel(projectId, shotId, task.task_id)
      if (epoch !== this.epoch) return null
      this.set({ notice: result.result === 'already_terminal' ? '任务已结束' : '已请求取消，等待上游确认终止' })
      await this.afterAction(shotId, epoch)
      return result
    } catch (cause) {
      if (epoch !== this.epoch) return null
      this.set({ error: message(cause) })
      await this.afterAction(shotId, epoch).catch(() => undefined)
      return null
    } finally {
      if (epoch === this.epoch) this.set({ busy: false })
    }
  }

  private async afterAction(shotId: string, epoch: number) {
    const { projectId } = this.state
    if (projectId === null) return
    const view = await this.api.view(projectId)
    if (epoch !== this.epoch) return
    this.acceptView(view)
    if (this.state.shotId === shotId) { this.state = { ...this.state, status: null }; await this.refreshTask(shotId) }
    if (epoch === this.epoch) this.schedulePolling()
  }

  /** 按鈕可用性（供面板使用）。 */
  actions(canEdit: boolean, hasModel: boolean) {
    const { shot } = this.current()
    return actionState(shot, this.state.status, { canEdit, busy: this.state.busy, hasModel })
  }
}

function message(cause: unknown): string {
  return cause instanceof Error && cause.message ? cause.message : '请求失败'
}
export { TERMINAL_SHOT_TASK }
