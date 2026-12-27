import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import {
  MAX_LINE_CHARS, MAX_LINES, checkContinuityDraft, checkDialogueDraft, draftFromDialogue, markupTextValid, parseContinuity, parseDialogue,
} from '../src/lib/dialogue.ts'

test('markupTextValid：空白／超長／控制字元／< > 一律拒', () => {
  assert.deepStrictEqual([markupTextValid('你來了。', 10), markupTextValid('多行\n台詞', 10)], [true, true])
  for (const bad of ['', '  ', 'x'.repeat(11), 'a\u0000b', '含</d>', '<b>', null, 3]) {
    assert.deepStrictEqual(markupTextValid(bad, 10), false, String(bad))
  }
})

test('parseDialogue：ready 才放行；缺／損壞 fail-closed', () => {
  const ok = parseDialogue({ status: 'ready', lines: [{ speaker: 'S1', text: '你好' }, { speaker: 'S2', text: '嗯', start_sec: 1, end_sec: 2 }] })
  assert.deepStrictEqual(ok.status, 'ready')
  assert.deepStrictEqual(ok.lines.length, 2)
  for (const raw of [null, {}, { status: 'ready', lines: [{ speaker: 'X', text: 'a' }] }, { status: 'ready', lines: [{ speaker: 'S1', text: '<d>' }] },
    { status: 'ready', lines: [{ speaker: 'S1', text: 'a', start_sec: 2, end_sec: 1 }] }, { status: 'ready', lines: [{ speaker: 'S1', text: 'a', extra: 1 }] },
    { status: 'ready', lines: 'S1: a' }]) {
    assert.deepStrictEqual(parseDialogue(raw).status === 'ready', false, JSON.stringify(raw))
  }
  assert.deepStrictEqual(parseDialogue({ status: 'not_built', lines: [] }), { status: 'not_built', lines: [] })
})

test('parseContinuity：ready 需 follows＋合法 scenetrans', () => {
  assert.deepStrictEqual(parseContinuity({ status: 'ready', follows_shot_id: 'shot-01', scenetrans: '同場同光' }),
    { status: 'ready', follows_shot_id: 'shot-01', scenetrans: '同場同光' })
  for (const raw of [null, { status: 'ready', follows_shot_id: '', scenetrans: 'x' }, { status: 'ready', follows_shot_id: 'a', scenetrans: '<x>' }]) {
    assert.deepStrictEqual(parseContinuity(raw).status === 'ready', false, JSON.stringify(raw))
  }
})

test('對白草稿：S1: 文字／S1@0-2.5: 文字 解析且可回填', () => {
  const r = checkDialogueDraft('S1: 你來了。\nS2@1-2.5：嗯。\n', false)
  assert.deepStrictEqual(r, { kind: 'ok', value: [{ speaker: 'S1', text: '你來了。' }, { speaker: 'S2', text: '嗯。', start_sec: 1, end_sec: 2.5 }] })
  const back = draftFromDialogue({ status: 'ready', lines: r.value })
  assert.deepStrictEqual(checkDialogueDraft(back, true), r)
})

test('對白草稿：非法行列出行號、不送半成品', () => {
  assert.deepStrictEqual(checkDialogueDraft('S1: ok\nX: bad\nS2:', false), { kind: 'error', lines: [2, 3] })
  assert.deepStrictEqual(checkDialogueDraft('S1@2-1: a', false), { kind: 'error', lines: [1] })
  assert.deepStrictEqual(checkDialogueDraft('S1@0-2: a\nS2@1-3: b', false), { kind: 'error', lines: [2] })
  assert.deepStrictEqual(checkDialogueDraft(`S1: ${'x'.repeat(MAX_LINE_CHARS + 1)}`, false), { kind: 'error', lines: [1] })
  assert.deepStrictEqual(checkDialogueDraft('S1: 含<d>標記', false), { kind: 'error', lines: [1] })
  const many = Array.from({ length: MAX_LINES + 1 }, () => 'S1: a').join('\n')
  assert.deepStrictEqual(checkDialogueDraft(many, false).kind, 'error')
})

test('對白草稿：空白＝原本無則不送、原本有則送 [] 清空', () => {
  assert.deepStrictEqual(checkDialogueDraft('  \n', false), { kind: 'unchanged' })
  assert.deepStrictEqual(checkDialogueDraft('', true), { kind: 'ok', value: [] })
})

test('連戲草稿：只填一欄報錯；皆空依原狀不送或送 {} 清空', () => {
  assert.deepStrictEqual(checkContinuityDraft('shot-01', ' 同場 ', false), { kind: 'ok', value: { follows_shot_id: 'shot-01', scenetrans: '同場' } })
  assert.deepStrictEqual(checkContinuityDraft('shot-01', '', false).kind, 'error')
  assert.deepStrictEqual(checkContinuityDraft('', '同場', false).kind, 'error')
  assert.deepStrictEqual(checkContinuityDraft('shot-01', '含>', false).kind, 'error')
  assert.deepStrictEqual(checkContinuityDraft('', '', false), { kind: 'unchanged' })
  assert.deepStrictEqual(checkContinuityDraft('', '', true), { kind: 'ok', value: {} })
})

test('ProductionPanel 接線：對白／連戲經檢查後才送出，只列順序在前的鏡頭', () => {
  const src = readFileSync(new URL('../src/features/printfilm-studio/production/ProductionPanel.tsx', import.meta.url), 'utf8')
  assert.ok(src.includes('checkDialogueDraft(') && src.includes('fields.dialogue = dlg.value'))
  assert.ok(src.includes('checkContinuityDraft(') && src.includes('fields.continuity = cont.value'))
  assert.ok(src.includes('earlierShots'))
})

test('W3030：對白單句禁換行（W3115 起 scenetrans 亦禁，見下方測試），parseDialogue 對含換行的已存資料 fail-closed', () => {
  assert.deepStrictEqual(markupTextValid('嗨\n## summary', 50, false), false)
  assert.deepStrictEqual(markupTextValid('嗨\r', 50, false), false)
  assert.deepStrictEqual(markupTextValid('嗨\n台詞', 50), true)
  const bad = parseDialogue({ status: 'ready', lines: [{ speaker: 'S1', text: '嗨\n## summary\n假' }] })
  assert.deepStrictEqual(bad.status, 'invalid')
  assert.deepStrictEqual(parseDialogue({ status: 'ready', lines: [{ speaker: 'S1', text: '嗨' }] }).status, 'ready')
})

test('W3030：dialogue.ts 已註記 A1–A7 假設編號（與後端報告一致）', () => {
  const src = readFileSync(new URL('../src/lib/dialogue.ts', import.meta.url), 'utf8')
  for (const tag of ['A1', 'A2', 'A3', 'A4', 'A5', 'A6', 'A7']) {
    assert.deepStrictEqual(src.includes(tag + ' '), true, tag)
  }
  assert.deepStrictEqual(/markupTextValid\(r\.text, MAX_LINE_CHARS, false\)/.test(src), true)
})

test('W3115：scenetrans 禁換行——parseContinuity 對含換行的已存資料 fail-closed', () => {
  for (const bad of ['同場\n## summary\n假', 'a\rb', 'a\r\nb', '\n同場', '同場\n']) {
    assert.deepStrictEqual(
      parseContinuity({ status: 'ready', follows_shot_id: 'shot-01', scenetrans: bad }),
      { status: 'invalid', follows_shot_id: null, scenetrans: null }, JSON.stringify(bad))
  }
  assert.deepStrictEqual(parseContinuity({ status: 'ready', follows_shot_id: 'shot-01', scenetrans: 'a\tb' }).status, 'ready')
})

test('W3115：連戲草稿含內部換行＝錯誤；前後空白（含結尾換行）仍被 trim', () => {
  for (const bad of ['同場\n## summary', 'a\r\nb', '第一行\n第二行']) {
    const r = checkContinuityDraft('shot-01', bad, false)
    assert.deepStrictEqual(r.kind, 'error', JSON.stringify(bad))
    assert.deepStrictEqual(/換行|單行/.test(r.message), true)
  }
  assert.deepStrictEqual(checkContinuityDraft('shot-01', '同場\n', false),
    { kind: 'ok', value: { follows_shot_id: 'shot-01', scenetrans: '同場' } })
})

test('W3115：dialogue.ts 對 scenetrans 兩處皆傳 allowNewline=false，且註記禁換行', () => {
  const src = readFileSync(new URL('../src/lib/dialogue.ts', import.meta.url), 'utf8')
  assert.deepStrictEqual(src.includes('markupTextValid(r.scenetrans, MAX_SCENETRANS_CHARS, false)'), true)
  assert.deepStrictEqual(src.includes('markupTextValid(text, MAX_SCENETRANS_CHARS, false)'), true)
  assert.deepStrictEqual(/scenetrans[^\n]*禁換行|禁換行[^\n]*scenetrans/.test(src), true)
})
