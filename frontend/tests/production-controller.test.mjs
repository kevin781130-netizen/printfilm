import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { ProductionController } from '../src/features/printfilm-studio/production/productionController.ts'
import { createProductionApi, ProductionApiError, productionErrorFromResponse } from '../src/features/printfilm-studio/production/productionApi.ts'
import { isVideoWrittenBack } from '../src/features/printfilm-studio/production/productionModel.ts'

const fx = JSON.parse(readFileSync(new URL('./fixtures/production-contract.json', import.meta.url), 'utf8'))
const clone = (v) => JSON.parse(JSON.stringify(v))
const SHOT = 'shot-01'
const deferred = () => { let resolve, reject; const promise = new Promise((a, b) => { resolve = a; reject = b }); return { promise, resolve, reject } }

/** 可控的假後端：以真實契約快照為基底，所有呼叫都被記錄。 */
function fakeBackend(initialShotTask = null) {
  const calls = []
  const s = { version: 10, shotTask: initialShotTask, video: null, taskInfo: null, retry: { eligible: false, code: 'NO_PREVIOUS_TASK', mode: null, message: 'x' }, failure: null, upstream: null }
  const view = () => {
    const v = clone(fx.view_ready); v.document_version = s.version
    v.shots[SHOT].video_task = clone(s.shotTask); v.shots[SHOT].video = clone(s.video)
    return v
  }
  const status = () => ({ project_id: 1, shot_id: SHOT, document_version: s.version, shot_task: clone(s.shotTask), task: clone(s.taskInfo), failure: s.failure, upstream: s.upstream, retry: s.retry })
  const api = {
    view: async (pid) => { calls.push(['view', pid]); return view() },
    task: async (pid, sid) => { calls.push(['task', pid, sid]); return status() },
    eligibility: async () => s.retry,
    dispatch: async (pid, sid, body) => { calls.push(['dispatch', pid, sid, body]); return s.onDispatch(body) },
    retry: async (pid, sid, body) => { calls.push(['retry', pid, sid, body]); return s.onRetry(body) },
    cancel: async (pid, sid, taskId) => { calls.push(['cancel', pid, sid, taskId]); return s.onCancel(taskId) },
  }
  return { s, api, calls, view, status }
}
const setTask = (s, status, extra = {}) => { s.version += 1; s.shotTask = { ...(s.shotTask || clone(fx.task_running.shot_task)), task_id: s.shotTask?.task_id || 'task-1', status, ...extra } }
const nothing = { setTimer: () => 0, clearTimer: () => {} }
const mk = (b, deps = {}) => new ProductionController({ api: b.api, ...nothing, ...deps })
const OPT = { model_id: 'wan2.1-t2v' }

test('API 契約：端點、方法與 body；請求不含 billing_owner_id / operator_user_id', async () => {
  const seen = []
  const api = createProductionApi(async (path, init) => { seen.push([path, init?.method || 'GET', init?.body ? JSON.parse(init.body) : null]); return {} })
  await api.view(7); await api.task(7, 'shot-01'); await api.eligibility(7, 'shot-01')
  await api.dispatch(7, 'shot-01', { model_id: 'm', expected_previs_sha256: 'a'.repeat(64), expected_storyboard_revision: 2, client_request_id: 'k' })
  await api.retry(7, 'shot-01', { model_id: 'm', expected_previs_sha256: 'a'.repeat(64), expected_storyboard_revision: 2, client_request_id: 'k2', retry_of: 'task-1' })
  await api.cancel(7, 'shot-01', 'task-1'); await api.cancel(7, 'shot-01')
  const base = '/api/printfilm-studio/projects/7/production'
  assert.deepEqual(seen.map((x) => x.slice(0, 2)), [
    [`${base}/status`, 'GET'], [`${base}/shots/shot-01/task`, 'GET'], [`${base}/shots/shot-01/retry-eligibility`, 'GET'],
    [`${base}/shots/shot-01/video`, 'POST'], [`${base}/shots/shot-01/retry`, 'POST'], [`${base}/shots/shot-01/cancel`, 'POST'], [`${base}/shots/shot-01/cancel`, 'POST'],
  ])
  assert.deepEqual(seen[5][2], { task_id: 'task-1' }); assert.deepEqual(seen[6][2], {})
  for (const [, , body] of seen) if (body) { assert.equal('billing_owner_id' in body, false); assert.equal('operator_user_id' in body, false) }
})

test('API 錯誤：保留後端機器碼（detail.code）與狀態', async () => {
  const e = productionErrorFromResponse(409, { code: 'UPSTREAM_STILL_RUNNING', message: 'x' })
  assert.equal(e.code, 'UPSTREAM_STILL_RUNNING'); assert.equal(e.status, 409)
  assert.equal(productionErrorFromResponse(403, '无权限').code, 'HTTP_403')
  const api = createProductionApi(async () => { throw new TypeError('Failed to fetch') })
  await assert.rejects(api.view(1), (err) => err instanceof ProductionApiError && err.code === 'NETWORK_ERROR' && err.status === 0)
})

test('開啟專案：載入四階段資料與預設 Shot 的任務狀態（Project Reopen）', async () => {
  const b = fakeBackend(); const c = mk(b)
  await c.open(1)
  assert.equal(c.state.projectId, 1); assert.equal(c.state.shotId, SHOT); assert.ok(c.state.view); assert.ok(c.state.status)
  assert.deepEqual(b.calls.map((x) => x[0]), ['view', 'task'])
  // 重開專案：另一個控制器實例從後端還原已完成的成片（QC PASS、已回寫）
  const done = fakeBackend(clone(fx.task_done.shot_task)); done.s.video = clone(fx.view_done.shots[SHOT].video); done.s.version = 99
  const again = mk(done); await again.open(1)
  assert.equal(isVideoWrittenBack(again.state.view.shots[SHOT]), true)
})

test('API 正常派發：綁定取自後端視圖、帶 client_request_id、不含計費欄位', async () => {
  const b = fakeBackend(); const c = mk(b, { newRequestId: () => 'req-1' })
  b.s.onDispatch = (body) => { setTask(b.s, 'pending', { task_id: 'task-5' }); return { task_id: 'task-5', platform_task_id: 5, status: 'pending', billing_owner_id: 3, operator_user_id: 4 } }
  await c.open(1)
  const result = await c.generate(OPT)
  const [, pid, sid, body] = b.calls.find((x) => x[0] === 'dispatch')
  assert.deepEqual([pid, sid], [1, SHOT]); assert.equal(result.task_id, 'task-5')
  assert.equal(body.expected_previs_sha256, fx.view_ready.shots[SHOT].previs.sha256)
  assert.equal(body.expected_storyboard_revision, fx.view_ready.shots[SHOT].revision)
  assert.equal(body.client_request_id, 'req-1'); assert.equal(body.model_id, 'wan2.1-t2v')
  assert.equal('billing_owner_id' in body, false); assert.equal('operator_user_id' in body, false)
  assert.equal(c.state.view.shots[SHOT].video_task.status, 'pending') // 派發後以後端結果刷新
  assert.equal(c.state.busy, false)
})

test('派發冪等：重複點擊只送一次；結果未知（網路中斷）重送沿用同一 client_request_id；明確回應後換新 id', async () => {
  const b = fakeBackend(); let n = 0; const c = mk(b, { newRequestId: () => `req-${++n}` })
  await c.open(1)
  const gate = deferred()
  b.s.onDispatch = async () => { await gate.promise; setTask(b.s, 'pending', { task_id: 'task-5' }); return { task_id: 'task-5' } }
  const first = c.generate(OPT); const dup = await c.generate(OPT) // 進行中再點：直接忽略
  assert.equal(dup, null); gate.resolve(); await first
  assert.equal(b.calls.filter((x) => x[0] === 'dispatch').length, 1)

  // 網路層中斷（status 0）：不知道後端是否已建立 → 重送沿用同一個 id，由後端回放
  const b2 = fakeBackend(); let m = 0; const c2 = mk(b2, { newRequestId: () => `r${++m}` })
  await c2.open(1)
  let attempt = 0
  b2.s.onDispatch = () => { if (++attempt === 1) throw new ProductionApiError('Failed to fetch', 'NETWORK_ERROR', 0); setTask(b2.s, 'pending', { task_id: 'task-6' }); return { task_id: 'task-6', replayed: true } }
  assert.equal(await c2.generate(OPT), null); assert.match(c2.state.error, /Failed to fetch/)
  await c2.generate(OPT)
  const ids = b2.calls.filter((x) => x[0] === 'dispatch').map((x) => x[3].client_request_id)
  assert.deepEqual(ids, ['r1', 'r1']); assert.match(c2.state.notice, /未重复计费/)

  // 後端明確拒絕（409）：意圖結束，下次用新 id
  const b3 = fakeBackend(); let k = 0; const c3 = mk(b3, { newRequestId: () => `x${++k}` })
  await c3.open(1)
  b3.s.onDispatch = () => { throw new ProductionApiError('stale', 'STALE_VIDEO_TASK', 409) }
  await c3.generate(OPT); await c3.generate(OPT)
  assert.deepEqual(b3.calls.filter((x) => x[0] === 'dispatch').map((x) => x[3].client_request_id), ['x1', 'x2'])
})

test('任務輪詢：進行中持續輪詢，QC PASS 回寫後自動停止', async () => {
  const b = fakeBackend(); const timers = []
  const c = mk(b, { setTimer: (fn) => { timers.push(fn); return timers.length }, clearTimer: () => {}, pollMs: 1 })
  setTask(b.s, 'pending', { task_id: 'task-1' }); b.s.taskInfo = clone(fx.task_running.task)
  await c.open(1)
  assert.equal(timers.length, 1) // 排了下一輪輪詢
  setTask(b.s, 'generating'); await timers.shift()(); await new Promise((r) => setImmediate(r))
  assert.equal(c.state.view.shots[SHOT].video_task.status, 'generating'); assert.equal(timers.length, 1)
  // 後端完成：QC PASS + 回寫
  setTask(b.s, 'completed'); b.s.video = clone(fx.view_done.shots[SHOT].video); b.s.video.task_id = 'task-1'
  b.s.taskInfo = { ...clone(fx.task_done.task), status: 'succeeded', writeback: 'written' }
  await timers.shift()(); await new Promise((r) => setImmediate(r))
  assert.equal(isVideoWrittenBack(c.state.view.shots[SHOT]), true)
  assert.equal(timers.length, 0) // 終態：停止輪詢
})

test('QC FAIL：qc_failed 後停止輪詢，無成片，失敗資訊來自後端', async () => {
  const b = fakeBackend(clone(fx.task_qc_failed.shot_task)); b.s.failure = clone(fx.task_qc_failed.failure); b.s.retry = clone(fx.task_qc_failed.retry)
  const timers = []; const c = mk(b, { setTimer: (fn) => { timers.push(fn); return 1 } })
  await c.open(1)
  assert.equal(c.state.view.shots[SHOT].video, null); assert.equal(c.state.status.failure.category, 'qc_failed')
  assert.equal(timers.length, 0); assert.equal(c.actions(true, true).retry.enabled, true)
})

test('取消：請求取消後等待上游確認；晚到的進行中結果不能復活已取消任務', async () => {
  const b = fakeBackend(); const c = mk(b)
  setTask(b.s, 'generating', { task_id: 'task-1' }); b.s.taskInfo = clone(fx.task_running.task)
  await c.open(1)
  b.s.onCancel = (taskId) => { b.s.version += 1; b.s.taskInfo = { ...b.s.taskInfo, status: 'cancel_requested', cancel_requested: true }; return { result: 'cancel_requested', task_id: taskId } }
  await c.cancel()
  assert.deepEqual(b.calls.find((x) => x[0] === 'cancel').slice(1), [1, SHOT, 'task-1'])
  assert.match(c.state.notice, /等待上游确认/)
  assert.equal(c.actions(true, true).cancel.enabled, false) // 已請求取消：不可重複
  // 上游確認終止 → cancelled；其後一個「較舊」的進行中回應晚到
  setTask(b.s, 'cancelled', { task_id: 'task-1' }); b.s.taskInfo = clone(fx.task_cancelled.task); b.s.retry = clone(fx.task_cancelled.retry); b.s.upstream = clone(fx.task_cancelled.upstream)
  await c.reload()
  assert.equal(c.state.view.shots[SHOT].video_task.status, 'cancelled')
  const stale = clone(c.state.view); stale.document_version -= 1; stale.shots[SHOT].video_task.status = 'generating'
  b.api.view = async () => stale
  await c.reload()
  assert.equal(c.state.view.shots[SHOT].video_task.status, 'cancelled') // 版本較舊：丟棄
  // 同版本號但狀態回到進行中（理論上的亂序）：同任務終態不可復活
  const same = clone(c.state.view); same.shots[SHOT].video_task.status = 'pending'
  b.api.view = async () => same
  await c.reload()
  assert.equal(c.state.view.shots[SHOT].video_task.status, 'cancelled')
})

test('重試：使用 retry 端點與 retry_of，建立新任務；舊任務不被沿用', async () => {
  const b = fakeBackend(clone(fx.task_cancelled.shot_task)); b.s.retry = clone(fx.task_cancelled.retry); b.s.taskInfo = clone(fx.task_cancelled.task)
  const oldId = b.s.shotTask.task_id; const c = mk(b, { newRequestId: () => 'rq' })
  b.s.onRetry = (body) => { setTask(b.s, 'pending', { task_id: 'task-77' }); b.s.retry = { eligible: false, code: 'SHOT_TASK_IN_FLIGHT', mode: null, message: 'x' }; return { task_id: 'task-77', retry_of: body.retry_of, attempt: 2 } }
  await c.open(1)
  const res = await c.retry(OPT)
  const call = b.calls.find((x) => x[0] === 'retry')
  assert.equal(call[3].retry_of, oldId); assert.equal(call[3].client_request_id, 'rq')
  assert.equal(res.task_id, 'task-77'); assert.notEqual(res.task_id, oldId)
  assert.equal(c.state.view.shots[SHOT].video_task.task_id, 'task-77')
})

test('恢復：回寫放棄時走 retry 端點並提示恢復', async () => {
  const b = fakeBackend(clone(fx.task_giveup.shot_task)); b.s.retry = clone(fx.task_giveup.retry); b.s.taskInfo = clone(fx.task_giveup.task)
  const timers = []; const c = mk(b, { setTimer: (fn) => { timers.push(fn); return 1 } })
  b.s.onRetry = (body) => { setTask(b.s, 'pending', { task_id: 'task-88' }); b.s.taskInfo = null; b.s.retry = { eligible: false, code: 'SHOT_TASK_IN_FLIGHT', mode: null, message: 'x' }; return { task_id: 'task-88', retry_of: body.retry_of } }
  await c.open(1)
  assert.equal(timers.length, 0) // giveup：不再輪詢
  assert.equal(c.actions(true, true).retry.mode, 'recover_giveup'); assert.equal(c.actions(true, true).cancel.enabled, false)
  await c.retry(OPT)
  assert.match(c.state.notice, /已恢复/); assert.equal(b.calls.find((x) => x[0] === 'retry')[3].retry_of, fx.task_giveup.shot_task.task_id)
})

test('專案切換隔離：舊專案在途回應被丟棄，意圖與狀態清空', async () => {
  const gate = deferred(); const calls = []
  const api = {
    view: async (pid) => { calls.push(pid); if (pid === 1) { await gate.promise; const v = clone(fx.view_ready); v.document_version = 50; return v } const v = clone(fx.view_ready); v.document_version = 7; v.shots['only-in-2'] = { ...clone(v.shots[SHOT]), shot_id: 'only-in-2', order: 0 }; return v },
    task: async (pid, sid) => ({ ...clone(fx.task_running), project_id: pid, shot_id: sid, shot_task: null, task: null, document_version: pid === 1 ? 50 : 7 }),
    dispatch: async () => ({}), retry: async () => ({}), cancel: async () => ({}), eligibility: async () => ({}),
  }
  const c = new ProductionController({ api, ...nothing })
  const first = c.open(1) // 專案 1 的請求尚未回來
  await c.open(2)
  assert.equal(c.state.projectId, 2); assert.ok(c.state.view.shots['only-in-2'])
  gate.resolve(); await first
  assert.equal(c.state.projectId, 2); assert.equal(c.state.view.document_version, 7) // 沒有被專案 1 的晚到結果覆蓋
  assert.deepEqual(calls, [1, 2])
})

test('專案切換後晚到的派發結果不影響新專案', async () => {
  const b = fakeBackend(); const c = mk(b)
  await c.open(1)
  const gate = deferred()
  b.s.onDispatch = async () => { await gate.promise; return { task_id: 'task-1' } }
  const pending = c.generate(OPT)
  await c.open(2)
  gate.resolve(); assert.equal(await pending, null)
  assert.equal(c.state.projectId, 2); assert.equal(c.state.notice, ''); assert.equal(c.state.busy, false)
})

test('G9 輪詢競爭：較舊 document_version 的視圖/任務狀態不覆蓋已持久化的 QC 結果', async () => {
  const b = fakeBackend(clone(fx.task_qc_failed.shot_task)); b.s.version = 20; b.s.failure = clone(fx.task_qc_failed.failure); b.s.retry = clone(fx.task_qc_failed.retry)
  const c = mk(b); await c.open(1)
  assert.equal(c.state.view.shots[SHOT].video_task.status, 'qc_failed')
  // 競爭：一個較舊（v19）的 completed 結果晚到——視圖與任務狀態都必須被丟棄
  const oldView = clone(c.state.view); oldView.document_version = 19; oldView.shots[SHOT].video_task.status = 'completed'
  oldView.shots[SHOT].video = clone(fx.view_done.shots[SHOT].video)
  b.api.view = async () => oldView
  b.api.task = async () => ({ ...clone(c.state.status), document_version: 19, shot_task: { ...c.state.status.shot_task, status: 'completed' } })
  await c.reload(); await c.refreshTask(SHOT)
  assert.equal(c.state.view.shots[SHOT].video_task.status, 'qc_failed'); assert.equal(c.state.view.shots[SHOT].video, null)
  assert.equal(c.state.status.shot_task.status, 'qc_failed')
  // 同版本也不能把 qc_failed 改成 completed
  const sameView = clone(c.state.view); sameView.shots[SHOT].video_task.status = 'completed'
  b.api.view = async () => sameView
  await c.reload()
  assert.equal(c.state.view.shots[SHOT].video_task.status, 'qc_failed')
})

test('讀取失敗：顯示後端錯誤並結束 loading，不假裝有資料', async () => {
  const api = { view: async () => { throw new ProductionApiError('无权限', 'PERMISSION_DENIED', 403) }, task: async () => ({}), dispatch: async () => ({}), retry: async () => ({}), cancel: async () => ({}), eligibility: async () => ({}) }
  const c = new ProductionController({ api, ...nothing }); await c.open(1)
  assert.equal(c.state.loading, false); assert.equal(c.state.view, null); assert.match(c.state.error, /无权限/)
})

test('StrictMode 回歸：元件卸載（dispose）後重新掛載仍能重新載入，在途結果被作廢而不是卡在 loading', async () => {
  const b = fakeBackend(); const c = mk(b)
  const gate = deferred(); const real = b.api.view
  b.api.view = async (pid) => { await gate.promise; return real(pid) }
  const first = c.open(1)          // 第一次掛載：請求在途
  c.dispose()                      // StrictMode 模擬卸載：作廢在途請求
  b.api.view = real
  await c.open(1)                  // 重新掛載：必須重新載入
  gate.resolve(); await first
  assert.equal(c.state.loading, false); assert.ok(c.state.view); assert.equal(c.state.shotId, SHOT)
})
