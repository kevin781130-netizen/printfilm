/** W4148 V2：最多 3 位角色（每人頭肩鎖臉＋全身三視圖＝2 張，最多 6 張）與示範腳本綁定。純函式。 */
import { parseDirectorScript, type DirectorShot } from './directorConsole.ts'
import { mergeParsedShots } from './shotMedia.ts'
import type { BeatTable } from './shotGrammar.ts'

export const MAX_CAST = 3
export type CastSlot = { id: string; name: string; head: string; sheet: string; enabled: boolean; voice?: string; voiceLocked?: boolean }

const okUrl = (u: unknown): u is string => typeof u === 'string' && u.startsWith('/static/')

/** 後端 character_refs（頭肩／三視圖混在一起的 url 清單）→ 角色 1；沒有任何圖回 null。 */
export function castFromRefs(urls: readonly string[]): CastSlot | null {
  const list = urls.filter(okUrl)
  if (!list.length) return null
  const head = list.find((u) => /head/i.test(u))
  const sheet = list.find((u) => /sheet|turnaround|full/i.test(u) && u !== head)
  if (head || sheet) return { id: 'cast-1', name: '角色 1', head: head ?? '', sheet: sheet ?? '', enabled: true }
  return { id: 'cast-1', name: '角色 1', head: list[0], sheet: list[1] ?? '', enabled: true }
}

/** 後端參考圖更新時只刷新角色 1 的圖，保留其勾選狀態與其他角色。 */
export function syncPrimaryCast(cur: readonly CastSlot[], urls: readonly string[]): CastSlot[] {
  const fresh = castFromRefs(urls)
  if (!fresh) return cur.filter((c) => c.id !== 'cast-1').length === cur.length ? [...cur] : cur.filter((c) => c.id !== 'cast-1')
  const old = cur.find((c) => c.id === 'cast-1')
  const primary = { ...fresh, enabled: old ? old.enabled : true, name: old ? old.name : fresh.name }
  return [primary, ...cur.filter((c) => c.id !== 'cast-1')]
}

export function addCast(cur: readonly CastSlot[]): CastSlot[] {
  if (cur.length >= MAX_CAST) return [...cur]
  let n = 1
  while (cur.some((c) => c.id === `cast-${n}`)) n += 1
  return [...cur, { id: `cast-${n}`, name: `角色 ${n}`, head: '', sheet: '', enabled: true }]
}

/** 角色 1 是後端帶來的主角，不可移除（可取消勾選）。 */
export function removeCast(cur: readonly CastSlot[], id: string): CastSlot[] {
  return id === 'cast-1' ? [...cur] : cur.filter((c) => c.id !== id)
}

export function setCastField(cur: readonly CastSlot[], id: string, patch: Partial<Omit<CastSlot, 'id'>>): CastSlot[] {
  return cur.map((c) => {
    if (c.id !== id) return c
    const next = { ...c, ...patch }
    if (patch.head !== undefined && patch.head !== '' && !(patch.head.startsWith('blob:') || okUrl(patch.head))) next.head = c.head
    if (patch.sheet !== undefined && patch.sheet !== '' && !(patch.sheet.startsWith('blob:') || okUrl(patch.sheet))) next.sheet = c.sheet
    return next
  })
}

/** 依勾選角色展開鎖臉圖：每位先頭肩、再三視圖；2／4／6 張。 */
export function castRefUrls(cast: readonly CastSlot[]): string[] {
  return [...new Set(cast.filter((c) => c.enabled).flatMap((c) => [c.head, c.sheet]).filter(u => u.startsWith('blob:') || okUrl(u)))]
}

/** 《深夜便利店》5 鏡示範腳本（具象劇情＋景別／運鏡關鍵字，讓自動預填立刻看得出效果）。 */
export const DEMO_SCRIPT_LINES: readonly string[] = [
  '全景：深夜雨後的街角，24 小時便利店的燈光映在濕亮路面上，空鏡',
  '近景：店員小雨站在櫃檯後抬頭微笑，鏡頭緩緩推近',
  '特寫：小雨低頭整理關東煮，白色蒸氣升起，鏡頭固定',
  '中景：淋濕的客人推門進來，小雨轉身遞上毛巾，鏡頭跟拍',
  '特寫：小雨捧著熱飲望向窗外，嘴角帶笑，鏡頭緩緩拉遠',
]

/** 後端只有空殼標題（「既有成果鏡 3」）時，視為沒有真正腳本。 */
export function isPlaceholderNarration(text: string): boolean {
  return /^既有成果鏡\s*\d+$/.test(text.trim())
}

/** 把腳本每行真正寫入並綁定到對應鏡頭卡（保留 id／秒數／成果影片／手動欄位），其餘參數預填。 */
export function bindScriptToShots(prev: readonly DirectorShot[], script: string, beats?: BeatTable): DirectorShot[] {
  return mergeParsedShots(prev, parseDirectorScript(script), beats)
}
