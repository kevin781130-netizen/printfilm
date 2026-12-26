import assert from 'node:assert/strict'
import test from 'node:test'
import {
  assessShotBlocking,
  verdictFor,
  defaultDecision,
  buildBatchRequest,
  VERDICT_BY_LEVEL,
} from '../src/lib/shotBlocking.ts'
import { initialGateState, parseDirectorScript, shotsFingerprint } from '../src/lib/directorConsole.ts'

test('三態對齊：recommended→WHITEBOX、ambiguous→REVIEW、skippable→SKIP', () => {
  assert.deepEqual(VERDICT_BY_LEVEL, { recommended: 'WHITEBOX', ambiguous: 'REVIEW', skippable: 'SKIP' })
  assert.deepStrictEqual(verdictFor('recommended'), 'WHITEBOX')
  assert.deepStrictEqual(verdictFor('ambiguous'), 'REVIEW')
  assert.deepStrictEqual(verdictFor('skippable'), 'SKIP')
})

test('評估結果附帶規範判定詞彙（與後端 director-blocking-judge 同詞彙）', () => {
  const motion = assessShotBlocking({ narration: '賽車追逐穿越街頭', visual: 'tracking shot' })
  assert.deepStrictEqual(motion.verdict, 'WHITEBOX')
  const still = assessShotBlocking({ narration: '特寫靜止凝視', visual: 'close-up' })
  assert.deepStrictEqual(still.verdict, 'SKIP')
  const unsure = assessShotBlocking({ narration: '他看著遠方', visual: '' })
  assert.deepStrictEqual(unsure.verdict, 'REVIEW')
})

test('預設決策不因三態改名而改變（保守：僅明確靜態才 skip）', () => {
  assert.deepStrictEqual(defaultDecision({ level: 'skippable', verdict: 'SKIP', reasons: [] }), 'skip')
  assert.deepStrictEqual(defaultDecision({ level: 'recommended', verdict: 'WHITEBOX', reasons: [] }), 'use')
  assert.deepStrictEqual(defaultDecision({ level: 'ambiguous', verdict: 'REVIEW', reasons: [] }), 'use')
})

test('batch request 組裝在改名後維持後端契約（回歸釘住）', () => {
  const shots = parseDirectorScript('# 開場\n賽車駛過街頭')
  const state = {
    ...initialGateState(shots),
    turnaroundCharacterIds: ['hero'],
    turnaroundLocks: { hero: 'lock-hash-1' },
    shotsConfirmedFingerprint: shotsFingerprint(shots),
    whiteboxConfirmation: { mode: 'skipped', fingerprint: shotsFingerprint(shots), revision: 0 },
  }
  const built = buildBatchRequest(state, { burnSubtitles: true, blockingJobId: null, decisions: {} })
  assert.deepStrictEqual(built.ok, true)
  assert.deepEqual(built.body.shots.map((s) => s.blocking), ['skip', 'skip'])
})
