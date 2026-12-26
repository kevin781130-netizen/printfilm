import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { ProductionController } from '../src/features/printfilm-studio/production/productionController.ts'
import { createProductionApi } from '../src/features/printfilm-studio/production/productionApi.ts'
import { buildEstimateRequest, parseToolEstimate, estimateLabel, ESTIMATE_DISCLAIMER } from '../src/features/printfilm-studio/production/productionModel.ts'

const fx = JSON.parse(readFileSync(new URL('./fixtures/production-contract.json', import.meta.url), 'utf8'))
const clone = (v) => JSON.parse(JSON.stringify(v))
const SHOT = 'shot-01'
const GOOD = { estimate_fen: 350, estimate_yuan: 3.5, billing_enabled: true, billing_mode: 'fixed_media', price_version: 3, items: [] }
const tick = () => new Promise((r) => setTimeout(r, 0))

/** estimate：'ok'｜'fail'｜'defer'（手動 resolve）｜'hang'（永不回應，靠逾時）；timers 收集 setTimer 供測試觸發。 */
function setup({ estimate = 'ok', result = GOOD, extraShot = false } = {}) {
  const calls = []
  const pending = []
  const timers = []
  const view = () => {
    const v = clone(fx.view_ready)
    if (extraShot) { const s2 = clone(v.shots[SHOT]); s2.shot_id = 'shot-02'; s2.order = 2; v.shots['shot-02'] = s2 }
    return v
  }
  const api = {
    view: async () => view(),
    task: async (pid, sid) => ({ project_id: pid, shot_id: sid, document_version: 10, shot_task: null, task: null, failure: null, upstream: null, retry: { eligible: false, code: 'X', mode: null, message: '' } }),
    shotAssets: async (pid, sid) => ({ project_id: pid, shot_id: sid, document_version: 10, asset_ids: [], asset_revisions: {}, assets: [] }),
    agentSessions: async () => ({ sessions: [] }),
    estimateTool: (body, signal) => {
      calls.push(['estimateTool', clone(body), Boolean(signal)])
      if (estimate === 'fail') return Promise.reject(new Error('後端 503'))
      if (estimate === 'defer') return new Promise((resolve) => { pending.push(resolve) })
      if (estimate === 'hang') return new Promise(() => {})
      return Promise.resolve(clone(result))
    },
  }
  const ctrl = new ProductionController({
    api, estimateTimeoutMs: 15000,
    setTimer: (fn, ms) => { timers.push({ fn, ms, cleared: false }); return timers.length - 1 },
    clearTimer: (h) => { if (timers[h]) timers[h].cleared = true },
  })
  return { ctrl, calls, pending, timers }
}

// ---------------------------------------------------------------- API 契約
test('API 契約：estimateTool 以 POST /api/tools/estimate 送出 body 並帶 signal；body 不含計費歸屬欄位', async () => {
  const seen = []
  const api = createProductionApi(async (path, init) => { seen.push([path, init?.method, JSON.parse(init.body), Boolean(init.signal)]); return GOOD })
  const body = buildEstimateRequest({ target_duration_sec: 6 }, 'm1')
  await api.estimateTool(body, new AbortController().signal)
  assert.deepEqual(seen, [['/api/tools/estimate', 'POST', { tool_id: 't2v', model_id: 'm1', resolution: '480p', ratio: '16:9', duration: '6s', video_mode: 'text_to_video', references: [] }, true]])
  assert.ok(!('billing_owner_id' in seen[0][2]) && !('operator_user_id' in seen[0][2]))
})

test('契約：請求鍵與後端 ToolEstimateRequest（extra=forbid）一致', () => {
  const backend = readFileSync(new URL('../../backend/app/schemas_tools.py', import.meta.url), 'utf8')
  const block = backend.slice(backend.indexOf('class ToolEstimateRequest'), backend.indexOf('class ToolReferenceAssetOut'))
  const fields = [...block.matchAll(/^    (\w+):/gm)].map((m) => m[1])
  for (const key of Object.keys(buildEstimateRequest(null, 'm'))) assert.ok(fields.includes(key), `${key} 不在後端 schema`)
  const resp = readFileSync(new URL('../../backend/app/api/tools.py', import.meta.url), 'utf8')
  for (const key of ['estimate_fen', 'estimate_yuan', 'billing_enabled']) assert.ok(resp.includes(`"${key}"`), `${key} 不在後端回應`)
})

// ---------------------------------------------------------------- 純函式
test('buildEstimateRequest：秒數取整、至少 1 秒、預設 480p／16:9、無參考素材', () => {
  assert.equal(buildEstimateRequest({ target_duration_sec: 5.6 }, 'm').duration, '6s')
  assert.equal(buildEstimateRequest({ target_duration_sec: 0.2 }, 'm').duration, '1s')
  assert.equal(buildEstimateRequest({ target_duration_sec: 0 }, 'm').duration, '1s')
  assert.equal(buildEstimateRequest(null, 'm').duration, '5s')
  const r = buildEstimateRequest({}, 'mx')
  assert.deepEqual([r.model_id, r.resolution, r.ratio, r.video_mode, r.references], ['mx', '480p', '16:9', 'text_to_video', []])
})

test('parseToolEstimate：成功、字串金額、缺欄位、型別錯、負數、分元不一致、非物件', () => {
  assert.deepEqual(parseToolEstimate(GOOD), { estimate_fen: 350, estimate_yuan: 3.5, billing_enabled: true })
  assert.equal(parseToolEstimate({ ...GOOD, estimate_yuan: '3.50' }).estimate_yuan, 3.5)
  assert.deepEqual(parseToolEstimate({ estimate_fen: 0, estimate_yuan: 0, billing_enabled: false }), { estimate_fen: 0, estimate_yuan: 0, billing_enabled: false })
  for (const bad of [
    { ...GOOD, estimate_fen: undefined }, { ...GOOD, estimate_yuan: undefined }, { ...GOOD, billing_enabled: undefined },
    { ...GOOD, estimate_fen: '350' }, { ...GOOD, estimate_yuan: 'abc' }, { ...GOOD, estimate_yuan: '' }, { ...GOOD, billing_enabled: 'true' },
    { ...GOOD, estimate_fen: -1, estimate_yuan: -0.01 }, { ...GOOD, estimate_fen: Number.NaN }, { ...GOOD, estimate_yuan: 99 },
    null, undefined, 'x', [], {},
  ]) assert.throws(() => parseToolEstimate(bad), /估價回應/, JSON.stringify(bad))
})

test('estimateLabel：金額、未啟用計費不冒充金額、空值', () => {
  assert.equal(estimateLabel({ estimate_fen: 350, estimate_yuan: 3.5, billing_enabled: true }), '預估 ¥3.50')
  assert.match(estimateLabel({ estimate_fen: 0, estimate_yuan: 0, billing_enabled: false }), /未啟用計費/)
  assert.equal(estimateLabel(null), '')
  assert.equal(ESTIMATE_DISCLAIMER, '估價僅供參考，實際計費以生成結果為準')
})

// ---------------------------------------------------------------- 控制器
test('成功：以鏡頭秒數與所選模型呼叫估價，記錄 shot／model／秒數綁定', async () => {
  const { ctrl, calls } = setup()
  await ctrl.open(1)
  const quote = await ctrl.quoteCurrentShot('m1')
  assert.equal(quote.estimate_yuan, 3.5)
  assert.equal(ctrl.state.quoteError, '')
  assert.equal(ctrl.state.quoting, false)
  assert.deepEqual([ctrl.state.quoteShotId, ctrl.state.quoteModelId], [SHOT, 'm1'])
  const dur = Number(clone(fx.view_ready).shots[SHOT].target_duration_sec ?? 5)
  assert.equal(ctrl.state.quoteDurationSec, dur)
  assert.equal(calls.length, 1)
  assert.equal(calls[0][1].model_id, 'm1'); assert.equal(calls[0][1].tool_id, 't2v'); assert.ok(calls[0][2])
})

test('失敗：後端錯誤只記明確錯誤、quote 清空、不阻擋後續動作（可再次估價）', async () => {
  const { ctrl } = setup({ estimate: 'fail' })
  await ctrl.open(1)
  assert.equal(await ctrl.quoteCurrentShot('m1'), null)
  assert.match(ctrl.state.quoteError, /^估價暫不可用：後端 503/)
  assert.equal(ctrl.state.quote, null); assert.equal(ctrl.state.quoting, false)
  assert.equal(ctrl.state.error, '')
  assert.equal(ctrl.state.view !== null && ctrl.state.shotId, SHOT)
  assert.equal(await ctrl.quoteCurrentShot('m1'), null)   // 沒有卡死
})

test('缺欄位：回應缺 estimate_yuan／型別錯 → 明確錯誤，不顯示任何數字', async () => {
  for (const bad of [{ estimate_fen: 350, billing_enabled: true }, {}, { estimate_fen: 'x', estimate_yuan: 3.5, billing_enabled: true }]) {
    const { ctrl } = setup({ result: bad })
    await ctrl.open(1)
    assert.equal(await ctrl.quoteCurrentShot('m1'), null)
    assert.match(ctrl.state.quoteError, /估價暫不可用：估價回應/)
    assert.equal(ctrl.state.quote, null); assert.equal(ctrl.state.quoting, false)
  }
})

test('逾時：計時器觸發 → abort＋明確逾時錯誤、quoting 復位；計時 15000ms；完成後清除計時器', async () => {
  const { ctrl, timers } = setup({ estimate: 'hang' })
  await ctrl.open(1)
  const p = ctrl.quoteCurrentShot('m1')
  await tick()
  const t = timers.filter((x) => x.ms === 15000)
  assert.equal(t.length, 1); assert.equal(ctrl.state.quoting, true)
  t[0].fn()
  assert.equal(await p, null)
  assert.match(ctrl.state.quoteError, /估價逾時（15 秒）/)
  assert.equal(ctrl.state.quote, null); assert.equal(ctrl.state.quoting, false)
  assert.ok(t[0].cleared)
  const ok = setup()
  await ok.ctrl.open(1); await ok.ctrl.quoteCurrentShot('m1')
  assert.ok(ok.timers.filter((x) => x.ms === 15000).every((x) => x.cleared), '成功後須清除逾時計時器')
})

test('未選模型：不呼叫端點，提示選模型', async () => {
  const { ctrl, calls } = setup()
  await ctrl.open(1)
  assert.equal(await ctrl.quoteCurrentShot(''), null)
  assert.equal(calls.length, 0); assert.equal(ctrl.state.quoteError, '請先選擇視頻模型')
})

test('在途守衛：切鏡／換模型／換專案後晚到的估價一律丟棄且 quoting 不卡死', async () => {
  for (const act of [(c) => c.selectShot('shot-02'), (c) => c.invalidateQuote(), (c) => c.open(2)]) {
    const { ctrl, pending } = setup({ estimate: 'defer', extraShot: true })
    await ctrl.open(1)
    const p = ctrl.quoteCurrentShot('m1')
    await tick()
    assert.equal(ctrl.state.quoting, true)
    await act(ctrl)
    assert.equal(ctrl.state.quoting, false)
    pending.shift()?.(clone(GOOD))
    assert.equal(await p, null)
    assert.equal(ctrl.state.quote, null)
    assert.equal(ctrl.state.quoteShotId, null)
  }
})

test('切鏡作廢舊估價；估價在途時重複點擊不重複呼叫', async () => {
  const { ctrl, calls, pending } = setup({ extraShot: true, estimate: 'defer' })
  await ctrl.open(1)
  const p1 = ctrl.quoteCurrentShot('m1'); await tick()
  assert.equal(await ctrl.quoteCurrentShot('m1'), null)
  assert.equal(calls.length, 1)
  pending.shift()(clone(GOOD)); await p1
  assert.ok(ctrl.state.quote)
  await ctrl.selectShot('shot-02')
  assert.equal(ctrl.state.quote, null)
})

// ---------------------------------------------------------------- 面板源碼契約
test('面板源碼契約：估價鈕恆可用（不隱藏）、顯示免責聲明、錯誤為 alert、顯示綁 shot+model+秒數', () => {
  const src = readFileSync(new URL('../src/features/printfilm-studio/production/ProductionPanel.tsx', import.meta.url), 'utf8')
  assert.ok(src.includes('controller.quoteCurrentShot(modelId)'))
  assert.ok(src.includes('{ESTIMATE_DISCLAIMER}'))
  assert.ok(src.includes('{state.quoteError && <p role="alert" className="pf-production-error">{state.quoteError}</p>}'))
  assert.match(src, /state\.quoteShotId === shot\.shot_id && state\.quoteModelId === modelId && state\.quoteDurationSec === shotTargetDurationSec\(shot\)/)
  assert.match(src, /useEffect\(\(\) => \{ controller\.invalidateQuote\(\) \}, \[controller, modelId\]\)/)
  assert.ok(!/quoteAvailab|已有成片，無需報價|生成前無法預估|refreshQuoteAvailability/.test(src), '不得殘留隱藏報價鈕的舊邏輯')
  const ctl = readFileSync(new URL('../src/features/printfilm-studio/production/productionController.ts', import.meta.url), 'utf8')
  assert.ok(!/workflow\/quote|quoteWorkflow|api\.canvas/.test(ctl))
  assert.ok(!/startWorkflow|dispatch\(/.test(ctl.slice(ctl.indexOf('async quoteCurrentShot'), ctl.indexOf('async refreshTask'))), '估價流程不得觸發派發／執行')
})
