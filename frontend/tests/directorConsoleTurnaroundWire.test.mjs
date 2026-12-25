import assert from 'node:assert/strict'
import test from 'node:test'
import { readFileSync } from 'node:fs'
import {
  buildApprovedImageEntry,
  buildTurnaroundRequestInput,
  describeCharacterAsset,
  idleLock,
  idleWire,
  lockReducer,
  sha256HexOfBytes,
  wireReducer,
} from '../src/features/director-console/turnaroundContract.ts'
import {
  TurnaroundWireError,
  buildCreateCardBody,
  buildLockBody,
  buildRequestTurnaroundBody,
  parseApproveResponse,
  parseCardResponse,
  parseLockResponse,
  parseRequestResponse,
  parseStatusResponse,
  toWireError,
  wireErrorFromResponse,
} from '../src/features/director-console/turnaroundWire.ts'

const characterAsset = (overrides = {}) => ({
  id: 7,
  type: 'character',
  asset_type: 'character',
  name: '主角',
  cover: null,
  url: null,
  params: null,
  project_id: 3,
  updated_at: null,
  ...overrides,
})

const SHA = 'a'.repeat(64)

/* ── buildTurnaroundRequestInput：與後端 consume 雜湊鍵一致的請求構造 ─────── */

test('buildTurnaroundRequestInput builds the canonical consume-hash payload', () => {
  const character = describeCharacterAsset(characterAsset({ params: { costume_version: 'v3' } }))
  const built = buildTurnaroundRequestInput(character)
  assert.equal(built.ok, true)
  // 欄位集合必須與 _turnaround_payload 完全一致（多一欄少一欄都會造成雜湊不符）。
  assert.deepEqual(Object.keys(built.input).sort(), ['character_id', 'costume_version', 'prompt', 'seed', 'views'])
  assert.equal(built.input.character_id, 7)
  assert.equal(built.input.prompt, '主角')
  assert.equal(built.input.costume_version, 'v3')
  assert.deepEqual(built.input.views, ['front', 'side', 'back'])
  assert.equal(built.input.seed, null)
})

test('buildTurnaroundRequestInput defaults costume_version to v1 like the MCP contract', () => {
  const character = describeCharacterAsset(characterAsset())
  const built = buildTurnaroundRequestInput(character)
  assert.equal(built.ok, true)
  assert.equal(built.input.costume_version, 'v1')
})

test('buildTurnaroundRequestInput fails closed on bad id or missing prompt', () => {
  assert.deepEqual(buildTurnaroundRequestInput(null), { ok: false, reason: 'CHARACTER_ID_INVALID' })
  assert.deepEqual(
    buildTurnaroundRequestInput(describeCharacterAsset(characterAsset({ id: 'not-a-number' }))),
    { ok: false, reason: 'CHARACTER_ID_INVALID' },
  )
  assert.deepEqual(
    buildTurnaroundRequestInput(describeCharacterAsset(characterAsset({ id: -1 }))),
    { ok: false, reason: 'CHARACTER_ID_INVALID' },
  )
  // 名稱與 prompt 來源都被零寬字元污染（cleanText 拒）→ PROMPT_MISSING，不虛構。
  const polluted = describeCharacterAsset(characterAsset({
    name: '主\u200b角',
    params: { visualPrompt: 'hero\u200bine' },
  }))
  assert.equal(polluted.promptSource, null)
  assert.deepEqual(buildTurnaroundRequestInput(polluted), { ok: false, reason: 'PROMPT_MISSING' })
})

test('describeCharacterAsset prompt source chain matches the MCP fallback', () => {
  assert.equal(describeCharacterAsset(characterAsset()).promptSource, '主角')
  assert.equal(
    describeCharacterAsset(characterAsset({ params: { prompt: 'p1' } })).promptSource,
    'p1',
  )
  // visualPrompt 優先於 prompt（與存檔链同序）；兩者皆無才用角色名。
  assert.equal(
    describeCharacterAsset(characterAsset({ params: { visualPrompt: 'vp', prompt: 'p' } })).promptSource,
    'vp',
  )
  // 過長 prompt（>4000，REST 上限）被拒，退回角色名。
  assert.equal(
    describeCharacterAsset(characterAsset({ params: { prompt: 'x'.repeat(4001) } })).promptSource,
    '主角',
  )
})

/* ── buildApprovedImageEntry：鎖定記錄只收 basename＋合法 sha256 ──────────── */

test('buildApprovedImageEntry keeps basename only and lowercases sha256', () => {
  const built = buildApprovedImageEntry('/static/generated/p1/A.PNG?v=2', SHA.toUpperCase())
  assert.equal(built.ok, true)
  assert.deepEqual(built.entry, { filename: 'A.PNG', sha256: SHA })
  assert.equal(buildApprovedImageEntry('https://cdn.example/x.png#h', SHA).entry.filename, 'x.png')
})

test('buildApprovedImageEntry rejects malformed sha256 and path-like filenames', () => {
  for (const bad of [SHA.slice(0, 63), `${SHA}f`, 'z'.repeat(64), '', null, 42]) {
    assert.equal(buildApprovedImageEntry('/static/a.png', bad).ok, false, String(bad))
    assert.equal(buildApprovedImageEntry('/static/a.png', bad).reason, 'SHA256_INVALID')
  }
  for (const badUrl of ['', '   ', 'C:\\x\\a.png', '/static/../a.png', '/static/..', '/static/.']) {
    const built = buildApprovedImageEntry(badUrl, SHA)
    assert.equal(built.ok, false, badUrl)
    assert.equal(built.reason, 'FILENAME_INVALID')
  }
})

/* ── sha256HexOfBytes：實際位元組摘要（鎖定綁定位元組） ───────────────────── */

test('sha256HexOfBytes matches the known vector for "abc"', async (t) => {
  if (!globalThis.crypto?.subtle) {
    t.skip('crypto.subtle unavailable in this runtime')
    return
  }
  const bytes = new TextEncoder().encode('abc')
  assert.equal(
    await sha256HexOfBytes(bytes),
    'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad',
  )
  // 不同位元組必須得到不同摘要（鎖定不得被路徑字串冒用）。
  const other = await sha256HexOfBytes(new TextEncoder().encode('abd'))
  assert.notEqual(other, 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad')
})

/* ── wireReducer：重生接線狀態機（違法轉換一律不變） ──────────────────────── */

test('wireReducer follows the linear card→submit→queued chain only', () => {
  const idle = idleWire()
  assert.equal(wireReducer(idle, { type: 'WIRE_ERROR', code: 'X', message: 'm' }).phase, 'idle')
  const starting = wireReducer(idle, { type: 'WIRE_START' })
  assert.equal(starting.phase, 'creating_card')
  // 亂序回呼：未建卡不得直接提交。
  assert.equal(wireReducer(idle, { type: 'SUBMIT_START' }).phase, 'idle')
  assert.equal(wireReducer(starting, { type: 'CARD_READY', cardId: 'c1' }).phase, 'card_ready')
  const ready = wireReducer(starting, { type: 'CARD_READY', cardId: 'c1' })
  // 重複 CARD_READY（非 creating_card 相位）不得覆蓋。
  assert.equal(wireReducer(ready, { type: 'CARD_READY', cardId: 'c2' }).cardId, 'c1')
  const submitting = wireReducer(ready, { type: 'SUBMIT_START' })
  assert.equal(submitting.phase, 'submitting')
  const queued = wireReducer(submitting, { type: 'SUBMITTED', taskId: 't1' })
  assert.equal(queued.phase, 'queued')
  assert.equal(queued.taskId, 't1')
  assert.equal(queued.taskStatus, 'pending')
  // 已入列不得重啟（防重複送出生成請求）。
  assert.equal(wireReducer(queued, { type: 'WIRE_START' }).phase, 'queued')
  // STATUS 只在 queued 生效。
  const done = wireReducer(queued, { type: 'STATUS', status: 'completed', imageCount: 3 })
  assert.equal(done.taskStatus, 'completed')
  assert.equal(done.imageCount, 3)
  assert.equal(wireReducer(idle, { type: 'STATUS', status: 'completed', imageCount: 9 }).imageCount, 0)
  // 錯誤與重置。
  const errored = wireReducer(queued, { type: 'WIRE_ERROR', code: 'E1', message: 'boom' })
  assert.equal(errored.phase, 'error')
  assert.equal(errored.errorCode, 'E1')
  assert.equal(wireReducer(errored, { type: 'WIRE_START' }).phase, 'creating_card')
  assert.equal(wireReducer(errored, { type: 'WIRE_RESET' }).phase, 'idle')
})

/* ── lockReducer：鎖定狀態機（confirming→locking→locked） ─────────────────── */

test('lockReducer follows confirming→locking→locked and allows retry from error', () => {
  const idle = idleLock()
  const startState = lockReducer(idle, { type: 'LOCK_START' })
  assert.equal(startState.phase, 'confirming')
  // 未確認不得直接鎖定（重複點擊／亂序回呼不變）。
  assert.equal(lockReducer(idle, { type: 'LOCKED', lockHash: 'h' }).phase, 'idle')
  const locking = lockReducer(startState, { type: 'LOCKING' })
  assert.equal(locking.phase, 'locking')
  const locked = lockReducer(locking, { type: 'LOCKED', lockHash: 'h1' })
  assert.equal(locked.phase, 'locked')
  assert.equal(locked.lockHash, 'h1')
  // 已鎖定後不得再進入確認（鎖不可變）。
  assert.equal(lockReducer(locked, { type: 'LOCK_START' }).phase, 'locked')
  assert.equal(lockReducer(locked, { type: 'LOCK_CANCEL' }).phase, 'locked')
  // 取消與錯誤重試。
  assert.equal(lockReducer(startState, { type: 'LOCK_CANCEL' }).phase, 'idle')
  const failed = lockReducer(locking, { type: 'LOCK_ERROR', code: 'TURNAROUND_LOCK_FAILED', message: 'x' })
  assert.equal(failed.phase, 'error')
  assert.equal(lockReducer(failed, { type: 'LOCK_START' }).phase, 'confirming')
})

/* ── turnaroundWire：錯誤映射與回應解析（純函式，無網路） ─────────────────── */

test('wireErrorFromResponse preserves the backend stable code', () => {
  const err = wireErrorFromResponse(403, { code: 'AGENT_TOKEN_NOT_ALLOWED', message: 'agent forbidden' })
  assert.ok(err instanceof TurnaroundWireError)
  assert.equal(err.code, 'AGENT_TOKEN_NOT_ALLOWED')
  assert.equal(err.status, 403)
  assert.equal(err.message, 'agent forbidden')
  // detail 無 code → HTTP_<status>；字串 detail 直接用；null → 通用訊息。
  assert.equal(wireErrorFromResponse(422, { message: 'x' }).code, 'HTTP_422')
  assert.equal(wireErrorFromResponse(400, 'bad request').message, 'bad request')
  assert.equal(wireErrorFromResponse(500, null).code, 'HTTP_500')
})

test('toWireError maps network failures to NETWORK_ERROR without inventing success', () => {
  const wire = new TurnaroundWireError('m', 'E1', 400)
  assert.equal(toWireError(wire), wire)
  const network = toWireError(new TypeError('Failed to fetch'))
  assert.equal(network.code, 'NETWORK_ERROR')
  assert.equal(network.status, 0)
  const withStatus = toWireError({ status: 502, message: 'gateway' })
  assert.equal(withStatus.code, 'HTTP_502')
})

test('parse functions fail closed on missing or malformed fields', () => {
  assert.throws(() => parseCardResponse({ status: 'pending' }), /card_id/)
  assert.throws(() => parseCardResponse(null), /card_id/)
  assert.throws(() => parseApproveResponse({ status: 'approved' }), /approval_token/)
  assert.throws(() => parseRequestResponse({ status: 'queued' }, 1, 7), /task_id/)
  assert.throws(() => parseLockResponse({ status: 'locked' }, 1, 7), /lock_hash/)
  assert.throws(() => parseStatusResponse({ status: 'weird' }, 't1'), /無法辨識/)
  // 成功路徑。
  assert.deepEqual(parseCardResponse({ card_id: 'c1', status: 'pending' }), { card_id: 'c1', status: 'pending' })
  assert.equal(parseApproveResponse({ approval_token: 'tok' }), 'tok')
  const req = parseRequestResponse(
    { status: 'queued', task_id: 't1', prompt_ids: ['a', 'b', 'c'], project_id: 9, character_id: 7 },
    1, 8,
  )
  assert.equal(req.task_id, 't1')
  assert.deepEqual(req.prompt_ids, ['a', 'b', 'c'])
  assert.equal(req.project_id, 9)
  const lock = parseLockResponse({ status: 'locked', lock_hash: 'h' }, 1, 8)
  assert.equal(lock.lock_hash, 'h')
  const status = parseStatusResponse({ status: 'completed', image_paths: ['a.png', 5, 'b.png'] }, 't1')
  assert.deepEqual(status.image_paths, ['a.png', 'b.png'])
})

test('body builders pin the wire contract shapes', () => {
  const input = { character_id: 7, prompt: 'p', costume_version: 'v1', views: ['front', 'side', 'back'], seed: null }
  assert.deepEqual(buildCreateCardBody(input), { operation: 'generation_schedule', payload: input })
  assert.deepEqual(
    buildCreateCardBody(input, { expires_in_sec: 60, idempotency_key: 'k' }),
    { operation: 'generation_schedule', payload: input, expires_in_sec: 60, idempotency_key: 'k' },
  )
  assert.deepEqual(buildRequestTurnaroundBody(input, 'tok'), { ...input, approval_token: 'tok' })
  assert.deepEqual(
    buildLockBody(7, 'v1', [{ filename: 'a.png', sha256: SHA }]),
    { character_id: 7, costume_version: 'v1', approved_images: [{ filename: 'a.png', sha256: SHA }] },
  )
})

/* ── 源級斷言：面板與 API 層確實接上（FP-1 面板測試同款守衛） ────────────── */

test('TurnaroundPreviewPanel wires the G3 REST flow and lock hashing', () => {
  const panel = readFileSync(new URL('../src/features/director-console/TurnaroundPreviewPanel.tsx', import.meta.url), 'utf8')
  for (const needle of [
    'createTurnaroundCard',
    'approveTurnaroundCard',
    'requestTurnaroundGeneration',
    'approveAndLockTurnaround',
    'fetchTurnaroundStatus',
    'sha256HexOfBytes',
    'buildTurnaroundRequestInput',
    'buildApprovedImageEntry',
  ]) {
    assert.ok(panel.includes(needle), needle)
  }
  // 核准卡必須有 G3 鎖定／重生確認 UI（旧的本地核准占位已被取代；
  // 錨定狀態卡的「本次未接線」屬 memory／ref slots 工具，不在本切片範圍）。
  assert.ok(panel.includes('確認通過並鎖定'))
  assert.ok(panel.includes('確認提交'))
})

test('REST layer lives in src/api (director-console guard forbids write calls there)', () => {
  const rest = readFileSync(new URL('../src/api/dramaTurnaround.ts', import.meta.url), 'utf8')
  assert.ok(rest.includes("method: 'POST'"))
  assert.ok(rest.includes("from '../features/director-console/turnaroundWire'"))
  // director-console 功能檔不得含寫入呼叫（守衛 directorConsoleMount 的同一規則）。
  for (const name of ['turnaroundApi.ts', 'TurnaroundPreviewPanel.tsx', 'turnaroundContract.ts', 'turnaroundWire.ts']) {
    const source = readFileSync(
      new URL(`../src/features/director-console/${name}`, import.meta.url), 'utf8')
    assert.doesNotMatch(source, /method:\s*['"`](POST|PUT|PATCH|DELETE)['"`]/, name)
  }
})