/** 導演台工作流後端層（/api/director-workflow）。放 src/api/：功能目錄禁止直接寫入呼叫。 */
import { createJsonRequester, requestResponse } from './client'
import type { RenderRequest } from '../lib/directorV4'
import { withoutNewFields, type DirectorPlanRequest } from '../lib/directorWorkflow'
import { withoutV7Fields } from '../lib/directorV7'
import type { SceneGenBody } from '../lib/directorV10'

const is422 = (cause: unknown) => (cause as { status?: number })?.status === 422
/** W4161：依序送「完整 → 拿掉鏡位情緒 → 再拿掉舊後端不認得的欄位」，只有 422 才往下降級。 */
async function withFallback<T>(payloads: unknown[], send: (p: unknown) => Promise<T>): Promise<T> {
  let last: unknown
  for (const p of payloads) {
    try { return await send(p) } catch (cause) { if (!is422(cause)) throw cause; last = cause }
  }
  throw last
}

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
  // 舊後端不認得 shot_size／emotions 或 no_subtitles／audio_mode／loras（422）：逐段拿掉重試，其餘錯誤照常拋出。
  const variants = body.shots.some((shot) => shot.loras?.length)
    ? [body, withoutV7Fields(body)] : [body, withoutV7Fields(body), withoutNewFields(body)]
  return withFallback(variants, (p) => send(p as DirectorPlanRequest))
}

import { parseDirectorStatus, type DirectorStatus } from '../lib/directorWorkflow'

/** 逐鏡成果與組裝狀態（後端依實際檔案回報）。 */
export async function fetchDirectorStatus(projectId: number): Promise<DirectorStatus | null> {
  return parseDirectorStatus(await request<unknown>(`/api/director-workflow/status/${encodeURIComponent(String(projectId))}`))
}

/** 依 shot_no 串接成片，並依模式（短劇 bed／MV lead）混入配樂；musicUrl 需為 /static/ 位址。
 * W4221：422 時只拿掉後端不收的 no_subtitles，audio_mode 與 audio_offset_ms 完整保留（T5 微調偏移真正生效）。
 * W4237：MV 卡點組裝附 shot_durations；舊後端不支援時平滑降級回 MV 原行為。
 * W4241：MV 首送不含 no_subtitles，遇 422 不原樣重送——僅當錯誤明確指出不支援
 * music_only／shot_durations／extra_forbidden 時才降級回 lead（degraded:true 供 UI 提示）；
 * 真實資料錯誤（缺片 409／非法參數 422 值錯／其他）直接拋出不吞掉。 */
export async function assembleDirector(body: { project_id: number; mode: string; expected_shots: number[]; music_url?: string; audio_mode?: string; no_subtitles?: boolean; audio_offset_ms?: number; shot_durations?: number[] }): Promise<{ music: 'bed' | 'lead'; url: string | null; degraded?: boolean }> {
  const send = (payload: typeof body) => request<{ music: 'bed' | 'lead'; url: string | null }>('/api/director-workflow/assemble', { method: 'POST', body: JSON.stringify(payload) })
  // W4241：僅錯誤明確指出舊後端不支援 music_only／shot_durations／多余欄位（extra_forbidden）時才降級。
  const isUnsupportedMusicLock = (cause: unknown): boolean => {
    const detail = (cause as { detail?: unknown })?.detail
    const text = typeof detail === 'string' ? detail : JSON.stringify(detail ?? (cause as { message?: string })?.message ?? '')
    return /extra_forbidden|music_only/i.test(text)
  }
  const degrade = async (cause: unknown, payload: typeof body) => {
    if ((cause as { status?: number })?.status === 422 && payload.shot_durations !== undefined && isUnsupportedMusicLock(cause)) {
      const { shot_durations: _sd, ...rest } = payload
      void _sd
      const result = await send({ ...rest, audio_mode: 'lead' })
      return { ...result, degraded: true }
    }
    throw cause
  }
  try {
    return await send(body)
  } catch (cause) {
    if ((cause as { status?: number })?.status !== 422) throw cause
    // W4221：短劇首送含 no_subtitles（舊後端不收）——拿掉它重送一次；仍 422 才進入降級檢查。
    if (body.no_subtitles !== undefined) {
      const { no_subtitles: _n, ...rest } = body
      void _n
      try {
        return await send(rest)
      } catch (cause2) {
        if ((cause2 as { status?: number })?.status === 422) return degrade(cause2, rest)
        throw cause2
      }
    }
    // W4241：MV 首送不含 no_subtitles——不原樣重送；僅錯誤明確指出不支援時降級。
    return degrade(cause, body)
  }
}

/** W4237 MV V2：拍點自動切鏡（後端依 BPM 與密度切出對齊小節拍點的分鏡清單）。 */
export type MvAutoShotsResult = {
  duration_s: number
  bpm: number
  bpm_source: string
  sections: { intro_s: number; verse_s: number; chorus_s: number; outro_s: number }
  shots: { shot_no: number; start_s: number; end_s: number; duration_s: number; section: string; energy: string; shot_type: 'singing' | 'broll'; prompt_hint: string }[]
}

export function mvAutoShots(body: { audio_url: string; bpm_hint?: number; density?: 'slow' | 'normal' | 'fast'; max_shots?: number }): Promise<MvAutoShotsResult> {
  return request<MvAutoShotsResult>('/api/director-workflow/mv-auto-shots', { method: 'POST', body: JSON.stringify(body) })
}

/** W4237 MV V2：歌手對唱——把該段原曲精準切片成 24kHz 單聲道 WAV（入該鏡音訊 1 做原曲對嘴）。 */
export function mvSliceVocal(projectId: number, body: { audio_url: string; shot_no: number; start_s: number; end_s: number }): Promise<{ url: string; shot_no: number; duration_s: number }> {
  return request<{ url: string; shot_no: number; duration_s: number }>(`/api/director-workflow/mv-slice-vocal/${encodeURIComponent(String(projectId))}`, { method: 'POST', body: JSON.stringify(body) })
}

/** 局部重繪（會用 GPU，必須 confirm_gpu=true；前端尚未提供遮罩繪製介面）。 */
export function inpaintShot(body: { project_id: number; canvas: string; mask: string; prompt: string; denoise: number; facefix?: boolean; confirm_gpu: boolean }): Promise<{ url: string }> {
  return request('/api/director-workflow/inpaint', { method: 'POST', body: JSON.stringify(body) })
}

/** W4201：真實導演台單鏡對嘴精修；後端驗 confirm_gpu=true，未裝 runner 回 503 中文提示（不假裝成功）。 */
export function lipsyncShot(projectId: number, shotNo: number): Promise<{ url?: string; shot_no?: number }> {
  return request(`/api/director-workflow/lipsync-shot/${encodeURIComponent(String(projectId))}`,
    { method: 'POST', body: JSON.stringify({ shot_no: shotNo, confirm_gpu: true }) })
}

/** 單鏡（或多鏡）送 tela 出片；後端強制 confirm_gpu=true。 */
export async function renderDirectorShots(body: RenderRequest): Promise<unknown> {
  const send = (payload: unknown) => request('/api/director-workflow/render', { method: 'POST', body: JSON.stringify(payload) })
  // 422 降級：先拿掉鏡位與情緒（prompt 已含），再拿掉 loras；prompt 與 seed 一律保留。
  const noLoras = { ...withoutV7Fields(body), shots: withoutV7Fields(body).shots.map(({ loras: _l, ...s }) => { void _l; return s }) }
  const variants = body.shots.some((shot) => shot.loras?.length)
    ? [body, withoutV7Fields(body)] : [body, withoutV7Fields(body), noLoras]
  return withFallback(variants, send)
}

/** 試聽：回傳音訊 blob；後端沒有此端點時拋錯，由呼叫端降級。 */
export async function fetchTtsPreview(text: string, voice: string, ttsEngine?: string | null): Promise<Blob> {
  // W4179：帶上模型頁選定的 TTS 引擎；舊後端（extra=forbid → 422）拿掉 tts_engine 重試。
  const send = (p: unknown) => requestResponse('/api/director-workflow/tts-preview', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(p) })
  const res = await withFallback(ttsEngine ? [{ text, voice, tts_engine: ttsEngine }, { text, voice }] : [{ text, voice }], send)
  const blob = await res.blob()
  if (!blob.size) throw new Error('empty tts preview')
  return blob
}

/** 獨立台詞合成：回傳 /static/ 音檔位址；後端沒有此端點或失敗時拋錯，由呼叫端降級本機占位。 */
export async function createDialogueAudio(projectId: number, body: { shot_no: number; role_slot: number; text: string; voice: string; emotion?: string; tts_engine?: string }): Promise<string> {
  const send = (p: unknown) => request<{ url?: string }>(`/api/director-workflow/dialogue-audio/${encodeURIComponent(String(projectId))}`, { method: 'POST', body: JSON.stringify(p) })
  const { tts_engine: engine, ...noEngine } = body
  const { emotion: _e, ...plain } = noEngine
  void _e
  // 依序降級（只有 422 才往下）：完整 → 拿掉 tts_engine（W4179）→ 再拿掉 emotion。
  const chain = [...(engine ? [body] : []), ...(noEngine.emotion ? [noEngine] : []), plain]
  const result = await withFallback(chain, send)
  if (typeof result.url !== 'string' || !result.url.startsWith('/static/')) throw new Error('dialogue audio url missing')
  return result.url
}

/** W4179：讀取整份導演台工作台快照；後端沒有此端點或失敗回 null（呼叫端維持現狀）。 */
export async function fetchDirectorWorkspace(projectId: number): Promise<unknown | null> {
  try { return await request<unknown>(`/api/director-workflow/workspace/${encodeURIComponent(String(projectId))}`) } catch { return null }
}

/** W4179：存回整份工作台快照（失敗拋錯，由呼叫端顯示「儲存失敗」）。 */
export function saveDirectorWorkspace(projectId: number, snapshot: unknown): Promise<unknown> {
  return request<unknown>(`/api/director-workflow/workspace/${encodeURIComponent(String(projectId))}`, { method: 'PUT', body: JSON.stringify({ workspace: snapshot }) })
}

/** W4157：可用 LoRA 清單（後端沒有此端點時拋錯，呼叫端顯示友善提示）。 */
export function fetchDirectorLoras(): Promise<unknown> {
  return request<unknown>('/api/director-workflow/loras')
}

/** W4170：AI 生成角色三視圖（2304×1536 全身三視圖＋1024×1024 頭肩鎖臉，使用 GPU，須 confirm_gpu）。 */
export function generateDirectorCharacter(projectId: number, body: { role_slot: number; name: string; description: string; confirm_gpu: true; ref_image_url?: string }): Promise<unknown> {
  return request<unknown>(`/api/director-workflow/generate-character/${encodeURIComponent(String(projectId))}`, { method: 'POST', body: JSON.stringify(body) })
}

/** W4176：生成場景定稿無人空景（主景／反打角＋光影；有 ref_image_url＝圖生圖），使用 GPU，須 confirm_gpu。 */
export function generateDirectorScene(projectId: number, body: SceneGenBody): Promise<unknown> {
  return request<unknown>(`/api/director-workflow/generate-scene/${encodeURIComponent(String(projectId))}`, { method: 'POST', body: JSON.stringify(body) })
}

/** W4157：本機 Strata 一鍵生稿，回傳結構化 shots（畫面、台詞、鏡位）。 */
export function generateDirectorScript(body: { idea: string; mode: string; shot_count: number; characters: string[]; text_base_url?: string; text_model?: string }): Promise<unknown> {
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

/** W4191：該 TTS 引擎支援的聲線（後端 W4190）。回原始 JSON，由 parseVoiceList 驗格式。 */
export function fetchTtsVoices(engine: string, signal?: AbortSignal): Promise<unknown> {
  return request(`/api/director-workflow/tts-voices?engine=${encodeURIComponent(engine)}`, { signal })
}


export type ProjectLoras = Partial<Pick<import('../lib/directorV6').DirectorSettings, 'imageLoras' | 'videoLoras' | 'textModel' | 'aspectRatio' | 'resolution'>>

export async function fetchProjectLoras(projectId: number): Promise<ProjectLoras | null> {
  const result = await request<{ settings: ProjectLoras | null }>(`/api/director-workflow/lora-settings/${projectId}`)
  return result.settings
}

export function saveProjectLoras(projectId: number, settings: ProjectLoras): Promise<unknown> {
  return request(`/api/director-workflow/lora-settings/${projectId}`, { method: 'PUT', body: JSON.stringify(settings) })
}
