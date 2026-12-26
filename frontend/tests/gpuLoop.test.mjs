import assert from 'node:assert/strict'
import test from 'node:test'
import {
  classifyTaskStatus,
  dispatchableShots,
  hasDispatchBinding,
  runGpuLoop,
} from '../src/features/director-console/gpuLoop.ts'

const sha = (c) => c.repeat(64)

function makeShot(over = {}) {
  return {
    shot_id: 's1', order: 1, title: '開場', prompt: '', duration: 3, camera: 'static', revision: 2,
    stale: false, stale_reason: '', asset_ids: [], asset_revisions: {},
    execution_mode: 'video', approval_status: 'approved',
    previs: { sha256: sha('a'), artifact_url: '', storyboard_revision: 2, asset_revisions: {}, stale: false, stale_reason: '' },
    video_task: null, video: null,
    ...over,
  }
}

function viewOf(shots) {
  return { document_version: 1, status: {}, assets: {}, shots: Object.fromEntries(shots.map((s) => [s.shot_id, s])) }
}

function statusOf(shotStatus, taskStatus = shotStatus) {
  return {
    project_id: 7, shot_id: 's1', document_version: 1,
    shot_task: { task_id: 'task-1', shot_id: 's1', status: shotStatus, previs_sha256: sha('a'), storyboard_revision: 2 },
    task: { task_id: 'task-1', platform_task_id: 1, status: taskStatus, provider_status: null, cancel_requested: false, error_code: null, error_message: null, attempt: 1, retry_of: null, billing_owner_id: 1, operator_user_id: 1, writeback: null, writeback_attempts: 0, writeback_error: null },
    failure: null, upstream: null, retry: { eligible: false, code: 'NONE', mode: null, message: '' },
  }
}

const noSleep = async () => {}

test('hasDispatchBinding: revision mismatch / stale / active task / skip are not dispatchable', () => {
  assert.equal(hasDispatchBinding(makeShot()), true)
  assert.equal(hasDispatchBinding(makeShot({ previs: { ...makeShot().previs, storyboard_revision: 1 } })), false)
  assert.equal(hasDispatchBinding(makeShot({ previs: null })), false)
  assert.equal(hasDispatchBinding(makeShot({ previs: { ...makeShot().previs, stale: true } })), false)
  assert.equal(hasDispatchBinding(makeShot({ execution_mode: 'skip' })), false)
  assert.equal(hasDispatchBinding(makeShot({ video_task: { task_id: 't', shot_id: 's1', status: 'generating', previs_sha256: sha('a'), storyboard_revision: 2 } })), false)
})

test('dispatchableShots: uses previs binding only, no invented sha; no model -> empty', () => {
  const view = viewOf([makeShot(), makeShot({ shot_id: 's2', order: 2, previs: null })])
  assert.deepEqual(dispatchableShots(view, null), [])
  const out = dispatchableShots(view, 'minimax-h3-ref2va')
  assert.equal(out.length, 1)
  assert.equal(out[0].params.expected_previs_sha256, sha('a'))
  assert.equal(out[0].params.expected_storyboard_revision, 2)
  assert.equal(out[0].params.model_id, 'minimax-h3-ref2va')
})

test('classifyTaskStatus: polling / terminal mapping', () => {
  assert.equal(classifyTaskStatus(null), 'idle')
  assert.equal(classifyTaskStatus(statusOf('pending')), 'polling')
  assert.equal(classifyTaskStatus(statusOf('generating')), 'polling')
  assert.equal(classifyTaskStatus(statusOf('completed')), 'completed')
  assert.equal(classifyTaskStatus(statusOf('failed')), 'failed')
  assert.equal(classifyTaskStatus(statusOf('cancelled')), 'cancelled')
  assert.equal(classifyTaskStatus(statusOf('qc_failed')), 'failed')
})

test('runGpuLoop: non-owner is denied and no API is called', async () => {
  let calls = 0
  const out = await runGpuLoop({
    isOwner: () => false,
    fetchView: async () => { calls += 1; throw new Error('must not fetch') },
    dispatch: async () => { calls += 1; throw new Error('must not dispatch') },
    task: async () => { calls += 1; throw new Error('must not poll') },
  }, 'model-x')
  assert.deepEqual(out, { phase: 'denied', reason: 'NOT_OWNER' })
  assert.equal(calls, 0)
})

test('runGpuLoop: unknown ownership is denied fail-closed', async () => {
  const out = await runGpuLoop({
    isOwner: () => null,
    fetchView: async () => { throw new Error('must not fetch') },
    dispatch: async () => { throw new Error('must not dispatch') },
    task: async () => { throw new Error('must not poll') },
  }, 'model-x')
  assert.deepEqual(out, { phase: 'denied', reason: 'OWNER_UNKNOWN' })
})

test('runGpuLoop: no dispatchable shots -> unverified, dispatch never called', async () => {
  let dispatched = 0
  const out = await runGpuLoop({
    isOwner: () => true,
    fetchView: async () => viewOf([makeShot({ previs: null })]),
    dispatch: async () => { dispatched += 1; throw new Error('must not dispatch') },
    task: async () => { throw new Error('must not poll') },
  }, 'model-x')
  assert.deepEqual(out, { phase: 'unverified', reason: 'NO_DISPATCHABLE_SHOTS' })
  assert.equal(dispatched, 0)
})

test('runGpuLoop: dispatch then poll to completion', async () => {
  const phases = []
  const seen = []
  let pollCount = 0
  const out = await runGpuLoop({
    isOwner: () => true,
    fetchView: async () => viewOf([makeShot()]),
    dispatch: async (shotId, params) => {
      seen.push([shotId, params])
      return { task_id: 'task-1', platform_task_id: 1, status: 'pending', project_id: 7, shot_id: shotId, previs_sha256: params.expected_previs_sha256, storyboard_revision: params.expected_storyboard_revision, billing_owner_id: 1, operator_user_id: 1, document_version: 1 }
    },
    task: async () => { pollCount += 1; return pollCount < 3 ? statusOf('generating') : statusOf('completed') },
    sleep: noSleep,
    onPhase: (p) => phases.push(p),
  }, 'model-x')
  assert.equal(out.phase, 'completed')
  assert.deepEqual(out.dispatched, ['s1'])
  assert.equal(out.polled.s1, 'completed')
  assert.deepEqual(phases, ['dispatching', 'polling', 'completed'])
})

test('runGpuLoop: poll failure -> failed', async () => {
  const out = await runGpuLoop({
    isOwner: () => true,
    fetchView: async () => viewOf([makeShot()]),
    dispatch: async (shotId) => ({ task_id: 'task-1', platform_task_id: 1, status: 'pending', project_id: 7, shot_id: shotId, previs_sha256: sha('a'), storyboard_revision: 2, billing_owner_id: 1, operator_user_id: 1, document_version: 1 }),
    task: async () => statusOf('failed'),
    sleep: noSleep,
  }, 'model-x')
  assert.equal(out.phase, 'failed')
})

test('runGpuLoop: poll timeout -> timeout, never claims completion', async () => {
  const out = await runGpuLoop({
    isOwner: () => true,
    fetchView: async () => viewOf([makeShot()]),
    dispatch: async (shotId) => ({ task_id: 'task-1', platform_task_id: 1, status: 'pending', project_id: 7, shot_id: shotId, previs_sha256: sha('a'), storyboard_revision: 2, billing_owner_id: 1, operator_user_id: 1, document_version: 1 }),
    task: async () => statusOf('generating'),
    sleep: noSleep,
    maxPolls: 3,
  }, 'model-x')
  assert.equal(out.phase, 'timeout')
  assert.deepEqual(out.pending, ['s1'])
})

test('runGpuLoop: shouldStop cancels and calls cancel once', async () => {
  let cancelCalls = 0
  let polls = 0
  const out = await runGpuLoop({
    isOwner: () => true,
    fetchView: async () => viewOf([makeShot()]),
    dispatch: async (shotId) => ({ task_id: 'task-1', platform_task_id: 1, status: 'pending', project_id: 7, shot_id: shotId, previs_sha256: sha('a'), storyboard_revision: 2, billing_owner_id: 1, operator_user_id: 1, document_version: 1 }),
    task: async () => { polls += 1; return statusOf('generating') },
    cancel: async () => { cancelCalls += 1 },
    shouldStop: () => polls >= 1,
    sleep: noSleep,
  }, 'model-x')
  assert.equal(out.phase, 'cancelled')
  assert.equal(cancelCalls, 1)
})
