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

function fakeBackend({ canvasNodes = [], sessions = [], quoteResult = null } = {}) {
  const calls = []
  const s = { version: 10, sessions: clone(sessions), failSessions: false, created: 0 }
  const view = () => { const v = clone(fx.view_ready); v.document_version = s.version; return v }
  const status = () => ({ project_id: 1, shot_id: SHOT, document_version: s.version, shot_task: null, task: null, failure: null, upstream: null, retry: { eligible: false, code: 'NO_PREVIOUS_TASK', mode: null, message: 'x' } })
  const api = {
    view: async (pid) => { calls.push(['view', pid]); return view() },
    task: async (pid, sid) => { calls.push(['task', pid, sid]); return status() },
    shotAssets: async (pid, sid) => { calls.push(['shotAssets', pid, sid]); return { project_id: pid, shot_id: sid, document_version: s.version, asset_ids: [], asset_revisions: {}, assets: [] } },
    canvas: async (pid) => { calls.push(['canvas', pid]); return { document: { nodes: clone(canvasNodes), edges: [] }, version: s.version, updated_at: null } },
    agentSessions: async (pid) => { calls.push(['agentSessions', pid]); if (s.failSessions) throw new Error('會話讀取失敗'); return { sessions: clone(s.sessions) } },
    createAgentSession: async (pid) => { calls.push(['createAgentSession', pid]); s.created += 1; const created = { id: `sess-${s.created}`, project_id: pid, title: '新會話', model_id: null, status: 'active' }; s.sessions.push(created); return clone(created) },
    quoteWorkflow: async (pid, body) => { calls.push(['quoteWorkflow', pid, body]); if (!quoteResult) throw new Error('報價失敗'); return clone(quoteResult) },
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
  assert.match(c.state.quoteError, /畫布影片節點/)
  assert.equal(b.calls.some((x) => x[0] === 'quoteWorkflow'), false)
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
