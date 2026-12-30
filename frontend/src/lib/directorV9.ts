/**
 * W4170 導演台 V9：AI 生成角色三視圖 → 自動填入角色 1/2/3 鎖臉槽。純函式。
 */
import { MAX_CAST, type CastSlot } from './castSlots.ts'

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
