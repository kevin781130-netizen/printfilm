/** W4184：導演台 V12 吸收的 5 項後端能力（/api/director-workflow/*，見 backend/app/api/director_absorb.py）。 */
import { createJsonRequester } from './client'
import { parseActors, parseBatchJob, parseBlockingClips, parseExportMaster, parseMvAnalysis, type Actor, type BatchJob, type BlockingClip, type ExportMaster, type MvAnalysis } from '../lib/directorV12'
import { dramaApi, type MediaLibraryItem } from './drama'

const request = createJsonRequester()
const pid = (n: number) => encodeURIComponent(String(n))
const shape = () => new Error('後端回應格式不符')

/** W4219 漫劇 P4：既有資產目錄（唯讀 GET /api/drama/library-assets）；僅點擊「既有素材」時才打。 */
export async function fetchDirectorLibraryAssets(): Promise<MediaLibraryItem[]> {
  const page = await dramaApi.listLibraryAssets({ type: 'all', page: 1, pageSize: 12 })
  return Array.isArray(page.items) ? page.items : []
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

export async function fetchBlockingClips(projectId: number): Promise<BlockingClip[]> {
  return parseBlockingClips(await request<unknown>(`/api/director-workflow/blocking-clips/${pid(projectId)}`))
}


export async function openDirectorOutputFolder(projectId: number): Promise<{ ok: boolean; path: string }> {
  return request<{ ok: boolean; path: string }>(
    `/api/director-workflow/open-output-folder/${pid(projectId)}`,
    { method: 'POST' },
  )
}
