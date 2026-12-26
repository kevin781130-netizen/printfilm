import assert from 'node:assert/strict'
import test from 'node:test'
import {
  DIRECTOR_STEPS,
  canProceed,
  canStartBatch,
  initialGateState,
  parseDirectorScript,
  shotsFingerprint,
  step1Blockers,
  step2Blockers,
  whiteboxConfirmed,
} from '../src/lib/directorConsole.ts'

const shots = () => parseDirectorScript('# 開場\n賽車駛過舊街')
const step1Ok = (over = {}) => {
  const s = shots()
  return { ...initialGateState(s), turnaroundLocked: true, shotsConfirmedFingerprint: shotsFingerprint(s), ...over }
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
  const state = step1Ok({ turnaroundLocked: false })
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
  assert.equal(canStartBatch(allOk({ turnaroundLocked: false })), false)
  assert.equal(canStartBatch(allOk({ shotsConfirmedFingerprint: null })), false)
  assert.equal(canStartBatch(allOk({ whiteboxConfirmation: null })), false)
  assert.equal(canProceed('whitebox', allOk()), true)
  assert.equal(canProceed('generate', allOk()), false) // 最後一步沒有下一步
})
