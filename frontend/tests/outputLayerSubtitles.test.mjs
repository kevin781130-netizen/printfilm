import assert from 'node:assert/strict'
import test from 'node:test'
import { readFileSync } from 'node:fs'
import { runOutputLayer } from '../src/features/director-console/outputLayer.ts'

// W7：字幕決策（subtitle_mode／sidecar_format）併入輸出層契約——狀態機層。
const JOB = 'a'.repeat(32)
const SUBS = {
  mode: 'sidecar',
  formats: ['srt', 'vtt'],
  files: [
    { name: 'master.srt', format: 'srt', cue_count: 3 },
    { name: 'master.vtt', format: 'vtt', cue_count: 3 },
  ],
  cue_count: 3,
  shots_without_cues: 1,
}
const completed = (over = {}) => ({
  batch_job_id: JOB, status: 'completed', shot_count: 2,
  handoff: { file: 'cutpilot_handoff.json', shot_count: 2 }, ...over,
})

function deps(over = {}) {
  const calls = { trigger: [], status: 0 }
  const base = {
    isOwner: () => true,
    trigger: async (id, options) => { calls.trigger.push([id, options]) },
    status: async () => { calls.status += 1; return completed({ subtitles: SUBS }) },
    sleep: async () => {},
    pollIntervalMs: 0,
    maxPolls: 3,
    ...over,
  }
  return { base, calls }
}

class ApiError extends Error {
  constructor(code, status = 409) {
    super('stub failure')
    this.code = code
    this.status = status
  }
}

test('subtitle options are passed to the trigger and artifacts reported on completion', async () => {
  const { base, calls } = deps()
  const outcome = await runOutputLayer(base, JOB, { subtitleMode: 'sidecar', sidecarFormat: 'both' })
  assert.deepStrictEqual(outcome.phase, 'completed')
  assert.deepStrictEqual(outcome.subtitles, SUBS)
  assert.deepStrictEqual(calls.trigger, [[JOB, { subtitleMode: 'sidecar', sidecarFormat: 'both' }]])
})

test('without options the trigger gets no subtitle options and a status without subtitles adds no field', async () => {
  const { base, calls } = deps({ status: async () => completed() })
  const outcome = await runOutputLayer(base, JOB)
  assert.deepStrictEqual(outcome.phase, 'completed')
  assert.ok(!('subtitles' in outcome))
  assert.deepStrictEqual(calls.trigger, [[JOB, undefined]])
})

test('invalid subtitle mode or format fails closed before any API call', async () => {
  for (const options of [
    { subtitleMode: 'ass' }, { subtitleMode: 'SIDECAR' }, { subtitleMode: '' },
    { subtitleMode: 'sidecar', sidecarFormat: 'ass' }, { subtitleMode: 'sidecar', sidecarFormat: 'SRT' },
  ]) {
    const { base, calls } = deps()
    const outcome = await runOutputLayer(base, JOB, options)
    assert.deepStrictEqual(outcome, { phase: 'failed', code: 'SUBTITLE_OPTIONS_INVALID', message: 'invalid subtitle options' })
    assert.deepStrictEqual(calls.trigger, [])
    assert.deepStrictEqual(calls.status, 0)
  }
})

test('non-owner is still denied with zero calls even with subtitle options', async () => {
  const { base, calls } = deps({ isOwner: () => false })
  const outcome = await runOutputLayer(base, JOB, { subtitleMode: 'sidecar' })
  assert.deepStrictEqual(outcome, { phase: 'denied', reason: 'NOT_OWNER' })
  assert.deepStrictEqual(calls.trigger, [])
})

test('missing track, invalid track and unavailable burn become unverified (never completed)', async () => {
  for (const code of ['SUBTITLE_TRACK_MISSING', 'SUBTITLE_TRACK_INVALID', 'SUBTITLE_BURN_UNAVAILABLE']) {
    const { base, calls } = deps({ trigger: async () => { throw new ApiError(code) } })
    const outcome = await runOutputLayer(base, JOB, { subtitleMode: 'sidecar' })
    assert.deepStrictEqual(outcome, { phase: 'unverified', code })
    assert.deepStrictEqual(calls.status, 0)
  }
})

test('a completed job with an empty subtitle list for sidecar mode is reported as is (no invented files)', async () => {
  const empty = { mode: 'none', formats: [], files: [], cue_count: 0, shots_without_cues: 0 }
  const { base } = deps({ status: async () => completed({ subtitles: empty }) })
  const outcome = await runOutputLayer(base, JOB, { subtitleMode: 'none' })
  assert.deepStrictEqual(outcome.subtitles, empty)
})

// ── 源級守衛（tsx 無法被 node 載入）──────────────────────────────────────

test('panel exposes the four subtitle modes and forwards options to the API', async () => {
  const panel = readFileSync(new URL('../src/features/director-console/OutputLayerPanel.tsx', import.meta.url), 'utf8')
  for (const mode of ['none', 'sidecar', 'burn', 'both']) {
    assert.ok(panel.includes(`value="${mode}"`), `panel lacks subtitle mode ${mode}`)
  }
  for (const fmt of ['srt', 'vtt', 'both']) {
    assert.ok(panel.includes(`value="${fmt}"`), `panel lacks sidecar format ${fmt}`)
  }
  assert.match(panel, /triggerOutputLayer\(projectId,\s*batchPlan\.batchJobId,\s*options\)/)
  assert.ok(panel.includes('outcome.subtitles'), 'panel must render the subtitle artifact status')
})

test('api module sends subtitle fields only when options are given', async () => {
  const api = readFileSync(new URL('../src/api/outputLayer.ts', import.meta.url), 'utf8')
  assert.match(api, /if \(options\?\.subtitleMode !== undefined\) body\.subtitle_mode = options\.subtitleMode/)
  assert.match(api, /if \(options\?\.sidecarFormat !== undefined\) body\.sidecar_format = options\.sidecarFormat/)
  assert.match(api, /const body: Record<string, unknown> = \{ batch_job_id: batchJobId \}/)
})
