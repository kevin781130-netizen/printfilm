/** W4184：導演台 V12 吸收的 5 項後端能力（/api/director-workflow/*，見 backend/app/api/director_absorb.py）。 */
import { createJsonRequester } from './client'
import { parseActors, parseBatchJob, parseBlockingClips, parseExportMaster, parseMvAnalysis, type Actor, type BatchJob, type BlockingClip, type ExportMaster, type MvAnalysis } from '../lib/directorV12'
import { dramaApi, type MediaLibraryItem } from './drama'
import type { MediaKind } from '../lib/shotMedia'

const request = createJsonRequester()
const pid = (n: number) => encodeURIComponent(String(n))
const shape = () => new Error('後端回應格式不符')

/** W4219 漫劇 P4：既有資產目錄（唯讀 GET /api/drama/library-assets）；僅點擊「既有素材」時才打。 */
export async function fetchDirectorLibraryAssets(): Promise<MediaLibraryItem[]> {
  const page = await dramaApi.listLibraryAssets({ type: 'all', page: 1, pageSize: 12 })
  return Array.isArray(page.items) ? page.items : []
}

const VIDEO_URL_EXT = /\.(mp4|mov|webm)$/i
const AUDIO_URL_EXT = /\.(wav|mp3|m4a|ogg)$/i
const IMAGE_URL_EXT = /\.(png|jpe?g|webp|gif|bmp)$/i

/** W4223 漫劇 P4 修正＋W4227：依真實 URL 副檔名分類既有素材——影片列只收 .mp4/.mov/.webm、音訊列只收 .wav/.mp3/.m4a/.ogg；
 *  只有 PNG 封面、沒有影片 URL 的草稿，封面只當圖片候選，絕不塞進 video_refs。
 *  W4227：僅取 URL 路徑部分（去除 ?query／#hash）判斷副檔名——杜絕 cover.png?name=clip.mp4 與 cover.png#sample.mp3
 *  誤判成影片／音訊；回傳的本機媒體 URL 一律用純路徑，確保後端 resolve_static_ref 100% 可解析（不會因 ?t=1 被拒收）。
 *  無任何可用位址回 null。 */
export function libraryAssetMedia(asset: Pick<MediaLibraryItem, 'url' | 'cover'>): { kind: MediaKind; url: string } | null {
  const url = (typeof asset.url === 'string' ? asset.url.trim() : '').split(/[?#]/)[0]
  const cover = (typeof asset.cover === 'string' ? asset.cover.trim() : '').split(/[?#]/)[0]
  if (url && VIDEO_URL_EXT.test(url)) return { kind: 'video', url }
  if (url && AUDIO_URL_EXT.test(url)) return { kind: 'audio', url }
  if (cover) return { kind: 'image', url: cover }
  if (url && IMAGE_URL_EXT.test(url)) return { kind: 'image', url }
  return null
}

export async function analyzeMvAudio(audioUrl: string, bpmHint?: number): Promise<MvAnalysis> {
  const body = { audio_url: audioUrl, ...(bpmHint && bpmHint >= 30 && bpmHint <= 300 ? { bpm_hint: bpmHint } : {}) }
  const r = parseMvAnalysis(await request<unknown>('/api/director-workflow/mv-analyze', { method: 'POST', body: JSON.stringify(body) }))
  if (!r) throw shape()
  return r
}

export async function startBatchRender(projectId: number, body: unknown): Promise<BatchJob> {
  const r = parseBatchJob(await request<unknown>(`/api/director-workflow/batch-render/${pid(projectId)}`, { method: 'POST', body: JSON.stringify(body) }))
  if (!r) throw shape()
  return r
}
/** W4453：取消批次（排隊中立即取消；進行中中止引擎、保留已完成鏡頭）。已結束的批次原樣回傳。 */
export async function cancelBatchRender(jobId: string): Promise<BatchJob> {
  const r = parseBatchJob(await request<unknown>(`/api/director-workflow/batch-cancel/${encodeURIComponent(jobId)}`, { method: 'POST' }))
  if (!r) throw shape()
  return r
}
export async function fetchBatchStatus(jobId: string): Promise<BatchJob> {
  const r = parseBatchJob(await request<unknown>(`/api/director-workflow/batch-status/${encodeURIComponent(jobId)}`))
  if (!r) throw shape()
  return r
}

export async function listActors(): Promise<Actor[]> {
  return parseActors(await request<unknown>('/api/director-workflow/actor-library'))
}
export async function saveActor(body: Omit<Actor, 'id'>): Promise<Actor> {
  const [a] = parseActors([await request<unknown>('/api/director-workflow/actor-library', { method: 'POST', body: JSON.stringify(body) })])
  if (!a) throw shape()
  return a
}
export async function deleteActor(id: string): Promise<void> {
  await request<unknown>(`/api/director-workflow/actor-library/${encodeURIComponent(id)}`, { method: 'DELETE' })
}

export async function exportMaster(projectId: number): Promise<ExportMaster> {
  const r = parseExportMaster(await request<unknown>(`/api/director-workflow/export-master/${pid(projectId)}`, { method: 'POST' }))
  if (!r) throw shape()
  return r
}

export async function fetchBlockingClips(projectId: number, shotNo?: number): Promise<BlockingClip[]> {
  const query = shotNo == null ? '' : `?shot_no=${encodeURIComponent(String(shotNo))}`
  return parseBlockingClips(await request<unknown>(`/api/director-workflow/blocking-clips/${pid(projectId)}${query}`))
}


export async function openDirectorOutputFolder(projectId: number): Promise<{ ok: boolean; path: string }> {
  return request<{ ok: boolean; path: string }>(
    `/api/director-workflow/open-output-folder/${pid(projectId)}`,
    { method: 'POST' },
  )
}
