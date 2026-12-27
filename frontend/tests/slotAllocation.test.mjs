import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { SLOT_LIMITS, parseSlotView, slotSummary } from '../src/lib/slotAllocation.ts'

const it = (kind, role, ref, primary = false) => ({ kind, role, ref, primary })
const alloc = (pictures, videos = [], audios = [], log = []) => ({ pictures, videos, audios, decision_log: log, counts: {}, limits: {} })
const ready = alloc([it('picture', 'face_lock', 'h.png', true), it('picture', 'scene_anchor', 'p.png')], [it('video', 'tail_bridge', 'v.mp4')], [it('audio', 'voice', 'a.wav')])

test('上限常數＝9/3/3、視覺 12、參考 15、輸入鍵 18', () => {
  assert.deepStrictEqual(SLOT_LIMITS, { pictures: 9, videos: 3, audios: 3, visual: 12, reference: 15, input_keys: 18 })
})

test('parseSlotView：缺少／not_built 誠實回 not_built', () => {
  for (const raw of [null, undefined, 3, 'x']) assert.deepStrictEqual(parseSlotView(raw), { status: 'not_built', allocation: null })
  assert.deepStrictEqual(parseSlotView({ status: 'not_built', allocation: null }), { status: 'not_built', allocation: null })
})

test('parseSlotView：ready 重算計數（不信任後端 counts）', () => {
  const v = parseSlotView({ status: 'ready', allocation: ready })
  assert.deepStrictEqual(v.status, 'ready')
  assert.deepStrictEqual(v.allocation.counts, { pictures: 2, videos: 1, audios: 1, visual: 3, reference: 4 })
})

test('parseSlotView：損壞／超限／矛盾一律 invalid（fail-closed）', () => {
  const nine = Array.from({ length: 10 }, (_, i) => it('picture', 'style', `s${i}.png`))
  const bad = [
    { status: 'ready' }, { status: 'ready', allocation: null }, { status: 'weird', allocation: ready },
    { status: 'ready', allocation: alloc(nine) },
    { status: 'ready', allocation: alloc(ready.pictures, Array.from({ length: 4 }, (_, i) => it('video', 'motion_demo', `v${i}`))) },
    { status: 'ready', allocation: alloc(ready.pictures, [], Array.from({ length: 4 }, (_, i) => it('audio', 'ambient', `a${i}`))) },
    { status: 'ready', allocation: alloc([it('picture', 'voice', 'x')]) },
    { status: 'ready', allocation: alloc([it('video', 'style', 'x')]) },
    { status: 'ready', allocation: alloc([it('picture', 'style', '')]) },
    { status: 'ready', allocation: alloc([it('picture', 'style', 'x', true)]) },
    { status: 'ready', allocation: alloc([{ kind: 'picture', role: 'style', ref: 'x' }]) },
    { status: 'ready', allocation: alloc(ready.pictures, [], [], [{ ref: 'x', kind: 'picture', role: 'style', reason: 'SLOT_DEGRADED_OVER_LIMIT' }]) },
    { status: 'degraded', allocation: ready },
    { status: 'degraded', allocation: alloc(ready.pictures, [], [], [{ ref: 'x', kind: 'picture', role: 'style', reason: 'OTHER' }]) },
    { status: 'degraded', allocation: { ...ready, decision_log: 'x' } },
  ]
  for (const raw of bad) assert.deepStrictEqual(parseSlotView(raw).status, 'invalid', JSON.stringify(raw).slice(0, 120))
})

test('parseSlotView：degraded 須有決策紀錄且一致', () => {
  const log = [{ ref: 's.png', kind: 'picture', role: 'style', reason: 'SLOT_DEGRADED_OVER_LIMIT' }]
  const v = parseSlotView({ status: 'degraded', allocation: alloc(ready.pictures, [], [], log) })
  assert.deepStrictEqual(v.status, 'degraded')
  assert.deepStrictEqual(v.allocation.decision_log, log)
})

test('slotSummary：三種狀態文字', () => {
  assert.match(slotSummary(parseSlotView(null)), /尚未建立/)
  assert.match(slotSummary(parseSlotView({ status: 'bad' })), /損壞/)
  assert.match(slotSummary(parseSlotView({ status: 'ready', allocation: ready })), /圖 2\/9・影 1\/3・音 1\/3（視覺 3\/12、參考 4\/15）/)
  const log = [{ ref: 's.png', kind: 'picture', role: 'style', reason: 'SLOT_DEGRADED_OVER_LIMIT' }]
  assert.match(slotSummary(parseSlotView({ status: 'degraded', allocation: alloc(ready.pictures, [], [], log) })), /已降級砍除 1 項/)
})

test('ProductionPanel 接上 SlotAllocationPanel（原始碼守衛）', () => {
  const panel = readFileSync(new URL('../src/features/printfilm-studio/production/ProductionPanel.tsx', import.meta.url), 'utf8')
  assert.ok(panel.includes("import { SlotAllocationPanel } from './SlotAllocationPanel'"))
  assert.ok(panel.includes('<SlotAllocationPanel raw={shot.reference_slots} />'))
  const sub = readFileSync(new URL('../src/features/printfilm-studio/production/SlotAllocationPanel.tsx', import.meta.url), 'utf8')
  assert.ok(sub.includes('parseSlotView(raw)') && !sub.includes('dangerouslySetInnerHTML'))
})
