import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { ProductionController } from '../src/features/printfilm-studio/production/productionController.ts'
import { createProductionApi } from '../src/features/printfilm-studio/production/productionApi.ts'
import { shotAssetIssues, shotAssetsInput } from '../src/features/printfilm-studio/production/productionModel.ts'
import { productionVideoModelOptions, resolveProductionModelId } from '../src/features/printfilm-studio/production/productionModelOptions.ts'

const fx = JSON.parse(readFileSync(new URL('./fixtures/production-contract.json', import.meta.url), 'utf8'))
const clone = (v) => JSON.parse(JSON.stringify(v))
const SHOT = 'shot-01'
const deferred = () => { let resolve, reject; const promise = new Promise((a, b) => { resolve = a; reject = b }); return { promise, resolve, reject } }
const nothing = { setTimer: () => 0, clearTimer: () => {} }
const tick = () => new Promise((r) => setImmediate(r))

/** 與後端 production_shot_assets 同形的回應（由真實契約快照 view_ready 推導）。 */
function assetsResponse(version = 10, patch = (r) => r) {
  const view = fx.view_ready, shot = view.shots[SHOT]
  const ids = shot.asset_ids
  return patch({
    project_id: 1, shot_id: SHOT, document_version: version, asset_ids: [...ids], asset_revisions: clone(shot.asset_revisions),
    assets: ids.map((id) => (view.assets[id] ? { ...clone(view.assets[id]), present: true } : { asset_id: id, present: false })),
  })
}
function fakeApi(over = {}) {
  const calls = []
  const api = {
    view: async (pid) => { calls.push(['view', pid]); const v = clone(fx.view_ready); v.document_version = 10; return v },
    task: async (pid, sid) => { calls.push(['task', pid, sid]); return { project_id: pid, shot_id: sid, document_version: 10, shot_task: null, task: null, failure: null, upstream: null, retry: { eligible: false, code: 'NO_PREVIOUS_TASK', mode: null, message: 'x' } } },
    shotAssets: async (pid, sid) => { calls.push(['assets', pid, sid]); return assetsResponse() },
    ...over,
  }
  return { api, calls }
}

// ---------------------------------------------------------------- API
test('API：shotAssets 打 GET …/production/shots/{shotId}/assets，shotId 會 URL 編碼', async () => {
  const seen = []
  const api = createProductionApi(async (path, init) => { seen.push([path, init?.method || 'GET']); return {} })
  await api.shotAssets(7, 'shot-01'); await api.shotAssets(7, 'a/b c')
  assert.deepEqual(seen, [
    ['/api/printfilm-studio/projects/7/production/shots/shot-01/assets', 'GET'],
    ['/api/printfilm-studio/projects/7/production/shots/a%2Fb%20c/assets', 'GET'],
  ])
})

// ---------------------------------------------------------------- 資產語意（shotAssetIssues 維持）
test('shotAssetsInput：present=false 不進 map → 語意仍是「缺少」；已確認且版本一致 → 無問題', () => {
  const ok = shotAssetsInput(assetsResponse())
  assert.deepEqual(shotAssetIssues(ok.shot, ok.assets), { missing: [], unconfirmed: [], outdated: [] })
  const ghost = shotAssetsInput(assetsResponse(10, (r) => { r.asset_ids.push('ghost'); r.assets.push({ asset_id: 'ghost', present: false }); return r }))
  assert.deepEqual(shotAssetIssues(ghost.shot, ghost.assets).missing, ['ghost'])
})
test('shotAssetsInput：未確認／版本過期的判定與舊 view.assets 組合法一致', () => {
  const first = fx.view_ready.shots[SHOT].asset_ids[0]
  const unconfirmed = shotAssetsInput(assetsResponse(10, (r) => { r.assets[0].status = 'draft'; return r }))
  assert.deepEqual(shotAssetIssues(unconfirmed.shot, unconfirmed.assets).unconfirmed, [first])
  const outdated = shotAssetsInput(assetsResponse(10, (r) => { r.assets[0].revision = Number(r.asset_revisions[first]) + 1; return r }))
  assert.deepEqual(shotAssetIssues(outdated.shot, outdated.assets).outdated, [first])
  // 與舊作法（shot.asset_ids ＋ view.assets）同輸入同結果
  const view = clone(fx.view_ready); view.assets[first].revision = Number(view.shots[SHOT].asset_revisions[first]) + 1
  assert.deepEqual(shotAssetIssues(view.shots[SHOT], view.assets), shotAssetIssues(outdated.shot, outdated.assets))
})

// ---------------------------------------------------------------- 控制器
test('控制器：open 後以單鏡資產端點載入，並記錄呼叫（不是只靠 view.assets）', async () => {
  const { api, calls } = fakeApi()
  const c = new ProductionController({ api, ...nothing })
  await c.open(1)
  assert.deepEqual(calls.filter((x) => x[0] === 'assets'), [['assets', 1, SHOT]])
  assert.equal(c.state.shotAssets.shot_id, SHOT)
  assert.equal(c.state.assetsError, '')
})
test('控制器：selectShot 先清空舊鏡資產並重新載入', async () => {
  const { api, calls } = fakeApi()
  const c = new ProductionController({ api, ...nothing })
  await c.open(1)
  const second = clone(fx.view_ready.shots[SHOT]); second.shot_id = 'shot-02'; second.order = 2
  const baseView = api.view
  api.view = async (pid) => { const v = await baseView(pid); v.shots['shot-02'] = second; return v }
  await c.reload()
  const gate = deferred()
  api.shotAssets = async (pid, sid) => { calls.push(['assets', pid, sid]); await gate.promise; return { ...assetsResponse(), shot_id: sid } }
  const pending = c.selectShot('shot-02')
  assert.equal(c.state.shotAssets, null)            // 切鏡當下不得殘留上一鏡資產
  gate.resolve(); await pending
  assert.equal(c.state.shotAssets.shot_id, 'shot-02')
})
test('控制器：專案切換後，舊專案晚到的資產回應被丟棄', async () => {
  const slow = deferred()
  const { api } = fakeApi({ shotAssets: async (pid) => { if (pid === 1) { await slow.promise; return assetsResponse(10, (r) => { r.project_id = 1; r.asset_ids = ['STALE']; return r }) } return assetsResponse(10, (r) => { r.project_id = 2; return r }) } })
  const c = new ProductionController({ api, ...nothing })
  const first = c.open(1); await tick()
  await c.open(2)
  slow.resolve(); await first
  assert.equal(c.state.projectId, 2)
  assert.equal(c.state.shotAssets.project_id, 2)
  assert.deepEqual(c.state.shotAssets.asset_ids, fx.view_ready.shots[SHOT].asset_ids)
})
test('控制器：較舊 document_version 的資產回應不覆蓋較新的', async () => {
  const { api } = fakeApi()
  const c = new ProductionController({ api, ...nothing })
  await c.open(1)
  api.shotAssets = async () => assetsResponse(12, (r) => { r.asset_ids = ['new']; return r })
  await c.refreshShotAssets(SHOT)
  assert.equal(c.state.shotAssets.document_version, 12)
  api.shotAssets = async () => assetsResponse(11, (r) => { r.asset_ids = ['old']; return r })
  await c.refreshShotAssets(SHOT)
  assert.equal(c.state.shotAssets.document_version, 12)
  assert.deepEqual(c.state.shotAssets.asset_ids, ['new'])
})
test('控制器：資產端點失敗只記 assetsError；不以 view.assets 代替、不影響視圖與任務', async () => {
  const { api } = fakeApi({ shotAssets: async () => { throw Object.assign(new Error('資產服務異常'), { status: 500 }) } })
  const c = new ProductionController({ api, ...nothing })
  await c.open(1)
  assert.equal(c.state.shotAssets, null)
  assert.match(c.state.assetsError, /資產服務異常/)
  assert.ok(c.state.view); assert.equal(c.state.error, '')
})
test('控制器：切鏡後舊鏡晚到的資產回應被丟棄', async () => {
  const { api } = fakeApi()
  const c = new ProductionController({ api, ...nothing })
  await c.open(1)
  const late = deferred()
  api.shotAssets = async () => { await late.promise; return assetsResponse(99, (r) => { r.shot_id = SHOT; return r }) }
  const p = c.refreshShotAssets(SHOT)
  c.state = { ...c.state, shotId: 'other-shot' }
  late.resolve(); await p
  assert.notEqual(c.state.shotAssets?.document_version, 99)
})

// ---------------------------------------------------------------- 模型庫選項
const lib = (models) => ({ schema_version: 1, discovery_enabled: true, models, loras: [], root_errors: [], runtime_note: '' })
const model = (id, extra = {}) => ({ id, name: `Name ${id}`, version: '1', family: 'f', architecture: 'a', capabilities: ['video'], status: 'ready', discovery_status: 'ok', adapter_status: 'ok', adapter_id: null, runtime_compatibility: 'ok', selectable: true, selection_blocker: null, components: [], errors: [], ...extra })
test('模型選項：只取模型庫中具 video 能力者；id／名稱完全來自目錄，替換目錄即替換選單', () => {
  const a = productionVideoModelOptions(lib([model('m-alpha'), model('img-only', { capabilities: ['image'] }), model('m-beta', { dispatchable: true })]))
  assert.deepEqual(a.map((o) => o.id), ['m-alpha', 'm-beta'])
  assert.equal(a[0].label, 'Name m-alpha')
  const b = productionVideoModelOptions(lib([model('another-video-model')]))
  assert.deepEqual(b.map((o) => o.id), ['another-video-model'])
  assert.deepEqual(productionVideoModelOptions(null), [])
})
test('模型選項：不可選模型保留但 disabled 並附原因；dispatchable 標已驗證', () => {
  const [ok, locked, verified] = productionVideoModelOptions(lib([
    model('ok'), model('locked', { selectable: false, selection_blocker: '缺少引擎適配器' }), model('v', { dispatchable: true }),
  ]))
  assert.equal(ok.disabled, false); assert.equal(ok.hint, '待實機驗證')
  assert.equal(locked.disabled, true); assert.equal(locked.hint, '缺少引擎適配器')
  assert.equal(verified.hint, '已驗證')
})
test('模型選項：configurable 優先於 selectable', () => {
  const [o] = productionVideoModelOptions(lib([model('c', { selectable: false, configurable: true })]))
  assert.equal(o.disabled, false)
})
test('resolveProductionModelId：保留仍可選的目前值；否則第一個可選；全不可選回空（不得派發）', () => {
  const opts = productionVideoModelOptions(lib([model('x', { selectable: false }), model('y'), model('z')]))
  assert.equal(resolveProductionModelId('z', opts), 'z')
  assert.equal(resolveProductionModelId('x', opts), 'y')      // 目前值被鎖 → 換到第一個可選
  assert.equal(resolveProductionModelId('gone', opts), 'y')   // 模型被替換掉 → 換
  assert.equal(resolveProductionModelId('', opts), 'y')
  assert.equal(resolveProductionModelId('y', productionVideoModelOptions(lib([model('q', { selectable: false })]))), '')
  assert.equal(resolveProductionModelId('y', []), '')
})

// ---------------------------------------------------------------- 面板接線（原始碼契約）
const panel = readFileSync(new URL('../src/features/printfilm-studio/production/ProductionPanel.tsx', import.meta.url), 'utf8')
test('面板接線：模型來自 modelLibrary（getModelLibraryCatalog），不再用 catalogVideoModels／媒體總目錄', () => {
  assert.match(panel, /getModelLibraryCatalog\(\)/)
  assert.match(panel, /productionVideoModelOptions\(library\)/)
  assert.match(panel, /resolveProductionModelId\(modelId, models\)/)
  assert.doesNotMatch(panel, /catalogVideoModels|useMediaModelsCatalog|resolveCatalogModelSelection/)
  assert.doesNotMatch(panel, /models\[0\]\?\.id \|\| ''/)       // 不再有「沒選就偷用第一個」的派發後備
  assert.match(panel, /controller\.generate\(\{ model_id: modelId \}\)/)
})
test('面板接線：ShotInfo 資產只來自 shotAssets（後端端點），不再 shot.asset_ids＋view.assets 組合', () => {
  const info = panel.slice(panel.indexOf('function ShotInfo'), panel.indexOf('function DirectorFields'))
  assert.match(info, /shotAssetsInput\(shotAssets\)/)
  assert.doesNotMatch(info, /view\.assets/)
  assert.doesNotMatch(info, /(?<![.\w])shot\.asset_ids/)
  assert.match(info, /资产读取失败/)
  assert.match(panel, /shotAssets=\{state\.shotAssets\} assetsError=\{state\.assetsError\}/)
  assert.doesNotMatch(panel, /function shotAssetIssues/)        // 單一來源：productionModel.shotAssetIssues
})

test('控制器：失敗後再成功會清掉 assetsError', async () => {
  let fail = true
  const { api } = fakeApi({ shotAssets: async () => { if (fail) throw new Error('暫時失敗'); return assetsResponse() } })
  const c = new ProductionController({ api, ...nothing })
  await c.open(1)
  assert.match(c.state.assetsError, /暫時失敗/)
  fail = false
  await c.refreshShotAssets(SHOT)
  assert.equal(c.state.assetsError, '')
  assert.equal(c.state.shotAssets.shot_id, SHOT)
})
test('面板接線：只採用「屬於目前鏡頭」的資產回應；不可選模型以 disabled 呈現', () => {
  assert.match(panel, /shotAssets && shotAssets\.shot_id === shot\.shot_id \? shotAssetsInput\(shotAssets\) : null/)
  assert.match(panel, /<option key=\{m\.id\} value=\{m\.id\} disabled=\{m\.disabled\}/)
})
