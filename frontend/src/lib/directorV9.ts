/**
 * W4170 導演台 V9：AI 生成角色三視圖 → 自動填入角色 1/2/3 鎖臉槽。純函式。
 */
import { MAX_CAST, type CastSlot } from './castSlots.ts'
import type { DirectorShot } from './directorConsole.ts'
import { syncCameraPrefixToScript, type CameraPick } from './directorV8.ts'
import { asCameraAngle, asCameraMovement, asShotSize } from './shotGrammar.ts'
import type { MediaItem } from './shotMedia.ts'

export type GeneratedCharacter = { roleSlot: 1 | 2 | 3; name: string; head: string; sheet: string }

const okUrl = (u: unknown): u is string => typeof u === 'string' && u.startsWith('/static/')

/** 後端 {role_slot, name, head_url, sheet_url}：角色槽須 1～3、至少一張 /static 圖，否則 null。 */
export function parseGeneratedCharacter(raw: unknown): GeneratedCharacter | null {
  if (!raw || typeof raw !== 'object') return null
  const r = raw as Record<string, unknown>
  const slot = Number(r.role_slot)
  if (![1, 2, 3].includes(slot)) return null
  const head = okUrl(r.head_url) ? r.head_url : ''
  const sheet = okUrl(r.sheet_url) ? r.sheet_url : ''
  if (!head && !sheet) return null
  return { roleSlot: slot as 1 | 2 | 3, name: typeof r.name === 'string' ? r.name.trim() : '', head, sheet }
}

/** 把生成結果放進角色槽：不足就依序補到該槽、填入頭肩＋三視圖並啟用；名字有給才換，聲線保留，其他角色不動。 */
export function applyGeneratedCharacter(cur: readonly CastSlot[], g: GeneratedCharacter): CastSlot[] {
  const out = [...cur]
  for (let n = 1; n <= Math.min(g.roleSlot, MAX_CAST); n++) {
    if (!out[n - 1]) out.push({ id: `cast-${n}`, name: `角色 ${n}`, head: '', sheet: '', enabled: true })
  }
  const i = g.roleSlot - 1
  out[i] = { ...out[i], head: g.head || out[i].head, sheet: g.sheet || out[i].sheet, enabled: true, ...(g.name ? { name: g.name } : {}) }
  return out
}

// ---- W4173 V9.1：角色三視圖文生圖／圖生圖鎖臉雙模 ----
export type CharGenMode = { mode: 't2i' | 'i2i'; label: string }

/** 徽章自動判斷：沒放參考人物圖＝文生圖；放了＝圖生圖鎖臉。 */
export function charGenMode(refUrl: string | undefined | null): CharGenMode {
  return refUrl ? { mode: 'i2i', label: '圖生圖鎖臉模式（將以該人物鎖臉生三視圖＋頭肩）' } : { mode: 't2i', label: '文生圖模式' }
}

export type CharGenBody = { role_slot: number; name: string; description: string; confirm_gpu: true; ref_image_url?: string }

/** generate-character 請求本體：有放（且後端讀得到的 /static/）參考圖才帶 ref_image_url。 */
export function buildCharGenBody(input: { slot: number; name: string; desc: string; refUrl?: string | null }): CharGenBody {
  const body: CharGenBody = { role_slot: input.slot, name: input.name.trim(), description: input.desc.trim(), confirm_gpu: true }
  if (input.refUrl && input.refUrl.startsWith('/static/')) body.ref_image_url = input.refUrl
  return body
}

// ---- W4173 V9.1：放進影片 1（白模）時鏡位三下拉自動「跟隨白模」 ----
export const FOLLOW_BLOCKOUT = 'follow_blockout'
export const FOLLOW_BLOCKOUT_LABEL = '跟隨白模'
export const FOLLOW_HINT = '已放入影片 1，鏡位自動跟隨白模防互打；需要微調仍可直接改選'
export const CAMERA_FIELDS = ['shotSize', 'cameraAngle', 'cameraMovement'] as const
export type CameraField = (typeof CAMERA_FIELDS)[number]

type ShotCam = Pick<DirectorShot, 'shotSize' | 'cameraAngle' | 'cameraMovement' | 'blockoutOverride' | 'narration'>
const hasVideo = (items: readonly MediaItem[] | undefined) => !!items?.some((it) => it.kind === 'video')

/** 目前跟隨白模的鏡位欄位：該鏡有影片，且導演沒有手動改選該欄。沒影片＝空陣列。 */
export function blockoutFollowedFields(shot: Pick<DirectorShot, 'blockoutOverride'>, items: readonly MediaItem[] | undefined): CameraField[] {
  if (!hasVideo(items)) return []
  return CAMERA_FIELDS.filter((f) => !shot.blockoutOverride?.includes(f))
}

/** 下拉實際顯示值：跟隨中＝follow_blockout，否則是原本的鏡位值（未標註＝空字串）。 */
export function cameraSelectValue(shot: ShotCam, items: readonly MediaItem[] | undefined, field: CameraField): string {
  return blockoutFollowedFields(shot, items).includes(field) ? FOLLOW_BLOCKOUT : (shot[field] ?? '')
}

/** 送出／寫進腳本前綴與 H3 提示詞用的鏡位：跟隨中的欄位拿掉（不送衝突的中文鏡位）。 */
export function cameraForPrompt(shot: ShotCam, items: readonly MediaItem[] | undefined): CameraPick {
  const followed = blockoutFollowedFields(shot, items)
  const out: CameraPick = {}
  for (const f of CAMERA_FIELDS) if (!followed.includes(f) && shot[f]) Object.assign(out, { [f]: shot[f] })
  return out
}

/** 給 buildPlanRequest：跟隨欄位清成 undefined 的鏡頭複本（原資料不動）。 */
export function planShotCamera<T extends ShotCam>(shot: T, items: readonly MediaItem[] | undefined): T {
  const followed = blockoutFollowedFields(shot, items)
  return followed.length ? { ...shot, ...Object.fromEntries(followed.map((f) => [f, undefined])) } : shot
}

/** 畫面腳本開頭前綴依「實際生效鏡位」重算：放影片就清掉被跟隨的詞，移除影片則還原。 */
export function syncNarrationForBlockout(shot: ShotCam, items: readonly MediaItem[] | undefined): string {
  return syncCameraPrefixToScript(shot.narration, cameraForPrompt(shot, items))
}

/** 導演改選某個下拉：選「跟隨白模」＝該欄回到跟隨；選實際值＝存值，且（有影片時）該欄脫離跟隨。 */
export function applyCameraChoice(shot: Pick<DirectorShot, 'blockoutOverride'>, items: readonly MediaItem[] | undefined, field: CameraField, value: string): Partial<DirectorShot> {
  const override = shot.blockoutOverride ?? []
  if (value === FOLLOW_BLOCKOUT) return { blockoutOverride: override.filter((f) => f !== field) }
  const real = field === 'shotSize' ? asShotSize(value) : field === 'cameraAngle' ? asCameraAngle(value) : asCameraMovement(value)
  const patch: Partial<DirectorShot> = { [field]: real }
  if (hasVideo(items)) patch.blockoutOverride = override.includes(field) ? override : [...override, field]
  return patch
}
