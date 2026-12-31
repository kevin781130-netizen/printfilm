/** 独立创作工具 API：/api/tools/* */

import { throwApiError } from '../lib/apiError'
import { API_BASE, createJsonRequester } from './client'
import { apiErrorMessage } from './http'
import type { DramaAsset } from './drama'
import type { AssetDetailReference } from '../lib/assetDetailReferences'

/** 工具请求统一处理登录失效；仅生成入口沿用全局计费提示。 */
function requestToolJson<T>(
  path: string,
  fallback: string,
  init?: RequestInit,
  notifyBilling = false,
): Promise<T> {
  return createJsonRequester((response, detail) => {
    if (response.status === 401) throw new Error('未登录')
    if (notifyBilling) throwApiError(response.status, detail, fallback)
    throw new Error(apiErrorMessage(detail, fallback))
  })<T>(path, init)
}

export type ToolRunResult = {
  kind: string
  urls: string[]
  task_id?: string | null
  status: string
  preview_url?: string | null
  message?: string | null
}

export type ToolTaskResult = {
  status: string
  kind: string
  urls: string[]
  error?: string | null
}

export type StudioTaskQueryItem = {
  can_cancel?: boolean
  generation_stage?: string
  asset_id?: number | null
  id: string
  status: string
  result: { urls?: string[]; preview_url?: string | null } | null
  error: string | null
  user_id: string
  node_id: string
  created_at: number
  spec: { prompt?: string; model?: string; size?: string; count?: number; references?: unknown[] }
  kind: string
}

/** 按任务编号批量查询画布生成状态。 */
export function queryStudioTasks(ids: string[], projectId?: number): Promise<{ data: StudioTaskQueryItem[]; missing_ids: string[] }> {
  return requestToolJson(projectId ? `/api/printfilm-studio/projects/${projectId}/tasks/query` : '/api/tools/tasks/query', '查询失败', {
    method: 'POST',
    body: JSON.stringify({ ids }),
  })
}

export type ToolRunRecord = {
  id: number
  source?: 'task' | 'tool'
  record_key?: string
  domain?: string | null
  task_type?: string | null
  text_content?: string | null
  billing_status?: string | null
  tool_id: string
  kind: string
  status: string
  prompt: string
  preview_url?: string | null
  urls: string[]
  task_id?: string | null
  params?: Record<string, unknown> | null
  references?: AssetDetailReference[]
  error?: string | null
  created_at: string
  platform_task_id?: number | null
  provider_task_id?: string | null
  provider_name?: string | null
  provider_status?: string | null
  queue_type?: string | null
  started_at?: string | null
  finished_at?: string | null
  billing_charged_fen?: number | null
}

export type ToolRunList = {
  items: ToolRunRecord[]
  total: number
  page: number
  page_size: number
  counts?: Record<string, number>
}

// 将 /static 相对路径补全为可访问地址
export function resolveToolMediaUrl(url?: string | null): string {
  if (!url) return ''
  if (url.startsWith('http://') || url.startsWith('https://') || url.startsWith('data:')) {
    return url
  }
  if (url.startsWith('/')) return `${API_BASE}${url}`
  return url
}

export type ToolRunPayload = {
  engine?: string
  projectId?: number
  editHeaders?: HeadersInit
  autoBinding?: string
  modelId?: string
  resolution?: string
  toolId: string
  prompt?: string
  negative?: string
  ratio?: string
  strength?: string
  mode?: string
  pack?: string
  duration?: string
  motion?: string
  voice?: string
  files?: File[]
  videoMode?: 'text_to_video' | 'first_last_frame' | 'omni_reference'
  references?: ToolReferenceInput[]
  generateAudio?: boolean
  priceVersion?: number
  nodeId?: string
  /** 读取角色绑定的来源节点；结果写入新节点时与 nodeId 不同 */
  identityNodeId?: string
  loraSelections?: { id: string; weight: number }[]
  /** H3 restricted LoRA：分級確認卡 confirm 的結果；只在明確 true 且有 ack ids 時送出，後端仍會驗決策檔與 sha。 */
  allowRestricted?: boolean
  restrictedAckIds?: string[]
}

/** 上传仅提交文件索引，资产仅提交 ID；媒体地址由服务端校验归属后读取。 */
export type ToolReferenceInput = {
  role: 'first_frame' | 'last_frame' | 'reference_image' | 'reference_video' | 'reference_audio'
  file_index?: number
  asset_id?: number
}

export type ToolReferenceAsset = DramaAsset & { media_kind: 'image' | 'video' | 'audio' }
export type StudioToolEstimatePayload = {
  tool_id: string
  model_id: string
  resolution: string
  ratio: string
  duration: string
  generate_audio?: boolean
  video_mode: NonNullable<ToolRunPayload['videoMode']>
  references: ToolReferenceInput[]
}
export type GenerationConfig = {
  routable_audio?: string[]
  models: { image: string; video: string; audio: string }
  audio_models?: { id: string; label: string }[]
}
export type StudioToolEstimate = {
  estimate_fen: number
  estimate_yuan: number | string
  billing_enabled: boolean
  billing_mode: 'fixed_media' | 'legacy'
  price_version: number | null
}

/** 生成前只读报价，不上传媒体、不创建任务或冻结余额。 */
export function estimateStudioTool(payload: StudioToolEstimatePayload, signal?: AbortSignal): Promise<StudioToolEstimate> {
  return requestToolJson('/api/tools/estimate', '预计消耗暂不可用', { method: 'POST', body: JSON.stringify(payload), signal })
}

/** 服务端分页查询当前用户可引用的资产媒体。 */
export function listToolReferenceAssets({ kind, q = '', page = 1, pageSize = 24 }: {
  kind?: 'image' | 'video' | 'audio'; q?: string; page?: number; pageSize?: number
}, signal?: AbortSignal): Promise<{ items: ToolReferenceAsset[]; total: number; page: number; page_size: number }> {
  const qs = new URLSearchParams({ page: String(page), page_size: String(pageSize) })
  if (kind) qs.set('kind', kind)
  if (q) qs.set('q', q)
  return requestToolJson(`/api/tools/reference-assets?${qs}`, '加载资产库失败', { signal })
}

export type StudioEngine = { id: string; version: string | null; available: boolean }

export type EngineRenderRequest = {
  engine_id: string
  input: Record<string, unknown>
}

export type EngineRenderOutputContract = {
  rendered_path: string
  codec: string
  width: number
  height: number
  fps: number
  frame_count: number
  duration_sec: number
  sha256: string
}

export type EngineRenderResponse = {
  ok: boolean
  code: string | null
  fallback: string | null
  engine_id?: string
  engine_version?: string
  output_contract?: EngineRenderOutputContract
  preview_url?: string
}

export async function listStudioEngines(signal?: AbortSignal): Promise<StudioEngine[]> {
  const result = await requestToolJson<{ selector_configured: boolean; engines: StudioEngine[] }>(
    '/api/engine-selector/engines', '加载引擎失败', { signal },
  )
  return result.selector_configured && Array.isArray(result.engines)
    ? result.engines.filter((engine) => engine?.available === true && typeof engine.id === 'string' && engine.id.trim() !== '')
    : []
}

export function renderWithStudioEngine(payload: EngineRenderRequest): Promise<EngineRenderResponse> {
  return requestToolJson<EngineRenderResponse>('/api/engine-selector/render', '引擎渲染失败', {
    method: 'POST',
    body: JSON.stringify(payload),
  })
}

// 提交工具生成（multipart）
export async function runStudioTool(payload: ToolRunPayload): Promise<ToolRunResult> {
  const body = new FormData()
  body.append('tool_id', payload.toolId)
  if (payload.engine) body.append('engine', payload.engine)
  if (payload.autoBinding) body.append('auto_binding', payload.autoBinding)
  body.append('model_id', payload.modelId || '')
  body.append('resolution', payload.resolution || '')
  body.append('prompt', payload.prompt || '')
  body.append('negative', payload.negative || '')
  body.append('ratio', payload.ratio || '')
  body.append('strength', payload.strength || '')
  body.append('mode', payload.mode || '')
  body.append('pack', payload.pack || '')
  body.append('duration', payload.duration || '')
  body.append('motion', payload.motion || '')
  body.append('voice', payload.voice || 'narrator_calm')
  if (payload.generateAudio !== undefined) body.append('generate_audio', String(payload.generateAudio))
  if (payload.nodeId) body.append('node_id', payload.nodeId)
  if (payload.identityNodeId) body.append('identity_node_id', payload.identityNodeId)
  if (payload.videoMode) body.append('video_mode', payload.videoMode)
  if (payload.references) body.append('references', JSON.stringify(payload.references))
  if (payload.priceVersion !== undefined) body.append('price_version', String(payload.priceVersion))
  if (payload.loraSelections !== undefined) body.append('lora_selections', JSON.stringify(payload.loraSelections))
  if (payload.allowRestricted === true && payload.restrictedAckIds?.length) {
    body.append('allow_restricted', 'true')
    body.append('restricted_ack_ids', JSON.stringify(payload.restrictedAckIds))
  }
  for (const file of payload.files || []) {
    body.append('files', file)
  }
  return requestToolJson(payload.projectId ? `/api/printfilm-studio/projects/${payload.projectId}/generations` : '/api/tools/run', '生成失败', { method: 'POST', body, headers: payload.editHeaders }, true)
}

// 查询视频任务状态
export async function pollStudioToolTask(taskId: string): Promise<ToolTaskResult> {
  return requestToolJson(`/api/tools/tasks/${encodeURIComponent(taskId)}`, '查询失败')
}

// 个人中心：分页拉取工具创作记录
export type ToolRunFilters = { kind?: string; status?: string; task_id?: string; created_from?: string; created_to?: string; q?: string }

export async function listToolRuns(page = 1, pageSize = 8, filters: ToolRunFilters = {}): Promise<ToolRunList> {
  const qs = new URLSearchParams({ page: String(page), page_size: String(pageSize) })
  for (const [key, value] of Object.entries(filters)) if (value) qs.set(key, value)
  return requestToolJson(`/api/tools/runs?${qs}`, '加载失败')
}

export async function getGenerationConfig(): Promise<GenerationConfig> {
  return requestToolJson('/api/tools/config', '加载模型配置失败')
}

// 个人中心：单条创作详情（含 OSS 结果地址）
export async function getToolRun(runId: number): Promise<ToolRunRecord> {
  return requestToolJson(`/api/tools/runs/${runId}`, '加载失败')
}

// W4371：程式碼影片逐鏡 API（/api/engine-selector/shots）。失敗時後端回 {ok:false, code, detail}。
export type ShotApiFailure = { ok: false; code: string; detail: string | null }
type ShotApi<T> = T | ShotApiFailure
const shotJson = <T,>(path: string, method: string, body?: unknown) => requestToolJson<ShotApi<T>>(
  `/api/engine-selector/shots${path}`, '逐鏡服務暫時無法使用',
  { method, headers: { 'Content-Type': 'application/json' }, body: body === undefined ? undefined : JSON.stringify(body) },
)
export const createShotPlan = <T,>(body: unknown) => shotJson<T>('/plans', 'POST', body)
export const shotStill = (planId: string, shotId: string, at: number) => shotJson<{ ok: true; url: string; frame: number }>(`/plans/${planId}/shots/${shotId}/still`, 'POST', { at })
export const saveShot = <T,>(planId: string, shotId: string, patch: unknown) => shotJson<{ ok: true; scene: T }>(`/plans/${planId}/shots/${shotId}`, 'PUT', patch)
export const renderShots = <T,>(planId: string, body: { only?: string }) => shotJson<T>(`/plans/${planId}/render`, 'POST', body)
export type ShotVoiceBody = { engine: 'windows_sapi' | 'qwen3_local'; voice?: string }
export const voiceShots = <T,>(planId: string, body: ShotVoiceBody = { engine: 'windows_sapi' }) => shotJson<T>(`/plans/${planId}/voice`, 'POST', body)
