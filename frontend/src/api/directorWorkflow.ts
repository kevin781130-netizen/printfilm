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
