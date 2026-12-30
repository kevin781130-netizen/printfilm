/** W4160：導演寫稿 SKILL（.md 可替換）的前端狀態與解析。後端尚未重啟（404）時一律退回內建預設。 */
export const DEFAULT_SKILL_NAME = 'minimax_h3_director_skill.md'
export const MAX_SKILL_BYTES = 512 * 1024

export type SkillState = { active: string; available: string[]; builtin: boolean; content: string }

export function defaultSkillState(): SkillState {
  return { active: DEFAULT_SKILL_NAME, available: [DEFAULT_SKILL_NAME], builtin: true, content: '' }
}

const okName = (v: unknown): v is string => typeof v === 'string' && /^[^/\\]+\.md$/i.test(v) && !v.includes('..')

export function skillLabel(s: SkillState): string {
  return s.builtin ? `${s.active}（內建預設）` : s.active
}

/** 容錯解析：接受 active／current／name 與 available／skills／files（字串或 {name}）；形狀不對就回預設。 */
export function parseSkillState(raw: unknown): SkillState {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return defaultSkillState()
  const r = raw as Record<string, unknown>
  const active = [r.active_name, r.active, r.current, r.name].find(okName) ?? DEFAULT_SKILL_NAME
  const list = [r.available, r.skills, r.files].find(Array.isArray) as unknown[] | undefined
  const names = (list ?? []).map((x) => (x && typeof x === 'object' ? (x as Record<string, unknown>).name : x)).filter(okName)
  const available = [...new Set([DEFAULT_SKILL_NAME, ...names, active])]
  return { active, available, builtin: r.is_default === true || r.builtin === true || active === DEFAULT_SKILL_NAME, content: typeof r.content === 'string' ? r.content : typeof r.text === 'string' ? r.text : '' }
}

export function isValidSkillFile(f: { name: string; size: number }): { ok: boolean; reason?: string } {
  if (!/\.md$/i.test(f.name)) return { ok: false, reason: '只能上傳 .md 檔。' }
  if (f.size <= 0) return { ok: false, reason: '檔案是空的。' }
  if (f.size > MAX_SKILL_BYTES) return { ok: false, reason: '檔案超過 512 KB。' }
  return { ok: true }
}
