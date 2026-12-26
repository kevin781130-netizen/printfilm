/** S-c 管線儀表 REST：查詢 H3 管線 8 段狀態與最近交付報告（僅專案擁有者；後端最終裁決）。
 *
 *  放在 src/api/：director-console 目錄守衛禁止功能目錄內出現寫入呼叫；
 *  狀態機（features/director-console/pipelineDashboard.ts）只消费本模組。
 */
import { createJsonRequester } from './client'

export class PipelineStatusApiError extends Error {
  code: string
  status: number

  constructor(message: string, code: string, status: number) {
    super(message)
    this.name = 'PipelineStatusApiError'
    this.code = code
    this.status = status
  }
}

function pipelineStatusErrorFromResponse(status: number, detail: unknown): PipelineStatusApiError {
  const d = detail as { code?: unknown; message?: unknown } | string | null | undefined
  if (d && typeof d === 'object') {
    return new PipelineStatusApiError(
      String(d.message || '管線狀態請求失敗'),
      String(d.code || `HTTP_${status}`),
      status,
    )
  }
  return new PipelineStatusApiError(
    typeof d === 'string' && d ? d : '管線狀態請求失敗',
    `HTTP_${status}`,
    status,
  )
}

const jsonRequest = createJsonRequester((response, detail) => {
  throw pipelineStatusErrorFromResponse(response.status, detail)
})

export type PipelineReportView = {
  stages: string[]
  ok?: boolean
  burn_subtitles?: boolean
  pacing?: Record<string, unknown>
  motion?: Record<string, unknown>
  qc?: Record<string, unknown>
  dst?: string
  recorded_at?: string
}

export type PipelineStatusView = {
  status: 'reported' | 'no_report'
  stages: string[]
  report: PipelineReportView | null
}

export async function fetchPipelineStatus(projectId: number): Promise<PipelineStatusView> {
  return jsonRequest<PipelineStatusView>(`/api/projects/${projectId}/pipeline/status`)
}