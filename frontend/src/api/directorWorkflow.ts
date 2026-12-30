/** 導演台工作流後端層（/api/director-workflow）。放 src/api/：功能目錄禁止直接寫入呼叫。 */
import { createJsonRequester, requestResponse } from './client'
import type { RenderRequest } from '../lib/directorV4'
import { withoutNewFields, type DirectorPlanRequest } from '../lib/directorWorkflow'

const request = createJsonRequester()

export type DirectorPlanResult = {
  mode: string
  music: 'bed' | 'lead'
  models: string[]
  shots: { shot_no: number; duration_s: number; dropped_refs: number; body: Record<string, unknown> }[]
}

/** dry-run：只回傳每鏡實際會送出的請求，不連引擎、不用 GPU。 */
export async function planDirectorShots(body: DirectorPlanRequest): Promise<DirectorPlanResult> {
  const send = (payload: DirectorPlanRequest) => request<DirectorPlanResult>('/api/director-workflow/plan', { method: 'POST', body: JSON.stringify(payload) })
  try {
    return await send(body)
  } catch (cause) {
    // 舊後端的請求模型不認得 no_subtitles／audio_mode（422）：拿掉新欄位重試一次，其餘錯誤照常拋出。
    if ((cause as { status?: number })?.status === 422) return send(withoutNewFields(body))
    throw cause
  }
}

import { parseDirectorStatus, type DirectorStatus } from '../lib/directorWorkflow'

/** 逐鏡成果與組裝狀態（後端依實際檔案回報）。 */
export async function fetchDirectorStatus(projectId: number): Promise<DirectorStatus | null> {
  return parseDirectorStatus(await request<unknown>(`/api/director-workflow/status/${encodeURIComponent(String(projectId))}`))
}

/** 依 shot_no 串接成片，並依模式（短劇 bed／MV lead）混入配樂；musicUrl 需為 /static/ 位址。 */
export async function assembleDirector(body: { project_id: number; mode: string; expected_shots: number[]; music_url?: string; audio_mode?: string; no_subtitles?: boolean }): Promise<{ music: 'bed' | 'lead'; url: string | null }> {
  const send = (payload: typeof body) => request<{ music: 'bed' | 'lead'; url: string | null }>('/api/director-workflow/assemble', { method: 'POST', body: JSON.stringify(payload) })
  try {
    return await send(body)
  } catch (cause) {
    if ((cause as { status?: number })?.status === 422) {
      const { audio_mode: _a, no_subtitles: _n, ...rest } = body
      void _a; void _n
      return send(rest)
    }
    throw cause
  }
}

/** 局部重繪（會用 GPU，必須 confirm_gpu=true；前端尚未提供遮罩繪製介面）。 */
export function inpaintShot(body: { project_id: number; canvas: string; mask: string; prompt: string; denoise: number; facefix?: boolean; confirm_gpu: boolean }): Promise<{ url: string }> {
  return request('/api/director-workflow/inpaint', { method: 'POST', body: JSON.stringify(body) })
}

/** 單鏡（或多鏡）送 tela 出片；後端強制 confirm_gpu=true。 */
export async function renderDirectorShots(body: RenderRequest): Promise<unknown> {
  const send = (payload: unknown) => request('/api/director-workflow/render', { method: 'POST', body: JSON.stringify(payload) })
  try {
    return await send(body)
  } catch (cause) {
    // 舊後端 ShotIn 不收 loras（422）：拿掉 loras 重試一次；prompt 與 seed 保留。
    if ((cause as { status?: number })?.status === 422 && body.shots.some((s) => s.loras)) return send({ ...body, shots: body.shots.map(({ loras: _l, ...s }) => { void _l; return s }) })
    throw cause
  }
}

/** 試聽：回傳音訊 blob；後端沒有此端點時拋錯，由呼叫端降級。 */
export async function fetchTtsPreview(text: string, voice: string): Promise<Blob> {
  const res = await requestResponse('/api/director-workflow/tts-preview', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ text, voice }),
  })
  const blob = await res.blob()
  if (!blob.size) throw new Error('empty tts preview')
  return blob
}

/** 獨立台詞合成：回傳 /static/ 音檔位址；後端沒有此端點或失敗時拋錯，由呼叫端降級本機占位。 */
export async function createDialogueAudio(projectId: number, body: { shot_no: number; role_slot: number; text: string; voice: string }): Promise<string> {
  const result = await request<{ url?: string }>(`/api/director-workflow/dialogue-audio/${encodeURIComponent(String(projectId))}`, { method: 'POST', body: JSON.stringify(body) })
  if (typeof result.url !== 'string' || !result.url.startsWith('/static/')) throw new Error('dialogue audio url missing')
  return result.url
}

/** W4157：可用 LoRA 清單（後端沒有此端點時拋錯，呼叫端顯示友善提示）。 */
export function fetchDirectorLoras(): Promise<unknown> {
  return request<unknown>('/api/director-workflow/loras')
}

/** W4157：本機 Strata 一鍵生稿，回傳結構化 shots（畫面、台詞、鏡位）。 */
export function generateDirectorScript(body: { idea: string; shot_count: number; characters: { role_slot: number; name: string }[]; text_base_url: string; text_model: string; project_id?: number }): Promise<unknown> {
  return request<unknown>('/api/director-workflow/generate-script', { method: 'POST', body: JSON.stringify(body) })
}

export async function uploadDirectorFile(projectId: number | null, file: File): Promise<string> {
  if (projectId) {
    const form = new FormData()
    form.append('file', file)
    try {
      const result = await request<{ url?: string }>(`/api/director-workflow/upload/${projectId}`, { method: 'POST', body: form })
      if (typeof result.url === 'string' && result.url.startsWith('/static/')) return result.url
    } catch { /* Older deployments keep the preview local. */ }
  }
  return URL.createObjectURL(file)
}

/** W4160：導演寫稿 SKILL（.md）——目前生效的、可切換清單。後端尚未提供時拋錯（404），呼叫端退回內建預設。 */
export function fetchDirectorSkill(): Promise<unknown> {
  return request<unknown>('/api/director-workflow/skill')
}
export function selectDirectorSkill(name: string): Promise<unknown> {
  return request<unknown>('/api/director-workflow/skill/select', { method: 'POST', body: JSON.stringify({ name }) })
}
export function uploadDirectorSkill(file: File): Promise<unknown> {
  const form = new FormData()
  form.append('file', file)
  return request<unknown>('/api/director-workflow/skill/upload', { method: 'POST', body: form })
}
