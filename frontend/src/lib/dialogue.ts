/**
 * H3-3：對白（<d>／(S1)）與跨切連戲（<scenetrans>）的前端契約（須與 backend dialogue.py 一致）。
 *
 * 最小假設（官方逐字格式未取得；編號與 H3_3_DIALOGUE_CONTINUITY_REPORT.md 一致，待 Chief 裁決）：
 * A1 說話者 ID 限 S1–S9；A2 單句 ≤300 字、每鏡 ≤20 句、scenetrans ≤1000 字；
 * A3 起訖秒可選、須成對、依序不重疊、不超出鏡頭時長（W3030：改時長與渲染時亦重驗）；
 * A4 渲染為 (S1)<d>文字</d> 每句一行＋<scenetrans>…</scenetrans>（W3030：對白單句禁換行；W3115：scenetrans 亦禁換行）；
 * A5 起訖秒只存資料、不渲染進 prompt（設計取捨）；A6 文字禁含 < >；A7 連戲只接順序在前的鏡頭。
 */

export const MAX_LINES = 20
export const MAX_LINE_CHARS = 300
export const MAX_SCENETRANS_CHARS = 1000
const SPEAKER_RE = /^S[1-9]$/

export type DialogueLine = { speaker: string; text: string; start_sec?: number; end_sec?: number }
export type DialogueView = { status: 'not_built' | 'invalid'; lines: [] } | { status: 'ready'; lines: DialogueLine[] }
export type Continuity = { follows_shot_id: string; scenetrans: string }
export type ContinuityView =
  | { status: 'not_built' | 'invalid'; follows_shot_id: null; scenetrans: null }
  | ({ status: 'ready' } & Continuity)

/** 合法＝非空白、≤上限、僅可列印字元（允許換行／Tab）、不含 < >（避免破壞 <d>／<scenetrans> 標記）。 */
export function markupTextValid(text: unknown, max: number, allowNewline = true): text is string {
  if (typeof text !== 'string' || text.trim() === '' || text.length > max) return false
  for (const ch of text) {
    if (ch === '<' || ch === '>') return false
    if (ch === '\t' || (allowNewline && ch === '\n')) continue
    const code = ch.codePointAt(0) ?? 0
    if (code < 0x20 || (code >= 0x7f && code <= 0x9f)) return false
  }
  return true
}

function lineValid(l: unknown): l is DialogueLine {
  if (!l || typeof l !== 'object') return false
  const r = l as Record<string, unknown>
  const keys = Object.keys(r)
  const timed = 'start_sec' in r || 'end_sec' in r
  if (!keys.every((k) => ['speaker', 'text', 'start_sec', 'end_sec'].includes(k))) return false
  if (typeof r.speaker !== 'string' || !SPEAKER_RE.test(r.speaker) || !markupTextValid(r.text, MAX_LINE_CHARS, false)) return false
  if (!timed) return true
  return typeof r.start_sec === 'number' && typeof r.end_sec === 'number' && r.start_sec >= 0 && r.end_sec > r.start_sec
}

/** 解析後端視圖；缺少／損壞一律 fail-closed（不假裝已建）。 */
export function parseDialogue(raw: unknown): DialogueView {
  if (!raw || typeof raw !== 'object') return { status: 'not_built', lines: [] }
  const r = raw as { status?: unknown; lines?: unknown }
  if (r.status === 'not_built') return { status: 'not_built', lines: [] }
  if (r.status === 'ready' && Array.isArray(r.lines) && r.lines.length <= MAX_LINES && r.lines.every(lineValid)) {
    return { status: 'ready', lines: r.lines.map((l) => ({ ...l })) }
  }
  return { status: 'invalid', lines: [] }
}

export function parseContinuity(raw: unknown): ContinuityView {
  const none = { follows_shot_id: null, scenetrans: null } as const
  if (!raw || typeof raw !== 'object') return { status: 'not_built', ...none }
  const r = raw as Record<string, unknown>
  if (r.status === 'not_built') return { status: 'not_built', ...none }
  if (r.status === 'ready' && typeof r.follows_shot_id === 'string' && r.follows_shot_id !== '' &&
      markupTextValid(r.scenetrans, MAX_SCENETRANS_CHARS, false)) {
    return { status: 'ready', follows_shot_id: r.follows_shot_id, scenetrans: r.scenetrans }
  }
  return { status: 'invalid', ...none }
}

// 編輯器文字格式：每行一句 `S1: 文字` 或帶起訖 `S1@0-2.5: 文字`（全形冒號亦可）。
const DRAFT_LINE_RE = /^(S[1-9])(?:@(\d+(?:\.\d+)?)-(\d+(?:\.\d+)?))?\s*[:：]\s*(.*)$/

export function draftFromDialogue(view: DialogueView): string {
  return view.lines
    .map((l) => `${l.speaker}${l.start_sec !== undefined ? `@${l.start_sec}-${l.end_sec}` : ''}: ${l.text}`)
    .join('\n')
}

/**
 * 存檔前檢查對白草稿：空白且原本沒有＝不送；空白且原本有＝送 `[]`（明確清空）；
 * 任一行格式／內容／時序不合法＝錯誤（列出行號，不送半成品）。
 */
export function checkDialogueDraft(
  draft: string, hadDialogue: boolean,
): { kind: 'unchanged' } | { kind: 'error'; lines: number[] } | { kind: 'ok'; value: DialogueLine[] } {
  const rows = draft.split('\n').map((s) => s.trim()).filter((s) => s !== '')
  if (rows.length === 0) return hadDialogue ? { kind: 'ok', value: [] } : { kind: 'unchanged' }
  const bad: number[] = []
  const value: DialogueLine[] = []
  let prevEnd: number | null = null
  rows.forEach((row, i) => {
    const m = DRAFT_LINE_RE.exec(row)
    if (!m || !markupTextValid(m[4], MAX_LINE_CHARS, false)) { bad.push(i + 1); return }
    const line: DialogueLine = { speaker: m[1], text: m[4].trim() }
    if (m[2] !== undefined) {
      const start = Number(m[2]), end = Number(m[3])
      if (!(end > start) || (prevEnd !== null && start < prevEnd)) { bad.push(i + 1); return }
      line.start_sec = start
      line.end_sec = end
      prevEnd = end
    }
    value.push(line)
  })
  if (rows.length > MAX_LINES) bad.push(MAX_LINES + 1)
  return bad.length ? { kind: 'error', lines: bad } : { kind: 'ok', value }
}

/** 連戲草稿：兩欄皆空且原本沒有＝不送；皆空且原本有＝送 `{}`（清空）；只填一欄或內容非法＝錯誤。 */
export function checkContinuityDraft(
  followsShotId: string, scenetrans: string, hadContinuity: boolean,
): { kind: 'unchanged' } | { kind: 'error'; message: string } | { kind: 'ok'; value: Continuity | Record<string, never> } {
  const follows = followsShotId.trim()
  const text = scenetrans.trim()
  if (!follows && !text) return hadContinuity ? { kind: 'ok', value: {} } : { kind: 'unchanged' }
  if (!follows || !text) return { kind: 'error', message: '連戲需同時指定前一鏡與 scenetrans 描述' }
  if (!markupTextValid(text, MAX_SCENETRANS_CHARS, false)) {
    return { kind: 'error', message: `scenetrans 須為 1–${MAX_SCENETRANS_CHARS} 字單行可列印文字（不可換行），且不可含 < >` }
  }
  return { kind: 'ok', value: { follows_shot_id: follows, scenetrans: text } }
}
