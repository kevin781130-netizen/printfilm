import assert from 'node:assert/strict'
import test from 'node:test'
import {
  runDirectorHistory,
} from '../src/features/director-console/directorHistory.ts'

const historyView = (entries = []) => ({ shot_id: 'shot-9', history: entries })
const entry = (revision, kind = 'update') => ({ kind, revision, actor: 'user:1', at: '2026-12-26T00:00:00+00:00' })

function deps(over = {}) {
  const calls = { history: 0, read: 0 }
  const base = {
    isOwner: () => true,
    history: async () => { calls.history += 1; return historyView([entry(2), entry(1, 'create')]) },
    readCurrent: async () => { calls.read += 1; return { shot: { revision: 2, project_id: 1 } } },
    ...over,
  }
  return { base, calls }
}

class ApiError extends Error {
  constructor(code, status = 404) {
    super('stub failure')
    this.code = code
    this.status = status
  }
}

// ── owner gate：非擁有者／未知一律 denied 且零 API 呼叫 ─────────────────────

test('non-owner is denied with zero API calls', async () => {
  const { base, calls } = deps()
  const outcome = await runDirectorHistory({ ...base, isOwner: () => false }, 'shot-9')
  assert.deepStrictEqual(outcome, { phase: 'denied', reason: 'NOT_OWNER' })
  assert.deepStrictEqual(calls, { history: 0, read: 0 })
})

test('unknown ownership fails closed as denied with zero API calls', async () => {
  const { base, calls } = deps()
  const outcome = await runDirectorHistory({ ...base, isOwner: () => null }, 'shot-9')
  assert.deepStrictEqual(outcome, { phase: 'denied', reason: 'OWNER_UNKNOWN' })
  assert.deepStrictEqual(calls, { history: 0, read: 0 })
})

// ── 空 shot id：誠實拒，不發假查詢 ─────────────────────────────────────────

test('empty shot id fails honestly without any API call', async () => {
  const { base, calls } = deps()
  const outcome = await runDirectorHistory(base, '')
  assert.deepStrictEqual(outcome, { phase: 'failed', code: 'SHOT_ID_REQUIRED', message: '請輸入 shot id' })
  assert.deepStrictEqual(calls, { history: 0, read: 0 })
  const whitespace = await runDirectorHistory(base, '   ')
  assert.deepStrictEqual(whitespace.phase, 'failed')
  assert.deepStrictEqual(calls, { history: 0, read: 0 })
})

// ── 正向：history＋current shot ────────────────────────────────────────────

test('loaded outcome carries history and current shot', async () => {
  const { base, calls } = deps()
  const outcome = await runDirectorHistory(base, 'shot-9')
  assert.deepStrictEqual(outcome.phase, 'loaded')
  assert.deepStrictEqual(outcome.history, historyView([entry(2), entry(1, 'create')]))
  assert.deepStrictEqual(outcome.currentShot, { revision: 2, project_id: 1 })
  assert.deepStrictEqual(outcome.currentShotFailed, null)
  assert.deepStrictEqual(calls, { history: 1, read: 1 })
})

test('empty history loads honestly (memory store has no records)', async () => {
  const { base } = deps({ history: async () => historyView([]) })
  const outcome = await runDirectorHistory(base, 'shot-9')
  assert.deepStrictEqual(outcome.phase, 'loaded')
  assert.deepStrictEqual(outcome.history.history, [])
})

// ── 誠實降級與失敗：不假裝 ─────────────────────────────────────────────────

test('readCurrent failure degrades honestly without killing history', async () => {
  const { base } = deps({
    readCurrent: async () => { throw new ApiError('SHOT_NOT_FOUND', 404) },
  })
  const outcome = await runDirectorHistory(base, 'shot-9')
  assert.deepStrictEqual(outcome.phase, 'loaded')
  assert.deepStrictEqual(outcome.currentShot, null)
  assert.deepStrictEqual(outcome.currentShotFailed, 'SHOT_NOT_FOUND')
  assert.deepStrictEqual(outcome.history, historyView([entry(2), entry(1, 'create')]))
})

test('readCurrent without a shot object reports SHOT_STATE_UNAVAILABLE', async () => {
  const { base } = deps({ readCurrent: async () => ({ result: {} }) })
  const outcome = await runDirectorHistory(base, 'shot-9')
  assert.deepStrictEqual(outcome.phase, 'loaded')
  assert.deepStrictEqual(outcome.currentShotFailed, 'SHOT_STATE_UNAVAILABLE')
})

test('history 404 fails honestly (not loaded-empty, existence not leaked)', async () => {
  const { base } = deps({ history: async () => { throw new ApiError('HTTP_404', 404) } })
  const outcome = await runDirectorHistory(base, 'shot-9')
  assert.deepStrictEqual(outcome, { phase: 'failed', code: 'HTTP_404', message: 'stub failure' })
})

test('shouldStop before query becomes cancelled', async () => {
  const { base, calls } = deps({ shouldStop: () => true })
  const outcome = await runDirectorHistory(base, 'shot-9')
  assert.deepStrictEqual(outcome, { phase: 'cancelled' })
  assert.deepStrictEqual(calls, { history: 0, read: 0 })
})

// ── 源級守衛：owner gate 不得被常數旁路（tsx 無法被 node 載入，改掃原始碼）──

test('panel passes the real owner state to runDirectorHistory (no constant-true bypass)', async () => {
  const { readFileSync } = await import('node:fs')
  const source = readFileSync(new URL('../src/features/director-console/DirectorHistoryPanel.tsx', import.meta.url), 'utf8')
  assert.ok(!source.includes('isOwner: () => true'), 'constant-true owner bypass must not exist')
  // W2915 P2／W2919 P3：錨定結尾且限同行——`isOwner` 後只容同行空白（space/tab）
  // 接 ,/}；`?? true`／`|| true`／`?? false` 與換行續寫（如 `isOwner` 換行後 `?? true`）一律轉紅。
  assert.match(source, /isOwner:\s*\(\)\s*=>\s*isOwner[ \t]*[,}\r]/, 'runDirectorHistory call site must pass the bare real owner state on the same line (no suffix)')
})

// ── 源級守衛：目錄守衛同款規則＋端點接线核對 ───────────────────────────────

test('feature modules contain no write-call literals and api wires the real endpoints', async () => {
  const { readFileSync } = await import('node:fs')
  for (const name of ['directorHistory.ts', 'DirectorHistoryPanel.tsx']) {
    const source = readFileSync(new URL(`../src/features/director-console/${name}`, import.meta.url), 'utf8')
    assert.doesNotMatch(source, /method:\s*['"`](PUT|PATCH|DELETE)['"`]/, name)
  }
  const api = readFileSync(new URL('../src/api/directorHistory.ts', import.meta.url), 'utf8')
  assert.ok(api.includes('/api/director-core/shots/'), 'history endpoint wired')
  assert.ok(api.includes("'/api/director-core/commands'"), 'commands endpoint wired')
  assert.ok(api.includes("'shot.read'"), 'read-only command operation')
})