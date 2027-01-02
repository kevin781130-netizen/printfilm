/**
 * W4184 導演台 V12：極簡吸收 5 項後端能力＋外部影片 API 預留（僅本機）。純函式。
 * 後端契約見 backend/app/api/director_absorb.py。
 */
import type { DirectorPlanRequest } from './directorWorkflow.ts'
import { MEDIA_LIMITS, countMedia, type MediaItem } from './shotMedia.ts'
import { MAX_CAST, type CastSlot } from './castSlots.ts'

const isStatic = (u: unknown): u is string => typeof u === 'string' && u.startsWith('/static/')
const obj = (v: unknown): Record<string, unknown> | null => (v && typeof v === 'object' && !Array.isArray(v) ? (v as Record<string, unknown>) : null)
const num = (v: unknown): number | null => (typeof v === 'number' && Number.isFinite(v) && v >= 0 ? v : null)

// ── 1. MV 自動偵測節拍 ──
export const MV_SECTIONS = ['前奏', '主歌', '副歌', '尾奏'] as const
export type MvSection = (typeof MV_SECTIONS)[number]
export type MvAnalysis = { bpm: number; sections: Partial<Record<MvSection, number>> }
const SECTION_KEYS: Record<MvSection, string> = { 前奏: 'intro_s', 主歌: 'verse_s', 副歌: 'chorus_s', 尾奏: 'outro_s' }

export function parseMvAnalysis(raw: unknown): MvAnalysis | null {
  const r = obj(raw)
  const bpm = r && typeof r.bpm === 'number' ? Math.round(r.bpm) : NaN
  if (!r || !(bpm >= 30 && bpm <= 300)) return null
  const sections: MvAnalysis['sections'] = {}
  for (const s of MV_SECTIONS) { const v = num(r[SECTION_KEYS[s]]); if (v !== null) sections[s] = v }
  return { bpm, sections }
}
export const mvNote = (a: MvAnalysis) => `已偵測 ${a.bpm} BPM · ${Object.keys(a.sections).length} 段`

// ── 2. 長劇背景批次出片 ──
export const BATCH_POLL_MS = 2000
export type BatchJob = { job_id: string; status: 'queued' | 'running' | 'done' | 'failed' | 'cancelled'; total: number; completed: number; current_shot: number | null; results: { shot_no: number; url: string }[]; error: string | null; errorCode: string | null; cancelRequested: boolean }

/** batch-render 本體＝PlanIn：plan 去掉 audio_mode（後端 extra=forbid）＋confirm_gpu。 */
export function buildBatchRenderBody(req: DirectorPlanRequest | null): (Omit<DirectorPlanRequest, 'audio_mode'> & { confirm_gpu: true }) | null {
  if (!req) return null
  const { audio_mode: _a, ...rest } = req
  void _a
  return { ...rest, confirm_gpu: true }
}

export function parseBatchJob(raw: unknown): BatchJob | null {
  const r = obj(raw)
  if (!r || typeof r.job_id !== 'string' || !['queued', 'running', 'done', 'failed', 'cancelled'].includes(r.status as string)) return null
  const results = (Array.isArray(r.results) ? r.results : []).map(obj)
    .filter((x): x is Record<string, unknown> => !!x && Number.isInteger(x.shot_no) && isStatic(x.url))
    .map((x) => ({ shot_no: x.shot_no as number, url: x.url as string }))
  return {
    job_id: r.job_id, status: r.status as BatchJob['status'], total: num(r.total) ?? 0, completed: num(r.completed) ?? 0,
    current_shot: Number.isInteger(r.current_shot) ? (r.current_shot as number) : null, results, error: typeof r.error === 'string' ? r.error : null,
    errorCode: typeof r.error_code === 'string' ? r.error_code : null, cancelRequested: r.cancel_requested === true,
  }
}
export const isBatchFinal = (j: Pick<BatchJob, 'status'>) => j.status === 'done' || j.status === 'failed' || j.status === 'cancelled'
export function batchNote(j: BatchJob): string {
  if (j.status === 'done') return `批次出片完成 ${j.completed}/${j.total} 鏡`
  if (j.status === 'cancelled') return `批次已取消（已完成 ${j.completed}/${j.total} 鏡，已出成品保留）`
  if (j.status === 'failed' && j.errorCode === 'engine_unavailable') return `生成引擎無法連線，批次已停止（已完成 ${j.completed}/${j.total} 鏡）；請確認本機 tela 引擎已啟動後再重試。`
  if (j.status === 'running' && j.cancelRequested) return `批次取消中…（已完成 ${j.completed}/${j.total} 鏡，目前這鏡結束或中止後停止）`
  if (j.status === 'failed') return `批次出片失敗（已完成 ${j.completed}/${j.total} 鏡${j.error ? `：${j.error}` : ''}）`
  return `批次出片 ${j.completed}/${j.total} 鏡…`
}
/** 每完成一鏡即回填該鏡成片預覽（以鏡號對應）。 */
export function applyBatchResults<T extends { shot_no: number; videoUrl?: string | null }>(shots: readonly T[], results: readonly { shot_no: number; url: string }[]): T[] {
  const urls = new Map(results.map((r) => [r.shot_no, r.url]))
  return shots.map((s) => (urls.has(s.shot_no) && s.videoUrl !== urls.get(s.shot_no) ? { ...s, videoUrl: urls.get(s.shot_no)! } : s))
}

// ── 3. 跨專案演員庫 ──
export type Actor = { id: string; name: string; voice: string; head_url: string; sheet_url: string }
export function parseActors(raw: unknown): Actor[] {
  return (Array.isArray(raw) ? raw : []).map(obj)
    .filter((a): a is Record<string, unknown> => !!a && typeof a.id === 'string' && typeof a.name === 'string' && isStatic(a.head_url) && isStatic(a.sheet_url))
    .map((a) => ({ id: a.id as string, name: a.name as string, voice: typeof a.voice === 'string' ? a.voice : '', head_url: a.head_url as string, sheet_url: a.sheet_url as string }))
}
/** 角色卡 → 演員庫本體：需名稱＋頭肩＋三視圖皆為 /static（後端會驗檔）；沒選聲線用該角色預設。 */
export function actorBodyFromCast(c: CastSlot, fallbackVoice: string): Omit<Actor, 'id'> | null {
  if (!c.name.trim() || !isStatic(c.head) || !isStatic(c.sheet)) return null
  return { name: c.name.trim(), voice: c.voice || fallbackVoice, head_url: c.head, sheet_url: c.sheet }
}
/** 一鍵帶入演員到角色槽 1/2/3：不足自動補槽；同步頭肩、三視圖、聲線與名稱並啟用。 */
export function applyActorToCast(cur: readonly CastSlot[], a: Actor, slot: number): CastSlot[] {
  const n = Math.min(Math.max(1, Math.floor(slot)), MAX_CAST)
  const out = [...cur]
  for (let i = out.length + 1; i <= n; i++) out.push({ id: `cast-${i}`, name: `角色 ${i}`, head: '', sheet: '', enabled: true })
  out[n - 1] = { ...out[n - 1], name: a.name, head: a.head_url, sheet: a.sheet_url, enabled: true, ...(a.voice ? { voice: a.voice } : {}) }
  return out
}

// ── 4. 無字幕母帶交接包 ──
export type ExportMaster = { master: string; handoff: string; shots: number; endFrame?: string }
export function parseExportMaster(raw: unknown): ExportMaster | null {
  const r = obj(raw)
  if (!r || !isStatic(r.master_video_url) || !isStatic(r.handoff_url)) return null
  // W4217：後端 export_master 回傳 end_frame_url（下集首幀 PNG）時一併解析；無該欄位時向後相容。
  return { master: r.master_video_url, handoff: r.handoff_url, shots: num(r.shot_count) ?? 0,
    ...(isStatic(r.end_frame_url) ? { endFrame: r.end_frame_url as string } : {}) }
}
const EXPORT_REASONS: [RegExp, string][] = [
  [/Assembled video is required/i, '尚無成片，請先按「組裝成片」再匯出母帶。'],
  [/requests subtitles/i, '目前選了有字幕，請切回「無字幕」重新組裝乾淨母帶後再匯出。'],
  [/Assemble the current shots/i, '鏡頭已更新，請重新組裝成片後再匯出。'],
  [/subtitle stream/i, '成片內含字幕軌，請切回「無字幕」重新組裝後再匯出。'],
  [/duration does not match/i, '成片長度與目前鏡頭不符，請重新組裝成片後再匯出。'],
]
export function exportErrorText(err: unknown): string {
  const msg = err instanceof Error ? err.message : String(err ?? '')
  const hit = EXPORT_REASONS.find(([re]) => re.test(msg))
  return hit ? hit[1] : `匯出失敗：${msg || '請稍後再試'}`
}

// ── 5. 3D 白模帶入影片 1 ──
export type BlockingClip = { name: string; url: string }
export function parseBlockingClips(raw: unknown): BlockingClip[] {
  return (Array.isArray(raw) ? raw : []).map(obj)
    .filter((c): c is Record<string, unknown> => !!c && isStatic(c.url))
    .map((c) => ({ name: typeof c.name === 'string' && c.name ? c.name : (c.url as string).split('/').pop()!, url: c.url as string }))
}
/** 白模放進影片 1（最前）：同一支不重複；影片滿 3 支時取代原影片 1；超過總數 12 回 ok=false。 */
export function placeBlockingClip(items: readonly MediaItem[], clip: BlockingClip): { ok: boolean; items: MediaItem[]; reason?: string } {
  const rest = items.filter((it) => !(it.kind === 'video' && it.url === clip.url))
  let videos = rest.filter((it) => it.kind === 'video')
  if (videos.length >= MEDIA_LIMITS.video) videos = videos.slice(1)
  const others = rest.filter((it) => it.kind !== 'video')
  const item: MediaItem = { id: `blocking-${clip.url}`, kind: 'video', url: clip.url, origin: 'manual', label: clip.name.slice(0, 10) }
  const next = [...others, item, ...videos]
  if (countMedia(next).total > MEDIA_LIMITS.total) return { ok: false, items: [...items], reason: '素材已達 12 格上限，請先移除一項再帶入白模。' }
  return { ok: true, items: next }
}

// ── 6. 外部影片 API 預留（只存本機 localStorage，絕不送後端）──
export const EXT_API_KEY = 'pf-director-ext-video-api'
export type ExtApi = { enabled: boolean; provider: string; baseUrl: string; apiKey: string }
export const EXT_API_DEFAULT: ExtApi = { enabled: false, provider: '', baseUrl: '', apiKey: '' }
type Store = Pick<Storage, 'getItem' | 'setItem'> | null | undefined
export function loadExtApi(st: Store): ExtApi {
  try {
    const r = obj(JSON.parse(st?.getItem(EXT_API_KEY) ?? 'null'))
    if (!r) return { ...EXT_API_DEFAULT }
    const s = (v: unknown) => (typeof v === 'string' ? v : '')
    return { enabled: r.enabled === true, provider: s(r.provider), baseUrl: s(r.baseUrl), apiKey: s(r.apiKey) }
  } catch { return { ...EXT_API_DEFAULT } }
}
export function saveExtApi(st: Store, v: ExtApi): void {
  try { st?.setItem(EXT_API_KEY, JSON.stringify({ enabled: v.enabled, provider: v.provider, baseUrl: v.baseUrl, apiKey: v.apiKey })) } catch { /* 無 localStorage：只在本次生效 */ }
}
