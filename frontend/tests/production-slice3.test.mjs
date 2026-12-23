import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { ProductionController } from '../src/features/printfilm-studio/production/productionController.ts'
import { createProductionApi } from '../src/features/printfilm-studio/production/productionApi.ts'
import { videoNodeIdForShot, agentSessionStatusLabel, quoteTotalLabel } from '../src/features/printfilm-studio/production/productionModel.ts'

const fx = JSON.parse(readFileSync(new URL('./fixtures/production-contract.json', import.meta.url), 'utf8'))
const clone = (v) => JSON.parse(JSON.stringify(v))
const SHOT = 'shot-01'
const nothing = { setTimer: () => 0, clearTimer: () => {} }

test('API 契約：canvas / agent sessions / workflow quote 端點、方法與 body', async () => {
  const seen = []
  const api = createProductionApi(async (path, init) => { seen.push([path, init?.method || 'GET', init?.body ? JSON.parse(init.body) : null]); return {} })
  await api.canvas(7); await api.agentSessions(7)
  await api.createAgentSession(7)
  await api.quoteWorkflow(7, { target_ids: ['video:shot-01'], settings: { videoModel: 'm1' }, expected_version: 10 })
  assert.deepEqual(seen, [
    ['/api/printfilm-studio/projects/7/canvas', 'GET', null],
    ['/api/printfilm-studio/projects/7/agent/sessions', 'GET', null],
    ['/api/printfilm-studio/projects/7/agent/sessions', 'POST', {}],
    ['/api/printfilm-studio/projects/7/workflow/quote', 'POST', { target_ids: ['video:shot-01'], settings: { videoModel: 'm1' }, expected_version: 10 }],
  ])
})

test('純函式：video 節點 id、會話狀態字、報價總額', () => {
  assert.equal(videoNodeIdForShot('shot-01'), 'video:shot-01')
  assert.equal(agentSessionStatusLabel('active'), '連線中')
  assert.equal(agentSessionStatusLabel('unknown-x'), 'unknown-x')
  assert.equal(quoteTotalLabel({ total: 12.5 }), '預估 ¥12.50')
  assert.equal(quoteTotalLabel(null), '')
  assert.equal(quoteTotalLabel({ total: Number.NaN }), '')
})

function fakeBackend({ canvasNodes = [], sessions = [], quoteResult = null, extraShot = false, deferCanvas = false } = {}) {
  const calls = []
  const s = { version: 10, sessions: clone(sessions), failSessions: false, created: 0, canvasPending: [], quotePending: [] }
  const view = () => {
    const v = clone(fx.view_ready); v.document_version = s.version
    if (extraShot) { const s2 = clone(v.shots[SHOT]); s2.shot_id = 'shot-02'; s2.order = 2; v.shots['shot-02'] = s2 }
    return v
  }
  const status = () => ({ project_id: 1, shot_id: SHOT, document_version: s.version, shot_task: null, task: null, failure: null, upstream: null, retry: { eligible: false, code: 'NO_PREVIOUS_TASK', mode: null, message: 'x' } })
  const api = {
    view: async (pid) => { calls.push(['view', pid]); return view() },
    task: async (pid, sid) => { calls.push(['task', pid, sid]); return status() },
    shotAssets: async (pid, sid) => { calls.push(['shotAssets', pid, sid]); return { project_id: pid, shot_id: sid, document_version: s.version, asset_ids: [], asset_revisions: {}, assets: [] } },
    canvas: (pid) => { calls.push(['canvas', pid]); if (deferCanvas) return new Promise((resolve) => { s.canvasPending.push(resolve) }); return Promise.resolve({ document: { nodes: clone(canvasNodes), edges: [] }, version: s.version, updated_at: null }) },
    resolveCanvas: (nodes) => s.canvasPending.shift()?.({ document: { nodes: clone(nodes), edges: [] }, version: s.version, updated_at: null }),
    resolveQuote: (result) => s.quotePending.shift()?.(clone(result)),
    agentSessions: async (pid) => { calls.push(['agentSessions', pid]); if (s.failSessions) throw new Error('會話讀取失敗'); return { sessions: clone(s.sessions) } },
    createAgentSession: async (pid) => { calls.push(['createAgentSession', pid]); s.created += 1; const created = { id: `sess-${s.created}`, project_id: pid, title: '新會話', model_id: null, status: 'active' }; s.sessions.push(created); return clone(created) },
    quoteWorkflow: (pid, body) => { calls.push(['quoteWorkflow', pid, body]); if (deferCanvas) return new Promise((resolve) => { s.quotePending.push(resolve) }); return quoteResult ? Promise.resolve(clone(quoteResult)) : Promise.reject(new Error('報價失敗')) },
  }
  return { s, api, calls }
}
const mk = (b) => new ProductionController({ api: b.api, ...nothing })
const QUOTE = { runId: 'run-1', items: [{ input: { id: 'video:shot-01', label: 'shot-01 · 視頻', kind: 'video', model: 'm1' }, yuan: 3.5 }], total: 3.5, settings: {}, planIds: ['video:shot-01'] }

test('sessions：載入列表、選取目前會話、重新連線建立新會話並設為目前', async () => {
  const b = fakeBackend({ sessions: [{ id: 's1', project_id: 1, title: '舊會話', model_id: null, status: 'idle' }] })
  const c = mk(b)
  await c.open(1)
  await c.refreshSessions()
  assert.deepEqual(c.state.sessions.map((s) => s.id), ['s1'])
  c.selectSession('s1'); assert.equal(c.state.activeSessionId, 's1')
  c.selectSession('不存在'); assert.equal(c.state.activeSessionId, 's1')
  const created = await c.reconnectSession()
  assert.equal(created.id, 'sess-1')
  assert.equal(c.state.activeSessionId, 'sess-1')
  assert.deepEqual(c.state.sessions.map((s) => s.id), ['s1', 'sess-1'])
  assert.equal(c.state.sessionsError, '')
})

test('sessions：讀取失敗保留既有列表，只記 sessionsError', async () => {
  const b = fakeBackend({ sessions: [{ id: 's1', project_id: 1, title: '舊會話', model_id: null, status: 'idle' }] })
  const c = mk(b)
  await c.open(1); await c.refreshSessions()
  b.s.failSessions = true
  await c.refreshSessions()
  assert.deepEqual(c.state.sessions.map((s) => s.id), ['s1'])
  assert.equal(c.state.sessionsError, '會話讀取失敗')
})

test('quote：以 video:{shot} 節點報價，帶 expected_version 與 videoModel 設定', async () => {
  const b = fakeBackend({ canvasNodes: [{ id: 'video:shot-01', type: 'video', data: {} }], quoteResult: QUOTE })
  const c = mk(b)
  await c.open(1)
  const quote = await c.quoteCurrentShot('m1')
  assert.equal(quote.total, 3.5)
  assert.equal(c.state.quote.total, 3.5)
  assert.equal(c.state.quoteError, '')
  assert.equal(c.state.quoteShotId, 'shot-01')
  assert.equal(c.state.quoteModelId, 'm1')
  const call = b.calls.find((x) => x[0] === 'quoteWorkflow')
  assert.deepEqual(call[2], { target_ids: ['video:shot-01'], settings: { videoModel: 'm1' }, expected_version: 10 })
})

test('quote：畫布無對應影片節點時不呼叫報價端點，明示錯誤', async () => {
  const b = fakeBackend({ canvasNodes: [{ id: 'text:1', type: 'text', data: {} }], quoteResult: QUOTE })
  const c = mk(b)
  await c.open(1)
  const quote = await c.quoteCurrentShot('m1')
  assert.equal(quote, null)
  assert.equal(c.state.quote, null)
  assert.match(c.state.quoteError, /尚未生成，無法預估/)
  assert.equal(b.calls.some((x) => x[0] === 'quoteWorkflow'), false)
})

test('P2-1：切鏡作廢舊報價；invalidateQuote（換模型）作廢且清綁定', async () => {
  const b = fakeBackend({ canvasNodes: [{ id: 'video:shot-01', type: 'video', data: {} }], quoteResult: QUOTE, extraShot: true })
  const c = mk(b)
  await c.open(1)
  await c.quoteCurrentShot('m1')
  assert.equal(c.state.quote.total, 3.5)
  await c.selectShot('shot-02')
  assert.equal(c.state.quote, null)
  assert.equal(c.state.quoteError, '')
  assert.equal(c.state.quoteShotId, null)
  assert.equal(c.state.quoteModelId, null)
  await c.selectShot('shot-01')
  await c.quoteCurrentShot('m1')
  c.invalidateQuote()
  assert.equal(c.state.quote, null)
  assert.equal(c.state.quoteShotId, null)
  assert.equal(c.state.quoteModelId, null)
})

test('P2-2：節點已有成片媒體時本地攔截、不呼叫報價端點', async () => {
  const b = fakeBackend({ canvasNodes: [{ id: 'video:shot-01', type: 'video', data: { mediaUrl: '/static/out.mp4' } }], quoteResult: QUOTE })
  const c = mk(b)
  await c.open(1)
  assert.equal(await c.quoteCurrentShot('m1'), null)
  assert.equal(c.state.quote, null)
  assert.match(c.state.quoteError, /已有成片，無需報價/)
  assert.equal(b.calls.some((x) => x[0] === 'quoteWorkflow'), false)
})

test('面板源碼契約：quoteError／sessionsError 皆渲染為 alert；報價顯示綁 shot+model；換模型作廢', () => {
  const src = readFileSync(new URL('../src/features/printfilm-studio/production/ProductionPanel.tsx', import.meta.url), 'utf8')
  assert.ok(src.includes('{state.quoteError && <p role="alert" className="pf-production-error">報價失敗：'))
  assert.ok(src.includes('{state.sessionsError && <p role="alert" className="pf-production-error">會話讀取失敗：'))
  assert.match(src, /state\.quoteShotId === shot\.shot_id && state\.quoteModelId === modelId/)
  assert.match(src, /useEffect\(\(\) => \{ controller\.invalidateQuote\(\) \}, \[controller, modelId\]\)/)
  assert.ok(src.includes("已有成片，無需報價"))
  assert.ok(src.includes("此鏡頭尚未生成，生成前無法預估；成片後可報價"))
  assert.ok(src.includes("state.quoteAvailability === 'no-node'"))
  assert.ok(src.includes("state.quoteAvailability === 'quotable' ? <button"))
  assert.match(src, /useEffect\(\(\) => \{ if \(shotId\) void controller\.refreshQuoteAvailability\(shotId\) \}, \[controller, shotId\]\)/)
})

test('quote：未選模型不呼叫後端；報價失敗記 quoteError 且 quote 清空', async () => {
  const b = fakeBackend({ canvasNodes: [{ id: 'video:shot-01', type: 'video', data: {} }], quoteResult: null })
  const c = mk(b)
  await c.open(1)
  assert.equal(await c.quoteCurrentShot(''), null)
  assert.match(c.state.quoteError, /選擇視頻模型/)
  assert.equal(b.calls.some((x) => x[0] === 'canvas'), false)
  await c.quoteCurrentShot('m1')
  assert.equal(c.state.quote, null)
  assert.equal(c.state.quoteError, '報價失敗')
  assert.equal(c.state.quoting, false)
})

const NODE = { id: 'video:shot-01', type: 'video', data: {} }
const tick = () => new Promise((r) => setTimeout(r, 0))

test('P2-B：報價在途時切鏡 → 丟棄在途回應、不呼叫端點、quoting 不卡死', async () => {
  const b = fakeBackend({ deferCanvas: true, extraShot: true, quoteResult: QUOTE })
  const c = mk(b)
  await c.open(1)
  const pending = c.quoteCurrentShot('m1')
  await tick()
  assert.equal(c.state.quoting, true)
  await c.selectShot('shot-02')
  assert.equal(c.state.quoting, false)
  b.api.resolveCanvas([NODE])
  assert.equal(await pending, null)
  assert.equal(c.state.quote, null)
  assert.equal(b.calls.some((x) => x[0] === 'quoteWorkflow'), false)
})

test('P2-B：報價在途時換模型（invalidateQuote）→ 丟棄、不呼叫端點、quoting 不卡死', async () => {
  const b = fakeBackend({ deferCanvas: true, quoteResult: QUOTE })
  const c = mk(b)
  await c.open(1)
  const pending = c.quoteCurrentShot('m1')
  await tick()
  c.invalidateQuote()
  assert.equal(c.state.quoting, false)
  b.api.resolveCanvas([NODE])
  assert.equal(await pending, null)
  assert.equal(b.calls.some((x) => x[0] === 'quoteWorkflow'), false)
})

test('P2-B：報價在途時換專案（open）→ epoch 守衛丟棄、不呼叫端點', async () => {
  const b = fakeBackend({ deferCanvas: true, quoteResult: QUOTE })
  const c = mk(b)
  await c.open(1)
  const pending = c.quoteCurrentShot('m1')
  await tick()
  await c.open(2)
  b.api.resolveCanvas([NODE])
  assert.equal(await pending, null)
  assert.equal(c.state.quoting, false)
  assert.equal(b.calls.some((x) => x[0] === 'quoteWorkflow'), false)
})

test('P2-B/R5：quoteWorkflow 在途時切鏡 → 第二道守衛丟棄、不寫入 quote', async () => {
  const b = fakeBackend({ deferCanvas: true, extraShot: true, quoteResult: QUOTE })
  const c = mk(b)
  await c.open(1)
  const pending = c.quoteCurrentShot('m1')
  await tick()
  b.api.resolveCanvas([NODE])
  await tick()
  assert.equal(b.calls.some((x) => x[0] === 'quoteWorkflow'), true)
  await c.selectShot('shot-02')
  b.api.resolveQuote(QUOTE)
  assert.equal(await pending, null)
  assert.equal(c.state.quote, null)
  assert.equal(c.state.quoting, false)
})

test('P2-B/R6：舊報價回來不得重置新一輪的 quoting 旗標', async () => {
  const b = fakeBackend({ deferCanvas: true, extraShot: true, quoteResult: QUOTE })
  const c = mk(b)
  await c.open(1)
  const first = c.quoteCurrentShot('m1')
  await tick()
  await c.selectShot('shot-02')
  const second = c.quoteCurrentShot('m1')
  await tick()
  assert.equal(c.state.quoting, true)
  b.api.resolveCanvas([{ id: 'video:shot-02', type: 'video', data: {} }])
  assert.equal(await first, null)
  assert.equal(c.state.quoting, true)
  b.api.resolveCanvas([{ id: 'video:shot-02', type: 'video', data: {} }])
  await tick()
  b.api.resolveQuote(QUOTE)
  assert.equal((await second)?.total, 3.5)
  assert.equal(c.state.quoting, false)
})

test('P2-A：三種資料形狀的可用性探查與端點呼叫次數', async () => {
  const cases = [
    ['無節點', [], 'no-node', 0],
    ['有節點無媒體', [NODE], 'quotable', 1],
    ['有成片 mediaUrl', [{ ...NODE, data: { mediaUrl: '/x.mp4' } }], 'written-back', 0],
    ['有成片 url', [{ ...NODE, data: { url: '/x.mp4' } }], 'written-back', 0],
    ['有成片 mediaUrls', [{ ...NODE, data: { mediaUrls: ['/x.mp4'] } }], 'written-back', 0],
  ]
  for (const [label, nodes, availability, quoteCalls] of cases) {
    const b = fakeBackend({ canvasNodes: nodes, quoteResult: QUOTE })
    const c = mk(b)
    await c.open(1)
    await c.refreshQuoteAvailability('shot-01')
    assert.equal(c.state.quoteAvailability, availability, label)
    assert.equal(c.state.quoteAvailabilityShotId, 'shot-01', label)
    await c.quoteCurrentShot('m1')
    assert.equal(b.calls.filter((x) => x[0] === 'quoteWorkflow').length, quoteCalls, label)
  }
})
