import assert from 'node:assert/strict'
import test from 'node:test'
import { runOutputLayer } from '../src/features/director-console/outputLayer.ts'

const JOB = 'a'.repeat(32)

const okStatus = (over = {}) => ({ batch_job_id: JOB, status: 'running', ...over })

function deps(over = {}) {
  const calls = { trigger: 0, status: 0 }
  const base = {
    isOwner: () => true,
    trigger: async () => { calls.trigger += 1 },
    status: async () => { calls.status += 1; return okStatus() },
    sleep: async () => {},
    pollIntervalMs: 0,
    maxPolls: 5,
    ...over,
  }
  return { base, calls }
}

class ApiError extends Error {
  constructor(code, status = 409) {
    super(`stub failure`)
    this.code = code
    this.status = status
  }
}

// ── owner gate：非擁有者／未知一律 denied 且零 API 呼叫 ─────────────────────

test('non-owner is denied with zero API calls', async () => {
  const { base, calls } = deps()
  const outcome = await runOutputLayer({ ...base, isOwner: () => false }, JOB)
  assert.deepStrictEqual(outcome.phase, 'denied')
  assert.deepStrictEqual(outcome.reason, 'NOT_OWNER')
  assert.deepStrictEqual(calls.trigger, 0)
  assert.deepStrictEqual(calls.status, 0)
})

test('unknown ownership fails closed as denied with zero API calls', async () => {
  const { base, calls } = deps()
  const outcome = await runOutputLayer({ ...base, isOwner: () => null }, JOB)
  assert.deepStrictEqual(outcome.phase, 'denied')
  assert.deepStrictEqual(outcome.reason, 'OWNER_UNKNOWN')
  assert.deepStrictEqual(calls.trigger, 0)
  assert.deepStrictEqual(calls.status, 0)
})

// ── 觸發被拒：產物未就緒/不適用 → unverified，不假裝成功、不輪詢 ────────────

test('trigger rejection SHOT_VIDEOS_UNAVAILABLE becomes unverified without polling', async () => {
  const { base, calls } = deps({ trigger: async () => { calls.trigger += 1; throw new ApiError('SHOT_VIDEOS_UNAVAILABLE') } })
  const outcome = await runOutputLayer(base, JOB)
  assert.deepStrictEqual(outcome.phase, 'unverified')
  assert.deepStrictEqual(outcome.code, 'SHOT_VIDEOS_UNAVAILABLE')
  assert.deepStrictEqual(calls.status, 0)
})

test('burned plan (OUTPUT_NOT_APPLICABLE_BURNED) becomes unverified', async () => {
  const { base } = deps({ trigger: async () => { throw new ApiError('OUTPUT_NOT_APPLICABLE_BURNED') } })
  const outcome = await runOutputLayer(base, JOB)
  assert.deepStrictEqual(outcome.phase, 'unverified')
  assert.deepStrictEqual(outcome.code, 'OUTPUT_NOT_APPLICABLE_BURNED')
})

test('OUTPUT_JOB_ACTIVE / OUTPUT_JOB_COMPLETED become unverified (honest, not failed)', async () => {
  for (const code of ['OUTPUT_JOB_ACTIVE', 'OUTPUT_JOB_COMPLETED']) {
    const { base } = deps({ trigger: async () => { throw new ApiError(code) } })
    const outcome = await runOutputLayer(base, JOB)
    assert.deepStrictEqual(outcome.phase, 'unverified')
    assert.deepStrictEqual(outcome.code, code)
  }
})

test('trigger without a stable code becomes failed (network-level error)', async () => {
  const { base } = deps({ trigger: async () => { throw new Error('network down') } })
  const outcome = await runOutputLayer(base, JOB)
  assert.deepStrictEqual(outcome.phase, 'failed')
  assert.deepStrictEqual(outcome.code, 'OUTPUT_LAYER_REQUEST_FAILED')
})

// ── 正向閉環：觸發 → 輪詢 → completed ──────────────────────────────────────

test('completed flow reports shot count and handoff file', async () => {
  const states = [okStatus(), okStatus(), okStatus({ status: 'completed', shot_count: 3, handoff: { file: 'cutpilot_handoff.json', shot_count: 3 } })]
  let i = 0
  const { base, calls } = deps({ status: async () => { calls.status += 1; return states[Math.min(i++, states.length - 1)] } })
  const outcome = await runOutputLayer(base, JOB)
  assert.deepStrictEqual(outcome.phase, 'completed')
  assert.deepStrictEqual(outcome.shotCount, 3)
  assert.deepStrictEqual(outcome.handoffFile, 'cutpilot_handoff.json')
  assert.deepStrictEqual(calls.trigger, 1)
  assert.deepStrictEqual(calls.status, 3)
})

// ── 失敗終態：後端 reported failed ─────────────────────────────────────────

test('failed job state becomes failed with stable code and safe message', async () => {
  const { base } = deps({
    status: async () => okStatus({ status: 'failed', code: 'CONCAT_MISSING', message: 'some shot video files are missing' }),
  })
  const outcome = await runOutputLayer(base, JOB)
  assert.deepStrictEqual(outcome.phase, 'failed')
  assert.deepStrictEqual(outcome.code, 'CONCAT_MISSING')
  assert.deepStrictEqual(outcome.message, 'some shot video files are missing')
})

// ── 逾時/取消：如實回報，不視為完成 ────────────────────────────────────────

test('always-running job becomes timeout, never completed', async () => {
  const { base, calls } = deps({ maxPolls: 4 })
  const outcome = await runOutputLayer(base, JOB)
  assert.deepStrictEqual(outcome.phase, 'timeout')
  assert.deepStrictEqual(calls.status, 4)
})

test('shouldStop during polling becomes cancelled (backend job may still run)', async () => {
  let polls = 0
  const { base } = deps({
    status: async () => { polls += 1; return okStatus() },
    shouldStop: () => polls >= 2,
  })
  const outcome = await runOutputLayer(base, JOB)
  assert.deepStrictEqual(outcome.phase, 'cancelled')
})

test('transient status errors are retried, then completion still reported', async () => {
  let attempts = 0
  const { base } = deps({
    status: async () => {
      attempts += 1
      if (attempts <= 2) throw new Error('transient')
      return okStatus({ status: 'completed', shot_count: 2, handoff: { file: 'cutpilot_handoff.json', shot_count: 2 } })
    },
    maxPolls: 6,
  })
  const outcome = await runOutputLayer(base, JOB)
  assert.deepStrictEqual(outcome.phase, 'completed')
  assert.deepStrictEqual(attempts, 3)
})

// ── 源級守衛：director-console 功能檔不得含寫入呼叫（目錄守衛同款規則） ────

test('outputLayer feature module contains no write-call literals', async () => {
  const { readFileSync } = await import('node:fs')
  const source = readFileSync(new URL('../src/features/director-console/outputLayer.ts', import.meta.url), 'utf8')
  assert.doesNotMatch(source, /method:\s*['"`](POST|PUT|PATCH|DELETE)['"`]/)
  assert.doesNotMatch(source, /fetch\s*\(/)
})

// ── 源級守衛：owner gate 不得被常數旁路（tsx 無法被 node 載入，改掃原始碼）──

test('panel passes the real owner state to runOutputLayer (no constant-true bypass)', async () => {
  const { readFileSync } = await import('node:fs')
  const source = readFileSync(new URL('../src/features/director-console/OutputLayerPanel.tsx', import.meta.url), 'utf8')
  assert.ok(!source.includes('isOwner: () => true'), 'constant-true owner bypass must not exist')
  // W2915 P2／W2919 P3：錨定結尾且限同行——`isOwner` 後只容同行空白（space/tab）
  // 接 ,/}；`?? true`／`|| true`／`?? false` 與換行續寫（如 `isOwner` 換行後 `?? true`）一律轉紅。
  assert.match(source, /isOwner:\s*\(\)\s*=>\s*isOwner[ \t]*[,}\r]/, 'runOutputLayer call site must pass the bare real owner state on the same line (no suffix)')
})