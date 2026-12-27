/** H3-2：H3 六段 prompt 模板的前端契約（欄位名／順序須與 backend six_section.py 一致）。 */

export const SIX_SECTION_KEYS = [
  'subject_definitions',
  'summary',
  'retention_analysis',
  'detailed_description',
  'overall_soundscape',
  'non_diegetic_music',
] as const
export type SixSectionKey = (typeof SIX_SECTION_KEYS)[number]
export type SixSection = Record<SixSectionKey, string>
export type SixSectionDraft = Record<SixSectionKey, string>

export const SIX_SECTION_LABELS: Record<SixSectionKey, string> = {
  subject_definitions: '主體定義',
  summary: '摘要',
  retention_analysis: '留存分析',
  detailed_description: '逐鏡描述',
  overall_soundscape: '整體聲景',
  non_diegetic_music: '非劇情配樂',
}
export const MAX_SECTION_CHARS = 2000

export type SixSectionView =
  | { status: 'not_built'; sections: null }
  | { status: 'invalid'; sections: null }
  | { status: 'ready'; sections: SixSection }

export const EMPTY_SIX_DRAFT: SixSectionDraft = {
  subject_definitions: '', summary: '', retention_analysis: '',
  detailed_description: '', overall_soundscape: '', non_diegetic_music: '',
}

/** 單段合法＝非空白、≤上限、僅可列印字元（允許換行／Tab）。 */
export function sectionTextValid(text: unknown): text is string {
  if (typeof text !== 'string' || text.trim() === '' || text.length > MAX_SECTION_CHARS) return false
  for (const ch of text) {
    if (ch === '\n' || ch === '\t') continue
    const code = ch.codePointAt(0) ?? 0
    if (code < 0x20 || (code >= 0x7f && code <= 0x9f)) return false
  }
  return true
}

/** 解析後端視圖；缺少／損壞一律 fail-closed（不假裝已建）。 */
export function parseSixSection(raw: unknown): SixSectionView {
  if (!raw || typeof raw !== 'object') return { status: 'not_built', sections: null }
  const r = raw as { status?: unknown; sections?: unknown }
  if (r.status === 'not_built') return { status: 'not_built', sections: null }
  if (r.status === 'ready' && r.sections && typeof r.sections === 'object') {
    const s = r.sections as Record<string, unknown>
    const keys = Object.keys(s)
    if (keys.length === SIX_SECTION_KEYS.length && SIX_SECTION_KEYS.every((k) => sectionTextValid(s[k]))) {
      return { status: 'ready', sections: Object.fromEntries(SIX_SECTION_KEYS.map((k) => [k, s[k] as string])) as SixSection }
    }
  }
  return { status: 'invalid', sections: null }
}

export function draftFromView(view: SixSectionView): SixSectionDraft {
  return view.status === 'ready' ? { ...view.sections } : { ...EMPTY_SIX_DRAFT }
}

/**
 * 存檔前檢查草稿：全空＝不送（維持原狀）；部分填寫＝錯誤（列出缺／非法段，不送半成品）；
 * 六段皆合法＝回傳可送出的物件（trim）。
 */
export function checkSixSectionDraft(
  draft: SixSectionDraft,
): { kind: 'empty' } | { kind: 'incomplete'; bad: SixSectionKey[] } | { kind: 'ok'; value: SixSection } {
  const filled = SIX_SECTION_KEYS.filter((k) => draft[k].trim() !== '')
  if (filled.length === 0) return { kind: 'empty' }
  const bad = SIX_SECTION_KEYS.filter((k) => !sectionTextValid(draft[k]))
  if (bad.length > 0) return { kind: 'incomplete', bad }
  return { kind: 'ok', value: Object.fromEntries(SIX_SECTION_KEYS.map((k) => [k, draft[k].trim()])) as SixSection }
}
