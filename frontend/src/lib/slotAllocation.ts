/**
 * H3-4：9/3/3 參考槽位分配結果的前端契約（唯讀顯示；須與 backend slot_allocator.py 一致）。
 * 「9/3/3」＝ 參考圖 ≤9／參考影片 ≤3／獨立音訊 ≤3（視覺混合計 12、參考素材計 15、輸入鍵上限 18），不是時間槽。
 * 解析 fail-closed：形狀不符或計數與上限矛盾一律視為 invalid，不顯示半成品。
 */

export const SLOT_LIMITS = { pictures: 9, videos: 3, audios: 3, visual: 12, reference: 15, input_keys: 18 } as const
const KINDS = ['picture', 'video', 'audio'] as const
const ROLES: Record<(typeof KINDS)[number], readonly string[]> = {
  picture: ['face_lock', 'first_frame', 'scene_anchor', 'scene_angle', 'turnaround', 'costume', 'prop', 'style'],
  video: ['motion_demo', 'camera_move', 'tail_bridge'],
  audio: ['voice', 'rhythm', 'ambient'],
}
export const SLOT_ROLE_LABELS: Record<string, string> = {
  face_lock: '鎖臉', first_frame: '首幀錨', scene_anchor: '場景錨', scene_angle: '場景次要角度', turnaround: '三視圖', costume: '服裝',
  prop: '道具', style: '風格', motion_demo: '動作示範', camera_move: '運鏡', tail_bridge: '尾段銜接', voice: '語音', rhythm: '節奏', ambient: '環境音',
}

export type SlotItem = { kind: 'picture' | 'video' | 'audio'; role: string; ref: string; primary: boolean }
export type SlotDecision = { ref: string; kind: string; role: string; reason: 'SLOT_DEGRADED_OVER_LIMIT' }
export type SlotAllocation = {
  pictures: SlotItem[]; videos: SlotItem[]; audios: SlotItem[]
  counts: { pictures: number; videos: number; audios: number; visual: number; reference: number }
  decision_log: SlotDecision[]
}
export type SlotView =
  | { status: 'not_built' | 'invalid'; allocation: null }
  | { status: 'ready' | 'degraded'; allocation: SlotAllocation }

function itemsOf(raw: unknown, kind: SlotItem['kind'], max: number): SlotItem[] | null {
  if (!Array.isArray(raw) || raw.length > max) return null
  const out: SlotItem[] = []
  for (const r of raw) {
    if (!r || typeof r !== 'object') return null
    const o = r as Record<string, unknown>
    if (o.kind !== kind || typeof o.role !== 'string' || !ROLES[kind].includes(o.role) || typeof o.ref !== 'string' || o.ref === '' ||
        typeof o.primary !== 'boolean' || (o.primary && o.role !== 'face_lock')) return null
    out.push({ kind, role: o.role, ref: o.ref, primary: o.primary })
  }
  return out
}

/** 解析後端 reference_slots／GET slots 視圖；缺少＝not_built，損壞或自相矛盾＝invalid。 */
export function parseSlotView(raw: unknown): SlotView {
  if (!raw || typeof raw !== 'object') return { status: 'not_built', allocation: null }
  const r = raw as { status?: unknown; allocation?: unknown }
  if (r.status === 'not_built') return { status: 'not_built', allocation: null }
  if ((r.status !== 'ready' && r.status !== 'degraded') || !r.allocation || typeof r.allocation !== 'object') return { status: 'invalid', allocation: null }
  const a = r.allocation as Record<string, unknown>
  const pictures = itemsOf(a.pictures, 'picture', SLOT_LIMITS.pictures)
  const videos = itemsOf(a.videos, 'video', SLOT_LIMITS.videos)
  const audios = itemsOf(a.audios, 'audio', SLOT_LIMITS.audios)
  const log = a.decision_log
  if (!pictures || !videos || !audios || !Array.isArray(log)) return { status: 'invalid', allocation: null }
  const decisions: SlotDecision[] = []
  for (const d of log) {
    if (!d || typeof d !== 'object') return { status: 'invalid', allocation: null }
    const o = d as Record<string, unknown>
    if (typeof o.ref !== 'string' || typeof o.kind !== 'string' || typeof o.role !== 'string' || o.reason !== 'SLOT_DEGRADED_OVER_LIMIT') return { status: 'invalid', allocation: null }
    decisions.push({ ref: o.ref, kind: o.kind, role: o.role, reason: o.reason })
  }
  // 狀態與決策紀錄須一致：degraded ⇔ 有砍；不一致視為損壞。
  if ((r.status === 'degraded') !== (decisions.length > 0)) return { status: 'invalid', allocation: null }
  const counts = { pictures: pictures.length, videos: videos.length, audios: audios.length,
    visual: pictures.length + videos.length, reference: pictures.length + videos.length + audios.length }
  return { status: r.status, allocation: { pictures, videos, audios, counts, decision_log: decisions } }
}

export function slotSummary(view: SlotView): string {
  if (view.allocation === null) return view.status === 'not_built' ? '尚未建立參考槽位' : '參考槽位資料損壞，請重新儲存'
  const c = view.allocation.counts
  return `圖 ${c.pictures}/${SLOT_LIMITS.pictures}・影 ${c.videos}/${SLOT_LIMITS.videos}・音 ${c.audios}/${SLOT_LIMITS.audios}`
    + `（視覺 ${c.visual}/${SLOT_LIMITS.visual}、參考 ${c.reference}/${SLOT_LIMITS.reference}）`
    + (view.status === 'degraded' ? `・已降級砍除 ${view.allocation.decision_log.length} 項` : '')
}
