/** S-b 輸出層 REST：觸發 concat＋handoff／查詢工作狀態（僅專案擁有者；後端最終裁決）。
 *
 *  放在 src/api/：director-console 目錄守衛禁止功能目錄內出現寫入呼叫；
 *  狀態機（features/director-console/outputLayer.ts）只消费本模組。
 */
import { createJsonRequester } from './client'

export class OutputLayerApiError extends Error {
  code: string
  status: number

  constructor(message: string, code: string, status: number) {
    super(message)
    this.name = 'OutputLayerApiError'
    this.code = code
    this.status = status
  }
}

function outputLayerErrorFromResponse(status: number, detail: unknown): OutputLayerApiError {
  const d = detail as { code?: unknown; message?: unknown } | string | null | undefined
  if (d && typeof d === 'object') {
    return new OutputLayerApiError(
      String(d.message || '輸出層請求失敗'),
      String(d.code || `HTTP_${status}`),
      status,
    )
  }
  return new OutputLayerApiError(
    typeof d === 'string' && d ? d : '輸出層請求失敗',
    `HTTP_${status}`,
    status,
  )
}

const jsonRequest = createJsonRequester((response, detail) => {
  throw outputLayerErrorFromResponse(response.status, detail)
})

/** W7：字幕決策（與後端 OutputLayerBody 同枚舉；後端為最終裁決）。 */
export type SubtitleMode = 'none' | 'sidecar' | 'burn' | 'both'
export type SidecarFormat = 'srt' | 'vtt' | 'both'
export type OutputLayerOptions = { subtitleMode?: SubtitleMode; sidecarFormat?: SidecarFormat }

export type OutputLayerSubtitleFile = { name: string; format: 'srt' | 'vtt'; cue_count: number }
export type OutputLayerSubtitles = {
  mode: SubtitleMode
  formats: string[]
  files: OutputLayerSubtitleFile[]
  cue_count: number
  shots_without_cues: number
}

export type OutputLayerStatusView = {
  batch_job_id: string
  status: 'none' | 'running' | 'completed' | 'failed'
  code?: string
  message?: string
  shot_count?: number
  started_at?: number
  finished_at?: number
  master_file?: string
  handoff?: { file: string; shot_count: number }
  subtitles?: OutputLayerSubtitles
}

export type OutputLayerTriggerView = {
  batch_job_id: string
  status: string
  shot_count: number
  subtitles?: OutputLayerSubtitles
}

export async function triggerOutputLayer(
  projectId: number,
  batchJobId: string,
  options?: OutputLayerOptions,
): Promise<OutputLayerTriggerView> {
  // W7：僅在呼叫端提供字幕決策時才送 subtitle_mode／sidecar_format（舊呼叫的 body 不變）。
  const body: Record<string, unknown> = { batch_job_id: batchJobId }
  if (options?.subtitleMode !== undefined) body.subtitle_mode = options.subtitleMode
  if (options?.sidecarFormat !== undefined) body.sidecar_format = options.sidecarFormat
  return jsonRequest<OutputLayerTriggerView>(`/api/projects/${projectId}/output-layer`, {
    method: 'POST',
    body: JSON.stringify(body),
  })
}

export async function fetchOutputLayerStatus(
  projectId: number,
  batchJobId: string,
): Promise<OutputLayerStatusView> {
  return jsonRequest<OutputLayerStatusView>(
    `/api/projects/${projectId}/output-layer?batch_job_id=${encodeURIComponent(batchJobId)}`,
  )
}