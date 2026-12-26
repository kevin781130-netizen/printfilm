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
    // S-x2 W3：首幀綁定必填——fixture 預設帶可用首幀（缺者不可派發，見專項測試）。
    first_frame: { sha256: sha('f'), media_url: '', width: 1280, height: 720, approval_state: 'approved', stale: false, stale_reason: '', generation: { status: 'completed' } },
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
  assert.deepStrictEqual(hasDispatchBinding(makeShot()), true)
  assert.deepStrictEqual(hasDispatchBinding(makeShot({ previs: { ...makeShot().previs, storyboard_revision: 1 } })), false)
  assert.deepStrictEqual(hasDispatchBinding(makeShot({ previs: null })), false)
  assert.deepStrictEqual(hasDispatchBinding(makeShot({ previs: { ...makeShot().previs, stale: true } })), false)
  assert.deepStrictEqual(hasDispatchBinding(makeShot({ execution_mode: 'skip' })), false)
  assert.deepStrictEqual(hasDispatchBinding(makeShot({ video_task: { task_id: 't', shot_id: 's1', status: 'generating', previs_sha256: sha('a'), storyboard_revision: 2 } })), false)
})

test('dispatchableShots: uses previs binding only, no invented sha; no model -> empty', () => {
  const view = viewOf([makeShot(), makeShot({ shot_id: 's2', order: 2, previs: null })])
  assert.deepEqual(dispatchableShots(view, null), [])
  const out = dispatchableShots(view, 'minimax-h3-ref2va')
  assert.deepStrictEqual(out.length, 1)
  assert.deepStrictEqual(out[0].params.expected_previs_sha256, sha('a'))
  assert.deepStrictEqual(out[0].params.expected_storyboard_revision, 2)
  assert.deepStrictEqual(out[0].params.model_id, 'minimax-h3-ref2va')
  // S-x2 W3：首幀綁定隨派發帶入（不捏造 sha）。
  assert.deepStrictEqual(out[0].params.expected_first_frame_sha256, sha('f'))
})

test('hasDispatchBinding: S-x2 requires a bound usable first frame', () => {
  // W3：缺首幀／stale／無 sha256 一律不可派發（backend FIRST_FRAME_REQUIRED fail-closed）。
  assert.deepStrictEqual(hasDispatchBinding(makeShot({ first_frame: null })), false)
  assert.deepStrictEqual(hasDispatchBinding(makeShot({ first_frame: undefined })), false)
  assert.deepStrictEqual(hasDispatchBinding(makeShot({ first_frame: { ...makeShot().first_frame, stale: true } })), false)
  assert.deepStrictEqual(hasDispatchBinding(makeShot({ first_frame: { ...makeShot().first_frame, sha256: null } })), false)
  assert.deepStrictEqual(hasDispatchBinding(makeShot()), true)
  // 無首幀鏡頭不進可派發清單（狀態機同步 gate）。
  const view = viewOf([makeShot({ first_frame: null }), makeShot({ shot_id: 's2', order: 2 })])
  assert.deepStrictEqual(dispatchableShots(view, 'model-x').map((x) => x.shot.shot_id), ['s2'])
})

test('classifyTaskStatus: polling / terminal mapping', () => {
  assert.deepStrictEqual(classifyTaskStatus(null), 'idle')
  assert.deepStrictEqual(classifyTaskStatus(statusOf('pending')), 'polling')
  assert.deepStrictEqual(classifyTaskStatus(statusOf('generating')), 'polling')
  assert.deepStrictEqual(classifyTaskStatus(statusOf('completed')), 'completed')
  assert.deepStrictEqual(classifyTaskStatus(statusOf('failed')), 'failed')
  assert.deepStrictEqual(classifyTaskStatus(statusOf('cancelled')), 'cancelled')
  assert.deepStrictEqual(classifyTaskStatus(statusOf('qc_failed')), 'failed')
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
  assert.deepStrictEqual(calls, 0)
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
  assert.deepStrictEqual(dispatched, 0)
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
  assert.deepStrictEqual(out.phase, 'completed')
  assert.deepEqual(out.dispatched, ['s1'])
  assert.deepStrictEqual(out.polled.s1, 'completed')
  assert.deepEqual(phases, ['dispatching', 'polling', 'completed'])
  // S-x4 W5：聚合回報——全成功。
  assert.deepStrictEqual(out.overall, 'all_succeeded')
  assert.deepStrictEqual(out.results, [{ shot_id: 's1', ok: true }])
})

test('runGpuLoop: poll failure -> failed with per-shot stable code', async () => {
  const out = await runGpuLoop({
    isOwner: () => true,
    fetchView: async () => viewOf([makeShot()]),
    dispatch: async (shotId) => ({ task_id: 'task-1', platform_task_id: 1, status: 'pending', project_id: 7, shot_id: shotId, previs_sha256: sha('a'), storyboard_revision: 2, billing_owner_id: 1, operator_user_id: 1, document_version: 1 }),
    task: async () => statusOf('failed'),
    sleep: noSleep,
  }, 'model-x')
  assert.deepStrictEqual(out.phase, 'failed')
  // S-x4 W5：全失敗聚合＋逐鏡稳定碼（错误不静默吞）。
  assert.deepStrictEqual(out.overall, 'all_failed')
  assert.deepStrictEqual(out.results, [{ shot_id: 's1', ok: false, code: 'TASK_FAILED', message: 'task failed' }])
})

test('runGpuLoop: poll timeout -> per-shot TASK_TIMEOUT, never claims completion', async () => {
  const out = await runGpuLoop({
    isOwner: () => true,
    fetchView: async () => viewOf([makeShot()]),
    dispatch: async (shotId) => ({ task_id: 'task-1', platform_task_id: 1, status: 'pending', project_id: 7, shot_id: shotId, previs_sha256: sha('a'), storyboard_revision: 2, billing_owner_id: 1, operator_user_id: 1, document_version: 1 }),
    task: async () => statusOf('generating'),
    sleep: noSleep,
    maxPolls: 3,
  }, 'model-x')
  // S-x4 W5（契约迁移）：逾時不再整批 'timeout' 相位——該鏡 TASK_TIMEOUT，聚合 all_failed。
  assert.deepStrictEqual(out.phase, 'failed')
  assert.deepStrictEqual(out.overall, 'all_failed')
  assert.deepStrictEqual(out.results, [{ shot_id: 's1', ok: false, code: 'TASK_TIMEOUT', message: 'task did not reach a terminal state' }])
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
  assert.deepStrictEqual(out.phase, 'cancelled')
  assert.deepStrictEqual(cancelCalls, 1)
  assert.deepStrictEqual(out.results, [{ shot_id: 's1', ok: true }])
})

// ── S-x4 W5：批量部分失敗聚合（單鏡失敗不拖垮整批、不静默吞） ─────────────────

const okDispatch = (shotId) => async () => ({ task_id: `task-${shotId}`, platform_task_id: 1, status: 'pending', project_id: 7, shot_id: shotId, previs_sha256: sha('a'), storyboard_revision: 2, billing_owner_id: 1, operator_user_id: 1, document_version: 1 })
const apiError = (code, message, status) => Object.assign(new Error(message), { code, status })

test('runGpuLoop: dispatch failure on first shot does not abort the batch (partial)', async () => {
  const dispatched = []
  const out = await runGpuLoop({
    isOwner: () => true,
    fetchView: async () => viewOf([makeShot(), makeShot({ shot_id: 's2', order: 2 })]),
    dispatch: async (shotId, params) => {
      dispatched.push(shotId)
      if (shotId === 's1') throw apiError('FIRST_FRAME_REQUIRED', 'no bound first frame', 409)
      return okDispatch(shotId)(params)
    },
    task: async (shotId) => statusOf('completed'),
    sleep: noSleep,
  }, 'model-x')
  // 首鏡派發失敗后续跑 s2（不拖垮整批），聚合為部分成功，失敗帶稳定碼。
  assert.deepStrictEqual(dispatched, ['s1', 's2'])
  assert.deepStrictEqual(out.phase, 'partial')
  assert.deepStrictEqual(out.overall, 'partial')
  assert.deepEqual(out.dispatched, ['s2'])
  assert.deepStrictEqual(out.polled, { s2: 'completed' })
  assert.deepStrictEqual(out.results, [
    { shot_id: 's1', ok: false, code: 'FIRST_FRAME_REQUIRED', message: 'no bound first frame' },
    { shot_id: 's2', ok: true },
  ])
})

test('runGpuLoop: task failure aggregates while other shots keep polling (partial)', async () => {
  const out = await runGpuLoop({
    isOwner: () => true,
    fetchView: async () => viewOf([makeShot(), makeShot({ shot_id: 's2', order: 2 })]),
    dispatch: async (shotId, params) => okDispatch(shotId)(params),
    task: async (shotId) => statusOf(shotId === 's1' ? 'failed' : 'completed'),
    sleep: noSleep,
  }, 'model-x')
  assert.deepStrictEqual(out.phase, 'partial')
  assert.deepStrictEqual(out.overall, 'partial')
  assert.deepEqual(out.dispatched, ['s1', 's2'])
  assert.deepStrictEqual(out.polled, { s2: 'completed' })
  assert.deepStrictEqual(out.results, [
    { shot_id: 's1', ok: false, code: 'TASK_FAILED', message: 'task failed' },
    { shot_id: 's2', ok: true },
  ])
})

test('runGpuLoop: all dispatch failures aggregate as all_failed', async () => {
  const out = await runGpuLoop({
    isOwner: () => true,
    fetchView: async () => viewOf([makeShot(), makeShot({ shot_id: 's2', order: 2 })]),
    dispatch: async (shotId) => { throw apiError('CHARACTER_LOCK_MISSING', 'no locked evidence', 422) },
    task: async () => { throw new Error('must not poll when nothing dispatched') },
    sleep: noSleep,
  }, 'model-x')
  assert.deepStrictEqual(out.phase, 'failed')
  assert.deepStrictEqual(out.overall, 'all_failed')
  assert.deepStrictEqual(out.error, '2 of 2 shots failed')
  assert.deepEqual(out.dispatched, [])
  assert.deepStrictEqual(out.results, [
    { shot_id: 's1', ok: false, code: 'CHARACTER_LOCK_MISSING', message: 'no locked evidence' },
    { shot_id: 's2', ok: false, code: 'CHARACTER_LOCK_MISSING', message: 'no locked evidence' },
  ])
})

// ── 源級守衛：owner gate 不得被常數旁路（tsx 無法被 node 載入，改掃原始碼）──

test('panel passes the real owner state to runGpuLoop (no constant-true bypass)', async () => {
  const { readFileSync } = await import('node:fs')
  const source = readFileSync(new URL('../src/features/director-console/GpuApprovalPanel.tsx', import.meta.url), 'utf8')
  assert.ok(!source.includes('isOwner: () => true'), 'constant-true owner bypass must not exist')
  // W2915 P2／W2919 P3：錨定結尾且限同行——`isOwner` 後只容同行空白（space/tab）
  // 接 ,/}；`?? true`／`|| true`／`?? false` 與換行續寫（如 `isOwner` 換行後 `?? true`）一律轉紅。
  assert.match(source, /isOwner:\s*\(\)\s*=>\s*isOwner[ \t]*[,}]/, 'runGpuLoop call site must pass the bare real owner state on the same line (no suffix)')
})
