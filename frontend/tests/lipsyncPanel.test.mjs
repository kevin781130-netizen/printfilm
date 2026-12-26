import assert from 'node:assert/strict'
import test from 'node:test'
import { runLipsyncTrigger } from '../src/features/director-console/lipsyncTrigger.ts'

const input = (over = {}) => ({
  shotId: 'shot-1', speakerId: 'hero', text: '你好', startMs: 0, endMs: 2000, audioTrackId: 'tts-1',
  ...over,
})

class ApiError extends Error {
  constructor(message, code, status, reason = '') {
    super(message)
    this.name = 'LipsyncApiError'
    this.code = code
    this.status = status
    this.reason = reason
  }
}

// ── owner gate：非擁有者／未知一律 denied 且零 trigger 呼叫 ─────────────────────

test('non-owner is denied with zero trigger calls', async () => {
  let calls = 0
  const out = await runLipsyncTrigger({
    isOwner: () => false,
    trigger: async () => { calls += 1; throw new Error('must not trigger') },
  }, input())
  assert.deepStrictEqual(out, { phase: 'denied', reason: 'NOT_OWNER' })
  assert.deepStrictEqual(calls, 0)
})

test('unknown ownership fails closed as denied with zero trigger calls', async () => {
  let calls = 0
  const out = await runLipsyncTrigger({
    isOwner: () => null,
    trigger: async () => { calls += 1; throw new Error('must not trigger') },
  }, input())
  assert.deepStrictEqual(out, { phase: 'denied', reason: 'OWNER_UNKNOWN' })
  assert.deepStrictEqual(calls, 0)
})

// ── 前置檢查：缺来源一律 rejected，不發請求 ─────────────────────────────────────

test('missing shot/speaker/dialogue/audio fail honestly without any call', async () => {
  let calls = 0
  const deps = { isOwner: () => true, trigger: async () => { calls += 1; throw new Error('must not trigger') } }
  const cases = [
    [{ ...input(), shotId: '  ' }, 'LIPSYNC_SHOT_ID_REQUIRED'],
    [{ ...input(), speakerId: '' }, 'LIPSYNC_SPEAKER_REQUIRED'],
    [{ ...input(), text: '' }, 'LIPSYNC_DIALOGUE_REQUIRED'],
    [{ ...input(), audioTrackId: '' }, 'LIPSYNC_AUDIO_REQUIRED'],
    [{ ...input(), endMs: 0 }, 'LIPSYNC_INVALID_INTERVAL'],
    [{ ...input(), startMs: 3000, endMs: 2000 }, 'LIPSYNC_INVALID_INTERVAL'],
    [{ ...input(), startMs: Number.NaN }, 'LIPSYNC_INVALID_INTERVAL'],
  ]
  for (const [over, code] of cases) {
    const out = await runLipsyncTrigger(deps, over)
    assert.deepStrictEqual(out.phase, 'rejected', JSON.stringify(over))
    assert.deepStrictEqual(out.code, code)
  }
  assert.deepStrictEqual(calls, 0)
})

// ── 後端裁決映射：rejected／not_available／processed／failed ───────────────────

test('backend 409/422 rejections pass stable codes through', async () => {
  const seen = []
  const deps = {
    isOwner: () => true,
    trigger: async (i) => { seen.push(i); throw new ApiError('no usable video', 'LIPSYNC_VIDEO_REQUIRED', 409) },
  }
  const out = await runLipsyncTrigger(deps, input())
  assert.deepStrictEqual(out, { phase: 'rejected', code: 'LIPSYNC_VIDEO_REQUIRED', message: 'no usable video' })
  assert.deepStrictEqual(seen.length, 1)

  const deps422 = {
    isOwner: () => true,
    trigger: async () => { throw new ApiError('no dialogue', 'LIPSYNC_NO_DIALOGUE', 422) },
  }
  const out2 = await runLipsyncTrigger(deps422, input())
  assert.deepStrictEqual(out2, { phase: 'rejected', code: 'LIPSYNC_NO_DIALOGUE', message: 'no dialogue' })
})

test('backend 503 is honest NOT AVAILABLE with reason, never processed', async () => {
  const deps = {
    isOwner: () => true,
    trigger: async () => { throw new ApiError('lipsync service is not available', 'LIPSYNC_NOT_AVAILABLE', 503, 'LIPSYNC_RUNNER_UNCONFIGURED') },
  }
  const out = await runLipsyncTrigger(deps, input())
  assert.deepStrictEqual(out, {
    phase: 'not_available',
    reason: 'LIPSYNC_RUNNER_UNCONFIGURED',
    message: 'lipsync service is not available',
  })
})

test('processed outcome carries output basenames only', async () => {
  const deps = {
    isOwner: () => true,
    trigger: async () => ({ status: 'processed', outputs: ['shot-1_hero_000_lipsync.mp4'] }),
  }
  const out = await runLipsyncTrigger(deps, input())
  assert.deepStrictEqual(out, { phase: 'processed', outputs: ['shot-1_hero_000_lipsync.mp4'] })
})

test('unexpected failures become failed, never silent success', async () => {
  const deps = {
    isOwner: () => true,
    trigger: async () => { throw new ApiError('boom', 'LIPSYNC_PROCESSING_FAILED', 500) },
  }
  const out = await runLipsyncTrigger(deps, input())
  assert.deepStrictEqual(out, { phase: 'failed', code: 'LIPSYNC_PROCESSING_FAILED', message: 'boom' })

  const depsNet = {
    isOwner: () => true,
    trigger: async () => { throw new Error('network down') },
  }
  const out2 = await runLipsyncTrigger(depsNet, input())
  assert.deepStrictEqual(out2.phase, 'failed')
})

// ── 源級守衛：owner gate 不得被常數旁路＋api 層接線核對 ────────────────────────

test('panel passes the real owner state and api wires the real endpoint', async () => {
  const { readFileSync } = await import('node:fs')
  const source = readFileSync(new URL('../src/features/director-console/LipsyncPanel.tsx', import.meta.url), 'utf8')
  assert.ok(!source.includes('isOwner: () => true'), 'constant-true owner bypass must not exist')
  // W2922 同款錨定：`isOwner` 後只容同行空白（space/tab）接 ,/}；任何後綴／跨行一律轉紅。
  assert.match(source, /isOwner:\s*\(\)\s*=>\s*isOwner[ \t]*[,}]/, 'runLipsyncTrigger call site must pass the bare real owner state on the same line (no suffix)')
  const state = readFileSync(new URL('../src/features/director-console/lipsyncTrigger.ts', import.meta.url), 'utf8')
  assert.doesNotMatch(state, /fetch\s*\(/, 'state machine must not call fetch directly (api layer owns requests)')
  const api = readFileSync(new URL('../src/api/lipsync.ts', import.meta.url), 'utf8')
  assert.ok(api.includes('/lipsync'), 'lipsync endpoint wired')
  assert.ok(api.includes("method: 'POST'"), 'trigger is a POST')
})