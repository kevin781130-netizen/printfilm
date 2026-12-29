import assert from 'node:assert/strict'
import test from 'node:test'

import {
  H3_VIDEO_MODEL_ID,
  buildRunPayload,
  dispatchShotVideos,
  eligibleShots,
} from '../src/lib/shotVideoDispatch.ts'

const shot = (no, extra = {}) => ({ id: no * 10, shot_no: no, duration: 5, video_prompt: `p${no}`, video_url: null, ...extra })
const opts = { ratio: '16:9', resolution: '480p' }

function deps(over = {}) {
  const events = []
  return {
    events,
    run: async (p) => ({ kind: 'video', urls: [], status: 'queued', task_id: `task-${p.prompt}` }),
    poll: async (id) => ({ kind: 'video', status: 'succeeded', urls: [`/v/${id}.mp4`] }),
    sleep: async () => {},
    onUpdate: (s) => events.push({ ...s }),
    pollMs: 1, maxPolls: 5,
    ...over,
  }
}

test('payload: t2v, H3 model id, duration seconds, never any manifest/lora/video_mode/files', () => {
  const p = buildRunPayload(shot(1, { duration: 4.6 }), opts)
  assert.equal(p.toolId, 't2v')
  assert.equal(p.modelId, H3_VIDEO_MODEL_ID)
  assert.equal(p.prompt, 'p1')
  assert.equal(p.duration, '5s')
  assert.equal(p.ratio, '16:9')
  assert.equal(p.resolution, '480p')
  for (const k of ['fl2va_manifest_id', 'manifestId', 'files', 'loraSelections', 'videoMode', 'references']) assert.equal(k in p, false, k)
})

test('duration is clamped to 1..30 and rounded', () => {
  assert.equal(buildRunPayload(shot(1, { duration: 0.2 }), opts).duration, '1s')
  assert.equal(buildRunPayload(shot(1, { duration: 99 }), opts).duration, '30s')
})

test('eligible: only shots with a non-blank video prompt, ordered by shot_no, already-done shots skipped', () => {
  const list = eligibleShots([shot(3), shot(1, { video_prompt: '  ' }), shot(2, { video_url: '/x.mp4' }), shot(4)])
  assert.deepEqual(list.map((s) => s.shot_no), [3, 4])
  assert.deepEqual(eligibleShots([shot(2), shot(1)]).map((s) => s.shot_no), [1, 2])
})

test('success: submits sequentially, polls until succeeded, backfills url per shot', async () => {
  const order = []
  const d = deps({
    run: async (p) => { order.push(`run:${p.prompt}`); return { kind: 'video', urls: [], status: 'queued', task_id: `t-${p.prompt}` } },
    poll: async (id) => { order.push(`poll:${id}`); return { kind: 'video', status: 'succeeded', urls: [`/v/${id}.mp4`] } },
  })
  const out = await dispatchShotVideos([shot(2), shot(1)], opts, d)
  assert.deepEqual(order, ['run:p1', 'poll:t-p1', 'run:p2', 'poll:t-p2'])
  assert.deepEqual(out.map((s) => [s.shotId, s.phase, s.url]), [[10, 'succeeded', '/v/t-p1.mp4'], [20, 'succeeded', '/v/t-p2.mp4']])
})

test('progress: running while polling pending, then succeeded', async () => {
  let n = 0
  const d = deps({ poll: async () => (++n < 3 ? { kind: 'video', status: 'running', urls: [] } : { kind: 'video', status: 'succeeded', urls: ['/ok.mp4'] }) })
  const out = await dispatchShotVideos([shot(1)], opts, d)
  assert.equal(out[0].phase, 'succeeded')
  assert.equal(n, 3)
  assert.ok(d.events.some((e) => e.phase === 'running' && e.taskId === 'task-p1'))
})

test('failure of one shot does not stop the others; error text is kept', async () => {
  const d = deps({ poll: async (id) => (id === 'task-p1' ? { kind: 'video', status: 'failed', urls: [], error: 'boom' } : { kind: 'video', status: 'succeeded', urls: ['/b.mp4'] }) })
  const out = await dispatchShotVideos([shot(1), shot(2)], opts, d)
  assert.deepEqual(out.map((s) => s.phase), ['failed', 'succeeded'])
  assert.equal(out[0].error, 'boom')
  assert.equal(out[0].url, undefined)
})

test('cancelled is terminal failure; succeeded with no url is an explicit failure (never a blank success)', async () => {
  const c = await dispatchShotVideos([shot(1)], opts, deps({ poll: async () => ({ kind: 'video', status: 'cancelled', urls: [] }) }))
  assert.equal(c[0].phase, 'failed')
  const e = await dispatchShotVideos([shot(1)], opts, deps({ poll: async () => ({ kind: 'video', status: 'succeeded', urls: [] }) }))
  assert.equal(e[0].phase, 'failed')
  assert.match(e[0].error, /EMPTY_RESULT/)
})

test('submit rejection → submit_failed with message, no poll, next shot still runs', async () => {
  let polled = 0
  const d = deps({
    run: async (p) => { if (p.prompt === 'p1') throw new Error('余额不足'); return { kind: 'video', urls: [], status: 'queued', task_id: 'ok' } },
    poll: async () => { polled++; return { kind: 'video', status: 'succeeded', urls: ['/z.mp4'] } },
  })
  const out = await dispatchShotVideos([shot(1), shot(2)], opts, d)
  assert.deepEqual(out.map((s) => s.phase), ['submit_failed', 'succeeded'])
  assert.equal(out[0].error, '余额不足')
  assert.equal(polled, 1)
})

test('submit without task_id is a submit_failed (cannot poll)', async () => {
  const out = await dispatchShotVideos([shot(1)], opts, deps({ run: async () => ({ kind: 'video', urls: [], status: 'queued', task_id: null }) }))
  assert.equal(out[0].phase, 'submit_failed')
})

test('timeout keeps the task id so it can be resumed; transient poll errors are tolerated up to 3 in a row', async () => {
  const t = await dispatchShotVideos([shot(1)], opts, deps({ maxPolls: 3, poll: async () => ({ kind: 'video', status: 'running', urls: [] }) }))
  assert.equal(t[0].phase, 'timeout')
  assert.equal(t[0].taskId, 'task-p1')
  let n = 0
  const ok = await dispatchShotVideos([shot(1)], opts, deps({ poll: async () => { if (++n <= 2) throw new Error('net'); return { kind: 'video', status: 'succeeded', urls: ['/r.mp4'] } } }))
  assert.equal(ok[0].phase, 'succeeded')
  let m = 0
  const bad = await dispatchShotVideos([shot(1)], opts, deps({ maxPolls: 10, poll: async () => { m++; throw new Error('net') } }))
  assert.equal(bad[0].phase, 'failed')
  assert.equal(m, 3)
})

test('abort: stops before submitting remaining shots and marks them skipped-free (not submitted)', async () => {
  const signal = { aborted: false }
  const runs = []
  const d = deps({
    signal,
    run: async (p) => { runs.push(p.prompt); signal.aborted = true; return { kind: 'video', urls: [], status: 'queued', task_id: 'a' } },
  })
  const out = await dispatchShotVideos([shot(1), shot(2)], opts, d)
  assert.deepEqual(runs, ['p1'])
  assert.equal(out.length, 1)
  assert.equal(out[0].phase, 'aborted')
})

test('resume: existing taskId polls without resubmitting', async () => {
  let ran = 0
  const d = deps({ run: async () => { ran++; return { kind: 'video', urls: [], status: 'queued', task_id: 'new' } } })
  const out = await dispatchShotVideos([shot(1)], opts, { ...d, resume: { 10: 'old-task' } })
  assert.equal(ran, 0)
  assert.equal(out[0].url, '/v/old-task.mp4')
})

test('abort before start: nothing is submitted', async () => {
  let ran = 0
  const out = await dispatchShotVideos([shot(1)], opts, deps({ signal: { aborted: true }, run: async () => { ran++; return { kind: 'video', urls: [], status: 'queued', task_id: 'x' } } }))
  assert.equal(ran, 0)
  assert.deepEqual(out.map((s) => s.phase), ['aborted'])
})
