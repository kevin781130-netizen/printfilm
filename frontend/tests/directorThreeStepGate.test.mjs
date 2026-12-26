import assert from 'node:assert/strict'
import test from 'node:test'
import {
  DIRECTOR_STEPS,
  canProceed,
  canStartBatch,
  createScopedRequestGuard,
  initialGateState,
  parseDirectorScript,
  shotsFingerprint,
  step1Blockers,
  step2Blockers,
  turnaroundAllLocked,
  whiteboxConfirmed,
  withTurnaroundLock,
  withoutTurnaroundLock,
} from '../src/lib/directorConsole.ts'

const shots = () => parseDirectorScript('# 開場\n賽車駛過舊街')
const step1Ok = (over = {}) => {
  const s = shots()
  return {
    ...initialGateState(s),
    turnaroundCharacterIds: ['7'],
    turnaroundLocks: { 7: 'hash7' },
    shotsConfirmedFingerprint: shotsFingerprint(s),
    ...over,
  }
}
const allOk = (over = {}) => {
  const s = step1Ok()
  return {
    ...s,
    whiteboxConfirmation: { fingerprint: shotsFingerprint(s.shots), revision: 0, mode: 'skipped' },
    ...over,
  }
}

test('flow has exactly three steps in order', () => {
  assert.deepEqual(DIRECTOR_STEPS.map((s) => s.key), ['confirm', 'whitebox', 'generate'])
})

test('unconfirmed turnaround blocks step 1 even when shots are confirmed', () => {
  const state = step1Ok({ turnaroundLocks: {} })
  assert.deepEqual(step1Blockers(state), ['TURNAROUND_UNLOCKED'])
  assert.equal(canProceed('confirm', state), false)
})

test('unconfirmed shots block step 1; confirmation is invalidated by any edit', () => {
  const fresh = { ...step1Ok(), shotsConfirmedFingerprint: null }
  assert.ok(step1Blockers(fresh).includes('SHOTS_UNCONFIRMED'))
  const ok = step1Ok()
  assert.equal(canProceed('confirm', ok), true)
  const edited = { ...ok, shots: ok.shots.map((s, i) => (i === 0 ? { ...s, durationSec: 9 } : s)) }
  assert.ok(step1Blockers(edited).includes('SHOTS_UNCONFIRMED'))
  const reworded = { ...ok, shots: ok.shots.map((s, i) => (i === 0 ? { ...s, narration: 'x' } : s)) }
  assert.equal(canProceed('confirm', reworded), false)
  const deselected = { ...ok, shots: ok.shots.map((s, i) => (i === 0 ? { ...s, selected: false } : s)) }
  assert.equal(canProceed('confirm', deselected), false)
})

test('empty / fully deselected / invalid-duration shots are blocked', () => {
  assert.deepEqual(step1Blockers(initialGateState([])), ['NO_SHOTS'])
  const none = initialGateState(shots().map((s) => ({ ...s, selected: false })))
  assert.deepEqual(step1Blockers(none), ['NO_SELECTED_SHOT'])
  for (const bad of [0, -1, Number.NaN, Infinity, '5', null]) {
    const s = step1Ok()
    const state = { ...s, shots: s.shots.map((x, i) => (i === 0 ? { ...x, durationSec: bad } : x)) }
    assert.ok(step1Blockers(state).includes('INVALID_DURATION'), String(bad))
    assert.equal(canStartBatch({ ...state, shotsConfirmedFingerprint: shotsFingerprint(state.shots) }), false)
  }
})

test('unconfirmed whitebox blocks step 2 and step 3', () => {
  const state = step1Ok()
  assert.deepEqual(step2Blockers(state), ['WHITEBOX_UNCONFIRMED'])
  assert.equal(canProceed('whitebox', state), false)
  assert.equal(canStartBatch(state), false)
})

test('whitebox confirmation is bound to shot fingerprint and whitebox revision', () => {
  const ok = allOk()
  assert.equal(whiteboxConfirmed(ok), true)
  assert.equal(whiteboxConfirmed({ ...ok, whiteboxRevision: 1 }), false) // 重新生成白模後須重新確認
  const edited = { ...ok, shots: ok.shots.map((s, i) => (i === 0 ? { ...s, durationSec: 8 } : s)) }
  assert.equal(whiteboxConfirmed(edited), false)
})

test('whitebox mode requires a real preview; skipped mode is an explicit human choice', () => {
  const s = step1Ok()
  const whitebox = { fingerprint: shotsFingerprint(s.shots), revision: 0, mode: 'whitebox' }
  assert.equal(whiteboxConfirmed({ ...s, whiteboxConfirmation: whitebox, whiteboxHasPreview: false }), false)
  assert.equal(whiteboxConfirmed({ ...s, whiteboxConfirmation: whitebox, whiteboxHasPreview: true }), true)
  assert.equal(whiteboxConfirmed({ ...s, whiteboxConfirmation: { ...whitebox, mode: 'bogus' }, whiteboxHasPreview: true }), false)
})

test('batch button enables only when step 1 and step 2 are both confirmed and nothing is running', () => {
  assert.equal(canStartBatch(allOk()), true)
  assert.equal(canStartBatch(allOk(), true), false)
  assert.equal(canStartBatch(allOk({ turnaroundLocks: {} })), false)
  assert.equal(canStartBatch(allOk({ shotsConfirmedFingerprint: null })), false)
  assert.equal(canStartBatch(allOk({ whiteboxConfirmation: null })), false)
  assert.equal(canProceed('whitebox', allOk()), true)
  assert.equal(canProceed('generate', allOk()), false) // 最後一步沒有下一步
})

// ---- FIX1 P1：重生後鎖定必須失效 ----
test('regenerating a locked character clears its lock and the gate closes until it is re-locked', () => {
  const ok = step1Ok()
  assert.equal(canProceed('confirm', ok), true)
  const afterRegen = { ...ok, turnaroundLocks: withoutTurnaroundLock(ok.turnaroundLocks, '7') }
  assert.deepEqual(step1Blockers(afterRegen), ['TURNAROUND_UNLOCKED'])
  assert.equal(canProceed('confirm', afterRegen), false)
  const full = allOk()
  assert.equal(canStartBatch(full), true)
  assert.equal(canStartBatch({ ...full, turnaroundLocks: withoutTurnaroundLock(full.turnaroundLocks, '7') }), false)
  const relocked = { ...afterRegen, turnaroundLocks: withTurnaroundLock(afterRegen.turnaroundLocks, '7', 'hash7b') }
  assert.equal(canProceed('confirm', relocked), true)
})

// ---- FIX1 P2-2：依角色追蹤 ----
test('multi-character projects need every character locked', () => {
  const base = step1Ok({ turnaroundCharacterIds: ['1', '2', '3'], turnaroundLocks: { 1: 'a' } })
  assert.equal(turnaroundAllLocked(base), false)
  assert.equal(canProceed('confirm', base), false)
  const two = { ...base, turnaroundLocks: withTurnaroundLock(withTurnaroundLock(base.turnaroundLocks, '2', 'b'), '3', '') }
  assert.equal(turnaroundAllLocked(two), false) // 空 hash 不算
  const all = { ...base, turnaroundLocks: { 1: 'a', 2: 'b', 3: 'c' } }
  assert.equal(canProceed('confirm', all), true)
  // 單一角色重生只讓該角色失效
  const regen2 = { ...all, turnaroundLocks: withoutTurnaroundLock(all.turnaroundLocks, '2') }
  assert.equal(turnaroundAllLocked(regen2), false)
  assert.deepEqual(Object.keys(regen2.turnaroundLocks), ['1', '3'])
})

test('unknown / empty character list and inherited keys never count as locked', () => {
  assert.equal(turnaroundAllLocked({ turnaroundCharacterIds: [], turnaroundLocks: { 1: 'a' } }), false)
  assert.equal(turnaroundAllLocked({ turnaroundCharacterIds: ['1'], turnaroundLocks: {} }), false)
  assert.equal(turnaroundAllLocked({ turnaroundCharacterIds: ['toString'], turnaroundLocks: {} }), false)
  assert.equal(turnaroundAllLocked({ turnaroundCharacterIds: ['constructor'], turnaroundLocks: {} }), false)
  assert.equal(turnaroundAllLocked({ turnaroundCharacterIds: [''], turnaroundLocks: { '': 'x' } }), false)
  assert.equal(turnaroundAllLocked({ turnaroundCharacterIds: ['1'], turnaroundLocks: { 1: 5 } }), false)
  assert.equal(turnaroundAllLocked({ turnaroundCharacterIds: null, turnaroundLocks: {} }), false)
  assert.deepEqual(withTurnaroundLock({ 1: 'a' }, '', 'h'), { 1: 'a' })
  assert.deepEqual(withTurnaroundLock({ 1: 'a' }, '2', ''), { 1: 'a' })
  const locks = { 1: 'a' }
  withoutTurnaroundLock(locks, '1')
  assert.deepEqual(locks, { 1: 'a' }) // 不可變
})

// ---- FIX1 P2-1：專案切換時丟棄舊回應 ----
test('scoped request guard drops responses from a previous project or an older request', () => {
  const g = createScopedRequestGuard()
  const t1 = g.begin(1)
  assert.equal(g.isCurrent(t1, 1), true)
  assert.equal(g.isCurrent(t1, 2), false) // 目前專案已不是 1
  g.invalidate(2) // 專案切換
  assert.equal(g.isCurrent(t1, 1), false)
  assert.equal(g.isCurrent(t1, 2), false)
  const t2 = g.begin(2)
  const t3 = g.begin(2) // 後發請求使前一個失效
  assert.equal(g.isCurrent(t2, 2), false)
  assert.equal(g.isCurrent(t3, 2), true)
  assert.equal(g.isCurrent(g.begin(null), null), true)
})

test('TurnaroundPreviewPanel clears the lock synchronously before any await on regenerate', async () => {
  const { readFileSync } = await import('node:fs')
  const src = readFileSync(new URL('../src/features/director-console/TurnaroundPreviewPanel.tsx', import.meta.url), 'utf8')
  const body = src.slice(src.indexOf('const onRegenerate = async () => {'), src.indexOf('const onConfirmRegenerate'))
  const invalidate = body.indexOf('onTurnaroundInvalidated?.(projectId, active.assetId)')
  assert.ok(invalidate > 0, 'onRegenerate must notify the parent')
  assert.ok(invalidate < body.indexOf('await '), 'must happen before the first await')
  assert.match(body, /setLock\(idleLock\(\)\)/)
  const confirm = src.slice(src.indexOf('const onConfirmRegenerate'), src.indexOf('const onCancelRegenerate'))
  assert.match(confirm, /onTurnaroundInvalidated\?\.\(projectId, active\.assetId\)/)
  assert.match(src, /onBackendLocked\?\.\(projectId, active\.assetId, result\.lock_hash\)/)
})
