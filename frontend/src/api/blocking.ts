/** 白模預演 REST 層（對齊後端 POST blocking/preview、GET blocking/latest、GET blocking/latest/video）。
 *  放在 src/api/：導演台目錄守衛禁止功能目錄內出現寫入呼叫。 */
import { createJsonRequester, requestResponse } from './client'
import { parseBlockingMeta, specsEqual, type BlockingPreviewMeta, type BlockingSpec } from '../lib/blockingSpec'

const request = createJsonRequester()

export async function importSceneGlb(projectId: number, file: File) {
  const body = new FormData()
  body.append('file', file)
  body.append('asset_id', `glb-${crypto.randomUUID()}`)
  body.append('project_id', String(projectId))
  return request<{ ok: boolean; validation?: { sha256: string; size_bytes: number } }>(
    '/api/scene3d/import', { method: 'POST', body },
  )
}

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
    const parsed = parseBlockingMeta(await request<unknown>(`${base(projectId)}/latest`, { cache: 'no-store' }))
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

export type BlockingStage = {
  shot_id: string; shot_no: number; start_frame: number; end_frame: number
  shot_size: string; lens_mm: number; characters: string[]; focus: string | null
}

export async function requestShotBlockingSpec(projectId: number, shotId: string) {
  return request<{ spec: BlockingSpec; stages: BlockingStage[] }>(
    `${base(projectId)}/from-shots`, { method: 'POST', body: JSON.stringify({ shot_ids: [shotId], preview: false }) },
  )
}

export async function requestShotBlockingPreview(projectId: number, shotIds: string[]) {
  const result = await request<{ spec?: BlockingSpec; stages?: BlockingStage[]; preview?: unknown }>(
    `${base(projectId)}/from-shots`, { method: 'POST', body: JSON.stringify({ shot_ids: shotIds, preview: true }) },
  )
  const meta = parseBlockingMeta(result?.preview)
  const stages = result?.stages
  // The renderer adds validated defaults (resolution and props) to the raw spec.
  const submittedSpec = result?.spec
  const renderedSpec = meta && submittedSpec && Object.fromEntries(
    Object.keys(submittedSpec).map((key) => [key, meta.spec[key]]),
  )
  if (!meta || !submittedSpec?.camera || !submittedSpec?.characters || !Number.isFinite(meta.duration_sec) || meta.duration_sec <= 0 ||
      !Number.isInteger(meta.frame_count) || meta.frame_count <= 0 ||
      !specsEqual(renderedSpec, submittedSpec) || !Array.isArray(stages) || !stages.length ||
      stages.length !== shotIds.length ||
      stages.some((stage, index) => !stage || stage.shot_id !== shotIds[index] ||
        !Number.isInteger(stage.shot_no) || stage.shot_no < 1 ||
        stage.start_frame !== (index ? stages[index - 1].end_frame + 1 : 0) ||
        !Number.isInteger(stage.end_frame) || stage.end_frame < stage.start_frame ||
        typeof stage.shot_size !== 'string' || !Number.isFinite(stage.lens_mm) || stage.lens_mm <= 0 ||
        !Array.isArray(stage.characters) || stage.characters.some((id) => typeof id !== 'string') ||
        (stage.focus !== null && typeof stage.focus !== 'string')) ||
      stages.at(-1)?.end_frame !== meta.frame_count - 1) {
    throw new BlockingApiError('BLOCKING_RESPONSE_UNRECOGNIZED')
  }

  const assertLatest = async () => {
    const latest = await fetchLatestBlocking(projectId)
    if (!latest || !specsEqual(meta, latest)) throw new BlockingApiError('BLOCKING_PREVIEW_REPLACED')
  }
  await assertLatest()
  const response = await requestResponse(`${base(projectId)}/latest/video`, { cache: 'no-store' })
  const blob = await response.blob()
  if (!blob.size || blob.type !== 'video/mp4') throw new BlockingApiError('BLOCKING_VIDEO_EMPTY_OR_INVALID')
  await assertLatest()
  return { meta, stages, blob }
}
