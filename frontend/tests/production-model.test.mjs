import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import {
  deriveStages, actionState, failureText, reconcileShotTask, isVideoWrittenBack, isProductionManagedNode, legacyPollEligible,
  isNewerOrSame, intentKey, newClientRequestId, shotAssetIssues,
} from '../src/features/printfilm-studio/production/productionModel.ts'

// 真實後端回應快照（backend/tests/test_uni10_production_ui_flow.py 產生並校驗結構）
const fx = JSON.parse(readFileSync(new URL('./fixtures/production-contract.json', import.meta.url), 'utf8'))
const clone = (v) => JSON.parse(JSON.stringify(v))
const SHOT = 'shot-01'
/** 以後端快照組出「某任務狀態下」的產線視圖與任務狀態。 */
const withTask = (taskStatus) => {
  const view = clone(fx.view_ready)
  view.shots[SHOT].video_task = clone(taskStatus.shot_task)
  return { view, status: taskStatus }
}
const stateOf = (view, status, key) => deriveStages(view, SHOT, status).find((s) => s.key === key)

test('四階段顯示：後端就緒資料 → 資產/分鏡/預演 COMPLETED，影片 READY', () => {
  const stages = deriveStages(fx.view_ready, SHOT, null)
  assert.deepEqual(stages.map((s) => s.key), ['assets', 'storyboard', 'previs', 'video'])
  assert.deepEqual(stages.map((s) => s.state), ['COMPLETED', 'COMPLETED', 'COMPLETED', 'READY'])
  assert.match(stages[2].detail, /SHA256 [0-9a-f]{12}/)
})

test('顯示語意是映射而非後端字串：後端 pending/generating → RUNNING', () => {
  const { view, status } = withTask(fx.task_running)
  view.shots[SHOT].video_task.status = 'generating'
  assert.equal(stateOf(view, status, 'video').state, 'RUNNING')
  view.shots[SHOT].video_task.status = 'pending'
  assert.equal(stateOf(view, status, 'video').state, 'RUNNING')
})

test('QC PASS：completed 必須 QC PASS 且成片屬於該任務（已回寫）', () => {
  const view = clone(fx.view_done), shot = view.shots[SHOT]
  assert.equal(isVideoWrittenBack(shot), true)
  assert.equal(stateOf(view, fx.task_done, 'video').state, 'COMPLETED')
  // completed 但 QC 非 PASS → 不得顯示為完成
  shot.video.qc_status = 'NOT_RUN'
  assert.equal(isVideoWrittenBack(shot), false)
  assert.equal(stateOf(view, fx.task_done, 'video').state, 'BLOCKED')
  // completed 但成片屬於別的任務（尚未回寫本任務）→ 不是完成
  const other = clone(fx.view_done); other.shots[SHOT].video.task_id = 'task-999999'
  assert.equal(isVideoWrittenBack(other.shots[SHOT]), false)
})

test('QC FAIL：qc_failed → FAILED，無可播放成片，retry 資格來自後端', () => {
  const view = clone(fx.view_ready), shot = view.shots['shot-03'] || view.shots[SHOT]
  shot.video_task = clone(fx.task_qc_failed.shot_task); shot.video = null
  const stage = deriveStages(view, shot.shot_id, fx.task_qc_failed)[3]
  assert.equal(stage.state, 'FAILED')
  assert.equal(isVideoWrittenBack(shot), false)
  const a = actionState(shot, fx.task_qc_failed, { canEdit: true, busy: false, hasModel: true })
  assert.deepEqual([a.generate.enabled, a.cancel.enabled, a.retry.enabled], [false, false, true])
  assert.equal(fx.task_qc_failed.failure.category, 'qc_failed')
})

test('Stale 狀態：分鏡/Previs 過期 → 對應階段 BLOCKED，且不可生成', () => {
  const view = clone(fx.view_ready), shot = view.shots[SHOT]
  shot.stale = true; shot.stale_reason = 'asset char-hero changed'
  assert.equal(stateOf(view, null, 'storyboard').state, 'BLOCKED')
  assert.equal(stateOf(view, null, 'previs').state, 'BLOCKED')
  assert.equal(actionState(shot, null, { canEdit: true, busy: false, hasModel: true }).generate.enabled, false)
  // Previs 與分鏡修訂不符
  const v2 = clone(fx.view_ready); v2.shots[SHOT].revision += 1
  assert.equal(stateOf(v2, null, 'previs').state, 'BLOCKED')
  // 任務 stale
  const v3 = clone(fx.view_ready); v3.shots[SHOT].video_task = { ...clone(fx.task_done.shot_task), status: 'stale' }
  assert.equal(stateOf(v3, null, 'video').state, 'BLOCKED')
})

test('資產：缺少 / 未確認 / 版本過期各自映射', () => {
  const view = clone(fx.view_ready), shot = view.shots[SHOT]
  view.assets['char-hero'].status = 'draft'
  assert.equal(stateOf(view, null, 'assets').state, 'READY')
  assert.deepEqual(shotAssetIssues(shot, view.assets).unconfirmed, ['char-hero'])
  delete view.assets['char-hero']
  assert.equal(stateOf(view, null, 'assets').state, 'BLOCKED')
  assert.match(stateOf(view, null, 'assets').detail, /缺少/)
  const v2 = clone(fx.view_ready); v2.assets['char-hero'].revision = 5
  assert.equal(stateOf(v2, null, 'assets').state, 'BLOCKED')
  assert.equal(deriveStages({ ...clone(fx.view_ready), assets: {}, shots: {}, status: { ...fx.view_ready.status, unconfirmed_assets: [] } }, null, null)[0].state, 'NOT_STARTED')
})

test('取消：只有進行中且尚未請求取消時可用；請求後等待上游確認', () => {
  const { view, status } = withTask(fx.task_running)
  const shot = view.shots[SHOT]; shot.video_task.status = 'generating'
  assert.equal(actionState(shot, status, { canEdit: true, busy: false, hasModel: true }).cancel.enabled, true)
  const asked = clone(status); asked.task.status = 'cancel_requested'; asked.task.cancel_requested = true
  const a = actionState(shot, asked, { canEdit: true, busy: false, hasModel: true })
  assert.equal(a.cancel.enabled, false); assert.match(a.cancel.reason, /等待上游/)
  assert.match(deriveStages(view, SHOT, asked)[3].detail, /取消中/)
})

test('重試/恢復：按鈕取決於後端 eligibility，不自行推測', () => {
  const cancelled = withTask(fx.task_cancelled)
  assert.equal(cancelled.view.shots[SHOT].video_task.status, 'cancelled')
  assert.equal(stateOf(cancelled.view, cancelled.status, 'video').state, 'FAILED')
  const opt = { canEdit: true, busy: false, hasModel: true }
  assert.equal(actionState(cancelled.view.shots[SHOT], cancelled.status, opt).retry.enabled, true)
  // 後端說不可重試（上游仍在執行）→ 按鈕關閉並顯示原因
  const blocked = clone(cancelled.status); blocked.retry = { eligible: false, code: 'UPSTREAM_STILL_RUNNING', mode: null, message: 'upstream engine task has not been confirmed terminated; retry refused' }
  const a = actionState(cancelled.view.shots[SHOT], blocked, opt)
  assert.equal(a.retry.enabled, false); assert.match(a.retry.reason, /not been confirmed terminated/)
  // 尚未讀到資格 → 不可點
  assert.equal(actionState(cancelled.view.shots[SHOT], null, opt).retry.enabled, false)
  // 恢復（giveup）：視圖仍顯示 pending，但後端給 recover_giveup
  const giveup = withTask(fx.task_giveup)
  const g = actionState(giveup.view.shots[SHOT], giveup.status, opt)
  assert.deepEqual([g.retry.enabled, g.retry.mode], [true, 'recover_giveup'])
  assert.equal(stateOf(giveup.view, giveup.status, 'video').state, 'BLOCKED') // 後端 shot_task 仍為 pending，但回寫已放棄
})

test('失敗詳情：顯示後端失敗原因與回寫放棄原因', () => {
  const failed = withTask(fx.task_failed)
  assert.ok(failureText(failed.view.shots[SHOT], failed.status).length > 0)
  const giveup = withTask(fx.task_giveup)
  assert.match(failureText(giveup.view.shots[SHOT], giveup.status), /自动回写已放弃：.*canvas storage unavailable/)
})

test('無編輯權限或操作進行中：全部關閉', () => {
  const { view, status } = withTask(fx.task_cancelled)
  for (const opts of [{ canEdit: false, busy: false, hasModel: true }, { canEdit: true, busy: true, hasModel: true }]) {
    const a = actionState(view.shots[SHOT], status, opts)
    assert.deepEqual([a.generate.enabled, a.cancel.enabled, a.retry.enabled], [false, false, false])
  }
  assert.equal(actionState(clone(fx.view_ready).shots[SHOT], null, { canEdit: true, busy: false, hasModel: false }).generate.enabled, false)
})

test('G9：晚到結果不可復活已終態任務，qc_failed/cancelled 不被 completed 覆蓋', () => {
  const t = (status, id = 'task-1') => ({ task_id: id, status })
  assert.equal(reconcileShotTask(t('cancelled'), t('generating')).status, 'cancelled')
  assert.equal(reconcileShotTask(t('qc_failed'), t('completed')).status, 'qc_failed')
  assert.equal(reconcileShotTask(t('cancelled'), t('completed')).status, 'cancelled')
  assert.equal(reconcileShotTask(t('stale'), t('completed')).status, 'stale')
  assert.equal(reconcileShotTask(t('failed'), t('pending')).status, 'failed')
  // 新任務（不同 task_id）可正常取代舊任務
  assert.equal(reconcileShotTask(t('cancelled', 'task-1'), t('pending', 'task-2')).task_id, 'task-2')
  assert.equal(reconcileShotTask(t('pending'), t('completed')).status, 'completed')
  assert.equal(isNewerOrSame(5, 4), false); assert.equal(isNewerOrSame(5, 5), true); assert.equal(isNewerOrSame(null, 1), true)
})

test('G9：Production 管理的節點不參與一般任務輪詢，也不會被覆寫', () => {
  const terminal = new Set(['completed', 'succeeded', 'failed', 'cancelled'])
  // S2 回寫寫出的 qc_blocked 節點：舊邏輯會把它當非終態繼續輪詢並覆寫成 completed
  const qcBlocked = { id: 'video:shot-01', data: { taskId: 'task-7', status: 'qc_blocked', qcStatus: 'FAIL', shotId: 'shot-01' } }
  assert.equal(isProductionManagedNode(qcBlocked), true)
  assert.equal(legacyPollEligible(qcBlocked, terminal), false)
  assert.equal(isProductionManagedNode({ id: 'x1', data: { shotId: 'shot-9' } }), true)
  assert.equal(isProductionManagedNode({ id: 'director3d:shot-01' }), true)
  // 一般節點仍照舊輪詢；終態或沒有 task- 前綴不輪詢
  assert.equal(legacyPollEligible({ id: 'n1', data: { taskId: 'task-3', status: 'running' } }, terminal), true)
  assert.equal(legacyPollEligible({ id: 'n1', data: { taskId: 'task-3', status: 'completed' } }, terminal), false)
  assert.equal(legacyPollEligible({ id: 'n1', data: { taskId: 'abc' } }, terminal), false)
})

test('冪等金鑰：意圖鍵穩定、client_request_id 每次不同', () => {
  assert.equal(intentKey('dispatch', 's', 'sha', 1), intentKey('dispatch', 's', 'sha', 1))
  assert.notEqual(intentKey('dispatch', 's', 'sha', 1), intentKey('retry', 's', 'sha', 1, 'task-1'))
  assert.notEqual(newClientRequestId(), newClientRequestId())
  assert.ok(newClientRequestId('pf').length <= 128)
})
