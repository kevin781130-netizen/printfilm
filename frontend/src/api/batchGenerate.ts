/** Step 3 批量任務 REST 層（對齊後端 POST /api/projects/{id}/batch-generate）。
 *  後端只落盤計畫並回傳 queued_awaiting_gpu_approval，不啟動生成；放在 src/api/ 以符合導演台目錄守衛。 */
import { createJsonRequester } from './client'
import { parseBatchPlan, type BatchPlanSummary, type BatchRequestBody } from '../lib/shotBlocking'

const request = createJsonRequester()

export class BatchGenerateApiError extends Error {}

export async function createBatchGenerate(projectId: number, body: BatchRequestBody): Promise<BatchPlanSummary> {
  const parsed = parseBatchPlan(
    await request<unknown>(`/api/projects/${encodeURIComponent(String(projectId))}/batch-generate`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  )
  if (!parsed) throw new BatchGenerateApiError('BATCH_RESPONSE_UNRECOGNIZED')
  return parsed
}
