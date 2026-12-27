/**
 * Production 產線 REST 客戶端（契約見 backend production_routes.py）。
 * 以注入的 request 函式發送請求（正式環境為帶登入 token 的 JSON requester），方便測試。
 * 注意：請求 body 絕不包含 billing_owner_id／operator_user_id——計費歸屬由後端依專案所有權與登入身分推導。
 */
import type { ProductionView, ProductionShot, TaskStatusView, RetryVerdict, ShotAssetsResponse, AgentSessionSummary, AgentSessionsResponse, ToolEstimateRequest } from './productionModel.ts'

export type Request = <T>(path: string, init?: RequestInit) => Promise<T>

export type DispatchParams = {
  model_id: string; expected_previs_sha256: string; expected_storyboard_revision: number
  /** S-x2 W3：首幀綁定必填（backend FIRST_FRAME_REQUIRED fail-closed；缺者不得派發）。 */
  expected_first_frame_sha256?: string
  resolution?: string; aspect_ratio?: string; generate_audio?: boolean; client_request_id: string
}
export type DispatchResult = {
  task_id: string; platform_task_id: number; status: string; project_id: number; shot_id: string
  previs_sha256: string; storyboard_revision: number; billing_owner_id: number; operator_user_id: number
  document_version: number; attempt?: number; retry_of?: string | null; replayed?: boolean; run_id?: string
}
export type CancelResult = {
  project_id: number; shot_id: string; task_id: string; platform_task_id: number; billing_owner_id: number; operator_user_id: number
  result: 'cancel_requested' | 'already_requested' | 'already_terminal'; status: string; shot_task_status?: string
  upstream_termination?: 'pending_confirmation' | 'not_submitted'
}
export type EligibilityResult = RetryVerdict & { project_id: number; shot_id: string; task_id: string | null }

export type ShotDirectorFields = {
  execution_mode?: 'image' | 'video' | 'skip'
  target_duration_sec?: number
  approval_status?: 'draft' | 'approved' | 'retake_requested'
  shot_size?: string
  camera_angle?: string
  camera_movement?: string
  beat_id?: string
  six_section?: Record<string, string>
  /** H3-3：`[]` 清空對白；`{}` 清空連戲。 */
  dialogue?: Array<{ speaker: string; text: string; start_sec?: number; end_sec?: number }>
  continuity?: { follows_shot_id: string; scenetrans: string } | Record<string, never>
}
export type UpdateShotDirectorResult = {
  shot_id: string; shot: ProductionShot; document_version: number
}

export type AssembleEpisodeOptions = {
  render_mp4?: boolean
  media_path_map?: Record<string, string>
  cut_name?: string
  domain?: 'studio' | 'drama' | 'project'
}
export type AssembleEpisodeResult = {
  pin_id: number; plan_digest: string; rendered: boolean
  output_mp4?: string; size_bytes?: number; duration_sec?: number
  missing_assets?: string[]
}

/** 後端錯誤（detail.code／message）轉為可辨識的例外。 */
export class ProductionApiError extends Error {
  code: string
  status: number
  constructor(message: string, code: string, status: number) { super(message); this.name = 'ProductionApiError'; this.code = code; this.status = status }
}

/** 從 http 層例外取出 {code, message, status}；網路層失敗（沒有 status）視為結果未知。 */
export function toProductionError(cause: unknown): ProductionApiError {
  if (cause instanceof ProductionApiError) return cause
  const err = cause as { status?: number; message?: string; detail?: unknown; body?: unknown; payload?: unknown }
  const detail = (err.detail ?? (err.body as { detail?: unknown } | undefined)?.detail ?? (err.payload as { detail?: unknown } | undefined)?.detail) as { code?: string; message?: string } | string | undefined
  const code = typeof detail === 'object' && detail?.code ? detail.code : err.status ? `HTTP_${err.status}` : 'NETWORK_ERROR'
  const message = typeof detail === 'object' && detail?.message ? detail.message : typeof detail === 'string' ? detail : err.message || '请求失败'
  return new ProductionApiError(message, code, Number(err.status || 0))
}

/** 由 HTTP 回應（status + FastAPI detail）建立帶機器碼的錯誤；detail 可為 {code,message} 或字串。 */
export function productionErrorFromResponse(status: number, detail: unknown, fallback = '请求失败'): ProductionApiError {
  const d = detail as { code?: unknown; message?: unknown } | string | null | undefined
  if (d && typeof d === 'object') return new ProductionApiError(String(d.message || fallback), String(d.code || `HTTP_${status}`), status)
  return new ProductionApiError(typeof d === 'string' && d ? d : fallback, `HTTP_${status}`, status)
}

export function createProductionApi(request: Request) {
  const base = (projectId: number) => `/api/printfilm-studio/projects/${projectId}/production`
  const shot = (projectId: number, shotId: string) => `${base(projectId)}/shots/${encodeURIComponent(shotId)}`
  const post = <T>(path: string, body: unknown, signal?: AbortSignal) => request<T>(path, { method: 'POST', body: JSON.stringify(body), signal }).catch((cause) => { throw toProductionError(cause) })
  const send = <T>(method: 'PATCH' | 'PUT', path: string, body: unknown) => request<T>(path, { method, body: JSON.stringify(body) }).catch((cause) => { throw toProductionError(cause) })
  const get = <T>(path: string, signal?: AbortSignal) => request<T>(path, { signal }).catch((cause) => { throw toProductionError(cause) })
  return {
    /** 專案產線視圖（資產／分鏡／Previs／影片任務），重開專案時以此還原。 */
    view: (projectId: number, signal?: AbortSignal) => get<ProductionView>(`${base(projectId)}/status`, signal),
    /** 單鏡任務狀態、失敗原因、上游終止狀態與重試資格。 */
    task: (projectId: number, shotId: string, signal?: AbortSignal) => get<TaskStatusView>(`${shot(projectId, shotId)}/task`, signal),
    /** 單鏡引用的資產（後端依 shot.asset_ids 解析；遺失者 present=false）。 */
    shotAssets: (projectId: number, shotId: string, signal?: AbortSignal) => get<ShotAssetsResponse>(`${shot(projectId, shotId)}/assets`, signal),
    eligibility: (projectId: number, shotId: string, signal?: AbortSignal) => get<EligibilityResult>(`${shot(projectId, shotId)}/retry-eligibility`, signal),
    /** 派發影片（Previs 作為首幀）；同一 client_request_id 重送只會回放，不重複建立／計費。 */
    dispatch: (projectId: number, shotId: string, params: DispatchParams) => post<DispatchResult>(`${shot(projectId, shotId)}/video`, params),
    /** 正式重試：新 task_id；retry_of 省略時重試 Shot 目前任務。 */
    retry: (projectId: number, shotId: string, params: DispatchParams & { retry_of?: string }) => post<DispatchResult>(`${shot(projectId, shotId)}/retry`, params),
    /** 請求取消；終止由後端 scheduler 確認後才寫回 Shot。 */
    cancel: (projectId: number, shotId: string, taskId?: string) => post<CancelResult>(`${shot(projectId, shotId)}/cancel`, taskId ? { task_id: taskId } : {}),
    /** 更新單鏡導演欄位（execution_mode / target_duration_sec / approval_status）。 */
    updateShotDirector: (projectId: number, shotId: string, fields: ShotDirectorFields) =>
      send<UpdateShotDirectorResult>('PATCH', `${shot(projectId, shotId)}/director`, fields),
    /** H3-1：讀節拍表（未建表回 status=not_built）。 */
    beats: (projectId: number, signal?: AbortSignal) => get<unknown>(`${base(projectId)}/beats`, signal),
    /** H3-1：整表替換節拍表；被鏡頭引用的節拍不可移除（409 BEAT_IN_USE）。 */
    putBeats: (projectId: number, beats: unknown[]) => send<unknown>('PUT', `${base(projectId)}/beats`, { beats }),
    /** 一鍵合成成片 MP4（W296 缺口 3）：收集可派發鏡頭、建立時間軸 pin、組裝 plan，可選真實 FFmpeg 渲染。 */
    assembleEpisode: (projectId: number, options: AssembleEpisodeOptions) =>
      post<AssembleEpisodeResult>(`${base(projectId)}/assemble-episode`, options),
    /** Agent 會話列表（狀態顯示與快速重新連線）。 */
    agentSessions: (projectId: number, signal?: AbortSignal) => get<AgentSessionsResponse>(`/api/printfilm-studio/projects/${projectId}/agent/sessions`, signal),
    /** 建立新 Agent 會話（重新連線：以新會話取代失效連線）。 */
    createAgentSession: (projectId: number) => post<AgentSessionSummary>(`/api/printfilm-studio/projects/${projectId}/agent/sessions`, {}),
    /** 生成前只讀估價（POST /api/tools/estimate）：不建立任務、不計費；僅供參考。 */
    estimateTool: (params: ToolEstimateRequest, signal?: AbortSignal) =>
      post<unknown>('/api/tools/estimate', params, signal),
  }
}
export type ProductionApi = ReturnType<typeof createProductionApi>
