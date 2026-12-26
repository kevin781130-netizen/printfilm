/** 白模預演 REST 層（對齊後端 POST blocking/preview、GET blocking/latest、GET blocking/latest/video）。
 *  放在 src/api/：導演台目錄守衛禁止功能目錄內出現寫入呼叫。 */
import { createJsonRequester, requestResponse } from './client'
import { parseBlockingMeta, type BlockingPreviewMeta, type BlockingSpec } from '../lib/blockingSpec'

const request = createJsonRequester()

export class BlockingApiError extends Error {}

const base = (projectId: number) => `/api/projects/${encodeURIComponent(String(projectId))}/blocking`

export async function requestBlockingPreview(projectId: number, spec: BlockingSpec): Promise<BlockingPreviewMeta> {
  const parsed = parseBlockingMeta(
    await request<unknown>(`${base(projectId)}/preview`, { method: 'POST', body: JSON.stringify({ spec }) }),
  )
  if (!parsed) throw new BlockingApiError('BLOCKING_RESPONSE_UNRECOGNIZED')
  return parsed
}

/** 尚無預覽（404）回 null；其他錯誤照常拋出。 */
export async function fetchLatestBlocking(projectId: number): Promise<BlockingPreviewMeta | null> {
  try {
    const parsed = parseBlockingMeta(await request<unknown>(`${base(projectId)}/latest`))
    if (!parsed) throw new BlockingApiError('BLOCKING_RESPONSE_UNRECOGNIZED')
    return parsed
  } catch (cause) {
    if (cause && typeof cause === 'object' && 'status' in cause && (cause as { status?: number }).status === 404) return null
    throw cause
  }
}

/** 影片需帶登入態：以授權請求取 blob 後轉物件網址（呼叫方負責 revokeObjectURL）。 */
export async function fetchBlockingVideoUrl(projectId: number): Promise<string> {
  const res = await requestResponse(`${base(projectId)}/latest/video`)
  return URL.createObjectURL(await res.blob())
}
