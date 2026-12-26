import assert from 'node:assert/strict'
import test from 'node:test'
import {
  mapPipelineStages,
  runPipelineDashboard,
} from '../src/features/director-console/pipelineDashboard.ts'

const CANONICAL = ['pacing', 'motion', 'tts', 'upscale', 'rife', 'post', 'qc', 'deliver']

const noReport = () => ({ status: 'no_report', stages: CANONICAL, report: null })
const reported = (stages = CANONICAL, extra = {}) => ({
  status: 'reported',
  stages: CANONICAL,
  report: { stages, ok: true, burn_subtitles: false, recorded_at: '2026-12-26T00:00:00+00:00', ...extra },
})

function deps(over = {}) {
  const calls = { status: 0 }
  const base = {
    isOwner: () => true,
    status: async () => { calls.status += 1; return noReport() },
    sleep: async () => {},
    pollIntervalMs: 0,
    maxPolls: 5,
    ...over,
  }
  return { base, calls }
}

class ApiError extends Error {
  constructor(code) {
    super('stub failure')
    this.code = code
  }
}

// ── owner gate：非擁有者／未知一律 denied 且零 API 呼叫 ─────────────────────

test('non-owner is denied with zero API calls', async () => {
  const { base, calls } = deps()
  const outcome = await runPipelineDashboard({ ...base, isOwner: () => false })
  assert.deepStrictEqual(outcome, { phase: 'denied', reason: 'NOT_OWNER' })
  assert.deepStrictEqual(calls, { status: 0 })
})

test('unknown ownership fails closed as denied with zero API calls', async () => {
  const { base, calls } = deps()
  const outcome = await runPipelineDashboard({ ...base, isOwner: () => null })
  assert.deepStrictEqual(outcome, { phase: 'denied', reason: 'OWNER_UNKNOWN' })
  assert.deepStrictEqual(calls, { status: 0 })
})

// ── 缺資料如實 unverified（不假裝） ────────────────────────────────────────

test('once mode with no_report loads honestly and maps every stage unverified', async () => {
  const { base, calls } = deps()
  const outcome = await runPipelineDashboard(base)
  assert.deepStrictEqual(outcome.phase, 'loaded')
  assert.deepStrictEqual(outcome.view.status, 'no_report')
  assert.deepStrictEqual(calls.status, 1)
  const stages = mapPipelineStages(outcome.view)
  assert.deepStrictEqual(stages.map((s) => s.stage), CANONICAL)
  assert.ok(stages.every((s) => s.state === 'unverified'))
})

test('mapPipelineStages on a null view keeps the canonical 8 stages unverified', () => {
  const stages = mapPipelineStages(null)
  assert.deepStrictEqual(stages.map((s) => s.stage), CANONICAL)
  assert.ok(stages.every((s) => s.state === 'unverified'))
})

// ── 有報告：8 段映射（含 rife 跳過變體） ───────────────────────────────────

test('full report maps all 8 stages complete', async () => {
  const { base } = deps({ status: async () => reported() })
  const outcome = await runPipelineDashboard(base)
  assert.deepStrictEqual(outcome.phase, 'loaded')
  const stages = mapPipelineStages(outcome.view)
  assert.ok(stages.every((s) => s.state === 'complete'))
  assert.deepStrictEqual(stages.map((s) => s.stage), CANONICAL)
})

test('partial report marks completed stages complete and the rest pending', () => {
  const view = reported(['pacing', 'motion', 'tts', 'upscale', 'rife_skipped_already_24fps', 'post', 'qc'])
  const stages = mapPipelineStages(view)
  const byStage = Object.fromEntries(stages.map((s) => [s.stage, s]))
  for (const stage of ['pacing', 'motion', 'tts', 'upscale', 'post', 'qc']) {
    assert.deepStrictEqual(byStage[stage].state, 'complete', stage)
  }
  assert.deepStrictEqual(byStage.rife.state, 'complete')
  assert.ok(byStage.rife.note, 'rife skip variant must carry an honest note')
  assert.deepStrictEqual(byStage.deliver.state, 'pending')
})

// ── 失敗／逾時／取消：如實，不假裝完成 ────────────────────────────────────

test('status fetch error becomes failed with the stable code', async () => {
  const { base } = deps({ status: async () => { throw new ApiError('PIPELINE_REPORT_CORRUPT') } })
  const outcome = await runPipelineDashboard(base)
  assert.deepStrictEqual(outcome, {
    phase: 'failed',
    code: 'PIPELINE_REPORT_CORRUPT',
    message: 'stub failure',
  })
})

test('watch mode keeps polling until a report appears', async () => {
  const views = [noReport(), noReport(), reported()]
  let i = 0
  const { base, calls } = deps({ watch: true, status: async () => { calls.status += 1; return views[Math.min(i++, views.length - 1)] } })
  const outcome = await runPipelineDashboard(base)
  assert.deepStrictEqual(outcome.phase, 'loaded')
  assert.deepStrictEqual(outcome.view.status, 'reported')
  assert.deepStrictEqual(calls.status, 3)
})

test('watch mode without any report becomes timeout, never loaded', async () => {
  const { base, calls } = deps({ watch: true, maxPolls: 4 })
  const outcome = await runPipelineDashboard(base)
  assert.deepStrictEqual(outcome, { phase: 'timeout' })
  assert.deepStrictEqual(calls.status, 4)
})

test('shouldStop during watch becomes cancelled (honest, not completed)', async () => {
  let polls = 0
  const { base } = deps({
    watch: true,
    status: async () => { polls += 1; return noReport() },
    shouldStop: () => polls >= 2,
  })
  const outcome = await runPipelineDashboard(base)
  assert.deepStrictEqual(outcome, { phase: 'cancelled' })
})

// ── 源級守衛：director-console 功能檔不得含寫入呼叫（目錄守衛同款規則） ────

test('pipeline dashboard feature modules contain no write-call literals', async () => {
  const { readFileSync } = await import('node:fs')
  for (const name of ['pipelineDashboard.ts', 'PipelineDashboardPanel.tsx']) {
    const source = readFileSync(new URL(`../src/features/director-console/${name}`, import.meta.url), 'utf8')
    assert.doesNotMatch(source, /method:\s*['"`](POST|PUT|PATCH|DELETE)['"`]/, name)
    assert.doesNotMatch(source, /fetch\s*\(/, name)
  }
})

// ── 源級守衛：owner gate 不得被常數旁路（tsx 無法被 node 載入，改掃原始碼）──

test('panel passes the real owner state to runPipelineDashboard (no constant-true bypass)', async () => {
  const { readFileSync } = await import('node:fs')
  const source = readFileSync(new URL('../src/features/director-console/PipelineDashboardPanel.tsx', import.meta.url), 'utf8')
  assert.ok(!source.includes('isOwner: () => true'), 'constant-true owner bypass must not exist')
  // W2915 P2／W2919 P3：錨定結尾且限同行——`isOwner` 後只容同行空白（space/tab）
  // 接 ,/}；`?? true`／`|| true`／`?? false` 與換行續寫（如 `isOwner` 換行後 `?? true`）一律轉紅。
  assert.match(source, /isOwner:\s*\(\)\s*=>\s*isOwner[ \t]*[,}\r]/, 'runPipelineDashboard call site must pass the bare real owner state on the same line (no suffix)')
})