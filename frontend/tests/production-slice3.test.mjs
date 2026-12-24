import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { ProductionController } from '../src/features/printfilm-studio/production/productionController.ts'
import { createProductionApi } from '../src/features/printfilm-studio/production/productionApi.ts'
import { agentSessionStatusLabel } from '../src/features/printfilm-studio/production/productionModel.ts'

const fx = JSON.parse(readFileSync(new URL('./fixtures/production-contract.json', import.meta.url), 'utf8'))
const clone = (v) => JSON.parse(JSON.stringify(v))
const SHOT = 'shot-01'
const nothing = { setTimer: () => 0, clearTimer: () => {} }

test('API 契約：agent sessions 端點、方法與 body', async () => {
  const seen = []
  const api = createProductionApi(async (path, init) => { seen.push([path, init?.method || 'GET', init?.body ? JSON.parse(init.body) : null]); return {} })
  await api.agentSessions(7)
  await api.createAgentSession(7)
  assert.deepEqual(seen, [
    ['/api/printfilm-studio/projects/7/agent/sessions', 'GET', null],
    ['/api/printfilm-studio/projects/7/agent/sessions', 'POST', {}],
  ])
})

test('純函式：會話狀態字', () => {
  assert.equal(agentSessionStatusLabel('active'), '連線中')
  assert.equal(agentSessionStatusLabel('unknown-x'), 'unknown-x')
})

function fakeBackend({ sessions = [], extraShot = false } = {}) {
  const calls = []
  const s = { version: 10, sessions: clone(sessions), failSessions: false, created: 0 }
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
    agentSessions: async (pid) => { calls.push(['agentSessions', pid]); if (s.failSessions) throw new Error('會話讀取失敗'); return { sessions: clone(s.sessions) } },
    createAgentSession: async (pid) => { calls.push(['createAgentSession', pid]); s.created += 1; const created = { id: `sess-${s.created}`, project_id: pid, title: '新會話', model_id: null, status: 'active' }; s.sessions.push(created); return clone(created) },
  }
  return { s, api, calls }
}
const mk = (b) => new ProductionController({ api: b.api, ...nothing })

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

