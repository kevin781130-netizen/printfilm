/** 導演台工作流後端層（/api/director-workflow）。放 src/api/：功能目錄禁止直接寫入呼叫。 */
import { createJsonRequester } from './client'
import type { DirectorPlanRequest } from '../lib/directorWorkflow'

const request = createJsonRequester()

export type DirectorPlanResult = {
  mode: string
  music: 'bed' | 'lead'
  models: string[]
  shots: { shot_no: number; duration_s: number; dropped_refs: number; body: Record<string, unknown> }[]
}

/** dry-run：只回傳每鏡實際會送出的請求，不連引擎、不用 GPU。 */
export function planDirectorShots(body: DirectorPlanRequest): Promise<DirectorPlanResult> {
  return request<DirectorPlanResult>('/api/director-workflow/plan', { method: 'POST', body: JSON.stringify(body) })
}

import { parseDirectorStatus, type DirectorStatus } from '../lib/directorWorkflow'

/** 逐鏡成果與組裝狀態（後端依實際檔案回報）。 */
export async function fetchDirectorStatus(projectId: number): Promise<DirectorStatus | null> {
  return parseDirectorStatus(await request<unknown>(`/api/director-workflow/status/${encodeURIComponent(String(projectId))}`))
}

/** 依 shot_no 串接成片，並依模式（短劇 bed／MV lead）混入配樂；musicUrl 需為 /static/ 位址。 */
export function assembleDirector(body: { project_id: number; mode: string; expected_shots: number[]; music_url?: string }): Promise<{ music: 'bed' | 'lead'; url: string | null }> {
  return request('/api/director-workflow/assemble', { method: 'POST', body: JSON.stringify(body) })
}

/** 局部重繪（會用 GPU，必須 confirm_gpu=true；前端尚未提供遮罩繪製介面）。 */
export function inpaintShot(body: { project_id: number; canvas: string; mask: string; prompt: string; denoise: number; facefix?: boolean; confirm_gpu: boolean }): Promise<{ url: string }> {
  return request('/api/director-workflow/inpaint', { method: 'POST', body: JSON.stringify(body) })
}
