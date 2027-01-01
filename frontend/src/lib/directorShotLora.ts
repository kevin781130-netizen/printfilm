/** W4301 每鏡獨立 LoRA：預設綁定全域（模型頁設定），每鏡可自訂覆蓋；純函式、不碰 DOM。
 *  覆蓋表 shotId → LoraPick[]：沒有該鍵＝跟隨全域；有該鍵（含空陣列＝這鏡明確不掛）＝自訂。 */
import type { LoraPick } from './directorV6'

export type ShotLoraOverrides = Readonly<Record<string, readonly LoraPick[]>>
export type ShotLoraMode = 'global' | 'custom'

const clampWeight = (w: unknown) => {
  const n = typeof w === 'number' ? w : Number(w)
  return Number.isFinite(n) ? Math.min(2, Math.max(0, n)) : 1
}

/** 清理 LoRA 清單：只收有名字的物件、去重（先到先得）、權重夾在 0–2（非數字給 1）。 */
export function cleanLoraPicks(v: unknown): LoraPick[] {
  if (!Array.isArray(v)) return []
  const seen = new Set<string>()
  const out: LoraPick[] = []
  for (const item of v) {
    if (!item || typeof item !== 'object') continue
    const name = typeof (item as { name?: unknown }).name === 'string' ? (item as { name: string }).name.trim() : ''
    if (!name || seen.has(name)) continue
    seen.add(name)
    out.push({ name, weight: clampWeight((item as { weight?: unknown }).weight) })
  }
  return out
}

export const shotLoraMode = (id: string, overrides: ShotLoraOverrides): ShotLoraMode =>
  Object.prototype.hasOwnProperty.call(overrides, id) ? 'custom' : 'global'

/** 這一鏡實際送出的 LoRA：自訂優先（含空陣列），否則回落全域。回傳複本。 */
export function effectiveShotLoras(id: string, overrides: ShotLoraOverrides, global: readonly LoraPick[]): LoraPick[] {
  const source = shotLoraMode(id, overrides) === 'custom' ? overrides[id] : global
  return source.map((l) => ({ name: l.name, weight: l.weight }))
}

export const startCustomLoras = (overrides: ShotLoraOverrides, id: string, global: readonly LoraPick[]): Record<string, readonly LoraPick[]> =>
  ({ ...overrides, [id]: global.map((l) => ({ name: l.name, weight: l.weight })) })

export const setCustomLoras = (overrides: ShotLoraOverrides, id: string, picks: readonly LoraPick[]): Record<string, readonly LoraPick[]> =>
  ({ ...overrides, [id]: cleanLoraPicks(picks) })

export function followGlobalLora(overrides: ShotLoraOverrides, id: string): Record<string, LoraPick[]> {
  return Object.fromEntries(Object.entries(overrides).filter(([k]) => k !== id).map(([k, l]) => [k, l.map((x) => ({ ...x }))]))
}

/** 只保留仍存在的鏡頭的覆蓋（刪鏡後不殘留）。 */
export function pruneLoraOverrides(overrides: ShotLoraOverrides, shotIds: readonly string[]): Record<string, LoraPick[]> {
  const keep = new Set(shotIds)
  return Object.fromEntries(Object.entries(overrides).filter(([id]) => keep.has(id)).map(([id, l]) => [id, l.map((x) => ({ ...x }))]))
}
