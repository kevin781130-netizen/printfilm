/**
 * W4176 導演台 V10：場景 1–3 定稿（Scene Bible）。無人空景主景＋選配反打角＋光影；
 * 分鏡綁場景時把場景圖放在圖片列尾端（角色鎖臉在前），嚴守 9 圖／總 12 上限。純函式。
 */
import { MEDIA_LIMITS, countMedia, type MediaItem } from './shotMedia.ts'

export type SceneSlotNo = 1 | 2 | 3
export type SceneSlot = { slot: SceneSlotNo; name: string; lighting: string; main: string; reverse: string }
export type SceneAngle = 'main' | 'reverse'
/** 每鏡綁定：slot 0＝無場景；reverse＝連反打角一起送（預設只送主景省槽位）。 */
export type ShotScene = { slot: 0 | SceneSlotNo; reverse: boolean }

export const LIGHTINGS = ['自然日景', '雨夜霓虹', '黃昏暖光', '室內暖燈', '冷調夜景'] as const
/** W4453：光影預設的英文句——送引擎的提示詞一律英文（中文指令會被引擎當台詞念出）。 */
export const LIGHTING_EN: Record<(typeof LIGHTINGS)[number], string> = {
  自然日景: 'natural daylight', 雨夜霓虹: 'rainy night with neon lights', 黃昏暖光: 'warm dusk light',
  室內暖燈: 'warm indoor lamp light', 冷調夜景: 'cool-toned night',
}
export const SCENE_ANGLES: { id: SceneAngle; label: string }[] = [{ id: 'main', label: '主景空景' }, { id: 'reverse', label: '反打次要角' }]
export const SCENE_GUARD = 'Match the environment and lighting, including rim light, contact shadows, and shallow depth of field.'
/** W4195：防白底護欄——有場景定稿圖時，近景／特寫仍須保留場景環境背景與光影，根治掉回灰白素底。 */
export const SCENE_WHITE_BG_GUARD = 'Keep the reference environment, color temperature, and shallow-focus background even in close-ups. No plain white or gray backdrop.'

const okUrl = (u: unknown): u is string => typeof u === 'string' && u.startsWith('/static/')
const asSlot = (v: unknown): SceneSlotNo | null => ([1, 2, 3].includes(Number(v)) && Number.isInteger(Number(v)) ? (Number(v) as SceneSlotNo) : null)

export function emptyScenes(): SceneSlot[] {
  return ([1, 2, 3] as const).map((slot) => ({ slot, name: '', lighting: LIGHTINGS[0], main: '', reverse: '' }))
}

export type SceneRef = { scene_slot: number; angle: string; url: string }

/** status().scene_refs 回填：依槽位＋角度填圖，名稱／光影（後端不存）保留前端既有值。 */
export function scenesFromStatus(cur: readonly SceneSlot[], refs: readonly SceneRef[] | undefined): SceneSlot[] {
  const out = cur.map((s) => ({ ...s }))
  for (const r of refs ?? []) {
    const slot = asSlot(r?.scene_slot)
    if (!slot || !okUrl(r.url) || (r.angle !== 'main' && r.angle !== 'reverse')) continue
    out[slot - 1][r.angle] = r.url
  }
  return out
}

/** generate-scene 回應 → 填入對應場景槽（依 angle 填主景或反打角）；格式不對回 null。 */
export function applyGeneratedScene(cur: readonly SceneSlot[], raw: unknown): SceneSlot[] | null {
  if (!raw || typeof raw !== 'object') return null
  const r = raw as Record<string, unknown>
  const slot = asSlot(r.scene_slot)
  if (!slot || !okUrl(r.url) || (r.angle !== 'main' && r.angle !== 'reverse')) return null
  const out = cur.map((s) => ({ ...s }))
  const s = out[slot - 1]
  s[r.angle] = r.url
  if (typeof r.name === 'string' && r.name.trim()) s.name = r.name.trim()
  if (typeof r.lighting === 'string' && r.lighting.trim()) s.lighting = r.lighting.trim()
  return out
}

export type SceneGenBody = { scene_slot: number; name: string; description: string; lighting: string; angle: SceneAngle; confirm_gpu: true; ref_image_url?: string }

/** generate-scene 請求：沒放參考圖＝文生圖；放了後端讀得到的 /static 圖＝圖生圖風格參考。 */
export function buildSceneGenBody(i: { slot: number; name: string; desc: string; lighting: string; angle: SceneAngle; refUrl?: string | null }): SceneGenBody {
  const body: SceneGenBody = { scene_slot: i.slot, name: i.name.trim(), description: i.desc.trim(), lighting: i.lighting, angle: i.angle, confirm_gpu: true }
  if (i.refUrl && i.refUrl.startsWith('/static/')) body.ref_image_url = i.refUrl
  return body
}

export const sceneLabel = (s: Pick<SceneSlot, 'slot' | 'name' | 'lighting'>) => `場景 ${s.slot}${s.name ? ` ${s.name}` : ''}・${s.lighting}`

/** 把場景圖放進單鏡素材：先拿掉舊場景圖，再把主景（＋選配反打角）接在圖片列尾端；放不下的數量回報 dropped。 */
export function placeSceneMedia(items: readonly MediaItem[], scenes: readonly SceneSlot[], pick: ShotScene | undefined): { items: MediaItem[]; dropped: number } {
  const rest = items.filter((it) => it.origin !== 'scene_auto')
  const scene = pick && pick.slot ? scenes[pick.slot - 1] : undefined
  if (!scene || !scene.main) return { items: rest, dropped: 0 }
  const urls = [scene.main, ...(pick!.reverse && scene.reverse ? [scene.reverse] : [])]
  const c = countMedia(rest)
  const room = Math.max(0, Math.min(MEDIA_LIMITS.image - c.image, MEDIA_LIMITS.total - c.total))
  const label = sceneLabel(scene)
  const add: MediaItem[] = urls.slice(0, room).map((url, i) => ({ id: `scene-${scene.slot}-${i ? 'reverse' : 'main'}`, kind: 'image', url, origin: 'scene_auto', label: i ? `${label}・反打角` : label }))
  const images = rest.filter((it) => it.kind === 'image')
  return { items: [...images, ...add, ...rest.filter((it) => it.kind !== 'image')], dropped: urls.length - add.length }
}

/** W4453：分鏡綁了場景槽就把該場景的光影（與純英文地點名）寫進提示詞，不依賴場景圖是否已定稿；無綁定／未知光影回 null。 */
export function sceneDirection(scenes: readonly SceneSlot[], pick: ShotScene | undefined): string | null {
  const scene = pick && pick.slot ? scenes[pick.slot - 1] : undefined
  const light = scene ? (LIGHTING_EN as Record<string, string>)[scene.lighting] : undefined
  if (!scene || !light) return null
  const place = /^[\x20-\x7e]+$/.test(scene.name.trim()) && scene.name.trim() ? ` Location: ${scene.name.trim()}.` : ''
  return `Scene ${scene.slot} lighting: ${light}.${place}`
}

/** 同一份素材重放後是否不變（避免 effect 迴圈）。 */
export const sameMedia = (a: readonly MediaItem[] | undefined, b: readonly MediaItem[]) =>
  (a ?? []).length === b.length && b.every((it, i) => a![i].id === it.id && a![i].url === it.url && a![i].label === it.label)

/** 生稿回傳每鏡 scene_slot（1..3）→ 鏡頭 id。 */
export function sceneSlotsOf(raw: unknown, shots: readonly { id: string }[]): Record<string, SceneSlotNo> {
  const list = raw && typeof raw === 'object' && Array.isArray((raw as { shots?: unknown }).shots) ? (raw as { shots: unknown[] }).shots : []
  const out: Record<string, SceneSlotNo> = {}
  shots.forEach((s, i) => {
    const it = list[i]
    const slot = it && typeof it === 'object' ? asSlot((it as Record<string, unknown>).scene_slot) : null
    if (slot) out[s.id] = slot
  })
  return out
}
