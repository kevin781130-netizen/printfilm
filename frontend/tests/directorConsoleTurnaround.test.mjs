import assert from 'node:assert/strict'
import test from 'node:test'
import { readFileSync } from 'node:fs'
import {
  BACKEND_NO_TURNAROUND_API,
  MODEL_ID_REQUIRED,
  NO_CHARACTER_ASSET,
  TURNAROUND_VIEW_KEYS,
  approvalReducer,
  buildRegenerationEstimate,
  buildTurnaroundFromAssets,
  canEstimateTool,
  createLoadGuard,
  describeEstimateGap,
  idleApproval,
  parseEstimateResponse,
  sanitizeMediaUrl,
} from '../src/features/director-console/turnaroundContract.ts'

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

test('buildTurnaroundFromAssets returns empty for null/non-array/no character asset', () => {
  for (const input of [null, undefined, [], [characterAsset({ type: 'scene', asset_type: 'scene' })]]) {
    const result = buildTurnaroundFromAssets(input)
    assert.equal(result.status, 'empty')
    assert.deepEqual(result.characters, [])
    assert.equal(result.gap, NO_CHARACTER_ASSET)
  }
})

test('buildTurnaroundFromAssets marks three views missing and never invents URLs', () => {
  const result = buildTurnaroundFromAssets([characterAsset({ cover: '/static/generated/p1/a.png' })])
  assert.equal(result.status, 'partial')
  assert.equal(result.gap, BACKEND_NO_TURNAROUND_API)
  assert.equal(result.characters.length, 1)
  const character = result.characters[0]
  assert.equal(character.assetId, '7')
  assert.equal(character.name, '主角')
  assert.equal(character.imageUrl, '/static/generated/p1/a.png')
  assert.deepEqual(TURNAROUND_VIEW_KEYS, ['front', 'side', 'back'])
  for (const view of TURNAROUND_VIEW_KEYS) {
    const slot = character.slots[view]
    assert.equal(slot.status, 'missing')
    assert.equal(slot.url, null)
    assert.equal(slot.version, null)
    assert.equal(slot.reason, BACKEND_NO_TURNAROUND_API)
    assert.equal(slot.label, { front: '正面', side: '側面', back: '背面' }[view])
  }
})

test('buildTurnaroundFromAssets rejects local filesystem paths and does not leak them', () => {
  const result = buildTurnaroundFromAssets([
    characterAsset({ cover: 'C:\\temp\\secret.png' }),
    characterAsset({ id: 8, url: '\\\\server\\share\\secret.png' }),
    characterAsset({ id: 9, cover: '../../etc/passwd' }),
    characterAsset({ id: 10, url: 'file:///etc/passwd' }),
    characterAsset({ id: 11, cover: 'javascript:alert(1)' }),
    characterAsset({ id: 12, url: 'data:image/svg+xml;base64,PHN2Zz4=' }),
  ])
  assert.equal(result.status, 'partial')
  for (const character of result.characters) {
    assert.equal(character.imageUrl, null)
    assert.equal(character.gap, BACKEND_NO_TURNAROUND_API)
  }
})

test('sanitizeMediaUrl accepts safe public/site-relative URLs and image data URIs only', () => {
  assert.equal(sanitizeMediaUrl('https://cdn.example.com/a.png'), 'https://cdn.example.com/a.png')
  assert.equal(sanitizeMediaUrl('http://127.0.0.1:8000/static/a.png'), 'http://127.0.0.1:8000/static/a.png')
  assert.equal(sanitizeMediaUrl('/static/generated/p1/a.png'), '/static/generated/p1/a.png')
  assert.equal(
    sanitizeMediaUrl('data:image/png;base64,iVBORw0KGgo='),
    'data:image/png;base64,iVBORw0KGgo=',
  )
  for (const bad of [
    'C:\\x.png',
    'C:/temp/secret.png',
    '\\\\server\\share\\x.png',
    '..\\x.png',
    '/etc/passwd',
    'file:///etc/passwd',
    'javascript:alert(1)',
    'data:image/svg+xml;base64,PHN2Zz4=',
    'data:image/png;base64',
    '',
    null,
    42,
  ]) {
    assert.equal(sanitizeMediaUrl(bad), null, String(bad))
  }
})

test('buildTurnaroundFromAssets counts image versions but still leaves views missing', () => {
  const result = buildTurnaroundFromAssets([
    characterAsset({
      params: { image_versions: [{ id: 'v1', url: '/static/a.png' }, { id: 'v2', url: '/static/b.png' }] },
    }),
  ])
  assert.equal(result.characters[0].imageVersionCount, 2)
  for (const view of TURNAROUND_VIEW_KEYS) {
    assert.equal(result.characters[0].slots[view].url, null)
    assert.equal(result.characters[0].slots[view].status, 'missing')
  }
})

test('buildTurnaroundFromAssets preserves XSS text as data (no HTML rendering in pure layer)', () => {
  const result = buildTurnaroundFromAssets([
    characterAsset({ name: '<script>alert(1)</script>' }),
  ])
  assert.equal(result.characters[0].name, '<script>alert(1)</script>')
  const panel = readFileSync(new URL('../src/features/director-console/TurnaroundPreviewPanel.tsx', import.meta.url), 'utf8')
  assert.ok(!panel.includes('dangerouslySetInnerHTML'))
  assert.ok(panel.includes('role="alert"'))
  assert.ok(panel.includes('alt='))
})

test('buildRegenerationEstimate refuses image regeneration and never sends t2i', () => {
  const built = buildRegenerationEstimate({ kind: 'image', modelId: 'some-model', durationSec: 5 })
  assert.equal(built.ok, false)
  if (!built.ok) assert.equal(built.reason, 'ESTIMATE_IMAGE_UNSUPPORTED')
  assert.equal(canEstimateTool('t2i'), false)
  assert.equal(canEstimateTool('t2v'), true)
  assert.equal(canEstimateTool('v2v'), true)
})

test('buildRegenerationEstimate builds a t2v request for video regeneration', () => {
  const built = buildRegenerationEstimate({ kind: 'video', modelId: 'video-model', durationSec: 5.9 })
  assert.equal(built.ok, true)
  if (!built.ok) return
  assert.equal(built.request.tool_id, 't2v')
  assert.equal(built.request.model_id, 'video-model')
  assert.equal(built.request.duration, '5s')
  assert.equal(built.request.video_mode, 'text_to_video')
  assert.deepEqual(built.request.references, [])
  assert.deepEqual(buildRegenerationEstimate({ kind: 'video', modelId: '  ', durationSec: 5 }), {
    ok: false,
    reason: MODEL_ID_REQUIRED,
  })
  assert.deepEqual(buildRegenerationEstimate({ kind: 'video', modelId: 'm', durationSec: 0 }), {
    ok: false,
    reason: 'INVALID_DURATION',
  })
})

test('parseEstimateResponse validates fields and fen/yuan consistency', () => {
  assert.deepEqual(parseEstimateResponse({ estimate_fen: 1234, estimate_yuan: 12.34, billing_enabled: true }), {
    estimate_fen: 1234,
    estimate_yuan: 12.34,
    billing_enabled: true,
  })
  assert.throws(() => parseEstimateResponse(null), /estimate_fen/)
  assert.throws(() => parseEstimateResponse({ estimate_fen: -1, estimate_yuan: -0.01, billing_enabled: true }), /estimate_fen/)
  assert.throws(() => parseEstimateResponse({ estimate_fen: 100, estimate_yuan: 1.5, billing_enabled: true }), /不一致/)
  assert.throws(() => parseEstimateResponse({ estimate_fen: 100, estimate_yuan: 1 }), /billing_enabled/)
})

test('approvalReducer approve flow is idempotent and requires confirmation', () => {
  let state = idleApproval()
  state = approvalReducer(state, { type: 'APPROVE' })
  assert.equal(state.phase, 'approving')
  state = approvalReducer(state, { type: 'APPROVE' })
  assert.equal(state.phase, 'approving')
  state = approvalReducer(state, { type: 'CONFIRM_APPROVE', at: 1 })
  assert.equal(state.phase, 'approved')
  state = approvalReducer(state, { type: 'APPROVE' })
  assert.equal(state.phase, 'approved')
  state = approvalReducer(state, { type: 'CANCEL_APPROVE' })
  assert.equal(state.phase, 'approved')
  state = approvalReducer(state, { type: 'RESET' })
  assert.equal(state.phase, 'idle')
})

test('approvalReducer regenerating image returns gap without a request; video flows', () => {
  let state = idleApproval()
  state = approvalReducer(state, { type: 'START_REGENERATE', kind: 'image', modelId: 'm', durationSec: 5 })
  assert.equal(state.phase, 'estimate_gap')
  assert.equal(state.gapReason, 'ESTIMATE_IMAGE_UNSUPPORTED')
  assert.equal(state.request, null)

  state = approvalReducer(state, { type: 'RESET' })
  state = approvalReducer(state, { type: 'START_REGENERATE', kind: 'video', modelId: 'm', durationSec: 5 })
  assert.equal(state.phase, 'regenerating')
  assert.equal(state.request?.tool_id, 't2v')
  state = approvalReducer(state, { type: 'START_REGENERATE', kind: 'video', modelId: 'm', durationSec: 5 })
  assert.equal(state.phase, 'regenerating')

  state = approvalReducer(state, { type: 'ESTIMATE_ERROR', message: 'REQUEST_FAILED' })
  assert.equal(state.phase, 'error')
  assert.equal(state.errorMessage, 'REQUEST_FAILED')

  const ready = approvalReducer(idleApproval(), { type: 'START_REGENERATE', kind: 'video', modelId: 'm', durationSec: 5 })
  const estimated = approvalReducer(ready, {
    type: 'ESTIMATE_SUCCESS',
    estimate: { estimate_fen: 100, estimate_yuan: 1, billing_enabled: true },
    request: ready.request,
  })
  assert.equal(estimated.phase, 'estimate_ready')
  assert.equal(estimated.estimate?.estimate_yuan, 1)
  // 已取得估價後不得重複開啟同一個重生流程
  assert.equal(approvalReducer(estimated, { type: 'START_REGENERATE', kind: 'video', modelId: 'm', durationSec: 5 }).phase, 'estimate_ready')
  // 違法轉換（非 regenerating）不得生效
  assert.equal(approvalReducer(idleApproval(), { type: 'ESTIMATE_SUCCESS', estimate: { estimate_fen: 1, estimate_yuan: 0.01, billing_enabled: false }, request: null }).phase, 'idle')
})

test('approvalReducer rotate requires an image and preserves approval phase', () => {
  const idle = idleApproval()
  assert.equal(approvalReducer(idle, { type: 'TOGGLE_ROTATE', allowed: false }).rotating, false)
  const rotating = approvalReducer(idle, { type: 'TOGGLE_ROTATE', allowed: true })
  assert.equal(rotating.rotating, true)
  assert.equal(approvalReducer(rotating, { type: 'TOGGLE_ROTATE', allowed: true }).rotating, false)

  const approved = approvalReducer(approvalReducer(idleApproval(), { type: 'APPROVE' }), { type: 'CONFIRM_APPROVE', at: 2 })
  const rotatedApproved = approvalReducer(approved, { type: 'TOGGLE_ROTATE', allowed: true })
  assert.equal(rotatedApproved.phase, 'approved')
  assert.equal(rotatedApproved.rotating, true)
  assert.equal(rotatedApproved.beforeRotate, 'approved')
})

test('approvalReducer CONFIRM_APPROVE only takes effect from approving', () => {
  // 核准卡不變量：idle／approved／estimate_gap 直接確認一律不變（M9 必紅）。
  assert.equal(approvalReducer(idleApproval(), { type: 'CONFIRM_APPROVE', at: 1 }).phase, 'idle')
  const approved = approvalReducer(
    approvalReducer(idleApproval(), { type: 'APPROVE' }),
    { type: 'CONFIRM_APPROVE', at: 1 },
  )
  assert.equal(approvalReducer(approved, { type: 'CONFIRM_APPROVE', at: 2 }).phase, 'approved')
  const gap = approvalReducer(idleApproval(), {
    type: 'START_REGENERATE', kind: 'image', modelId: 'm', durationSec: 5,
  })
  assert.equal(gap.phase, 'estimate_gap')
  assert.equal(approvalReducer(gap, { type: 'CONFIRM_APPROVE', at: 3 }).phase, 'estimate_gap')
})

test('sanitizeMediaUrl rejects traversal even under a valid prefix and encoded variants', () => {
  for (const bad of [
    '/static/../x.png',
    '/api/a/../../x',
    '/static/..%2fx.png',
    '/static/..%2Fx.png',
    '/static/%2e%2e/x.png',
    '/api/..%5cx.png',
    '/static/..\\x.png',
  ]) {
    assert.equal(sanitizeMediaUrl(bad), null, bad)
  }
  // 正規站內路徑仍接受。
  assert.equal(sanitizeMediaUrl('/static/generated/p1/a.png'), '/static/generated/p1/a.png')
})

test('sanitizeMediaUrl rejects javascript: and Windows drive paths', () => {
  for (const bad of [
    'javascript:alert(1)',
    'JaVaScRiPt:alert(1)',
    'C:\\temp\\secret.png',
    'C:/temp/secret.png',
    'D:/static/x.png',
  ]) {
    assert.equal(sanitizeMediaUrl(bad), null, bad)
  }
})

test('buildTurnaroundFromAssets drops zero-width characters from names', () => {
  const result = buildTurnaroundFromAssets([
    characterAsset({ name: '主角\u200b' }),
    characterAsset({ id: 8, name: '主\u200b角' }),
    characterAsset({ id: 9, name: '主\ufeff角' }),
  ])
  assert.equal(result.characters[0].name, '角色 #7')
  assert.equal(result.characters[1].name, '角色 #8')
  assert.equal(result.characters[2].name, '角色 #9')
})

test('createLoadGuard only accepts the latest token and invalidates on cleanup', () => {
  const guard = createLoadGuard()
  const first = guard.next()
  assert.equal(first, 1)
  assert.equal(guard.isCurrent(first), true)
  const second = guard.next()
  assert.equal(second, 2)
  assert.equal(guard.isCurrent(first), false) // 舊 token 在新 load 後失效
  assert.equal(guard.isCurrent(second), true)
  guard.invalidate() // cleanup：卸載/切換時失效在途請求
  assert.equal(guard.isCurrent(second), false)
  const third = guard.next()
  assert.equal(guard.isCurrent(third), true)
  assert.equal(guard.isCurrent(second), false)
})

test('createLoadGuard gates stale success and stale error the same way', async () => {
  // 模擬面板 load 的守衛用法：成功與 catch 路徑都以 isCurrent 決定是否寫入。
  const guard = createLoadGuard()
  const writes = []
  const load = async (id, reject = false) => {
    const token = guard.next()
    try {
      if (reject) throw new Error(`load ${id} failed`)
      writes.push(['ok', id])
    } catch {
      if (!guard.isCurrent(token)) return // catch 路徑同樣守衛：舊錯誤不寫入
      writes.push(['error', id])
    }
  }
  const stale = guard.next()
  await load(1) // 新 load 遞增序號，舊 token 失效
  assert.equal(guard.isCurrent(stale), false)
  await load(2, true) // 最新請求失敗才寫錯誤
  assert.deepEqual(writes, [['ok', 1], ['error', 2]])
  const staleError = guard.next()
  await load(3)
  assert.equal(guard.isCurrent(staleError), false) // 舊 catch 不得寫入
  assert.deepEqual(writes, [['ok', 1], ['error', 2], ['ok', 3]])
})

test('sanitizeMediaUrl rejects double-encoded traversal and malformed percent (fail-closed)', () => {
  for (const bad of [
    '/static/%252e%252e/x.png',
    '/static/%252e%252e%252fx.png',
    '/static/%252e%252e%255cx.png',
    '/static/%2525252e%2525252e/x.png', // 三重編碼：超過 3 次解碼上限，靠 %25 拒止
    '/static/100%.png', // 畸形 %：解碼拋例外，必須拒絕而非放行
    '/static/%zz.png',
  ]) {
    assert.equal(sanitizeMediaUrl(bad), null, bad)
  }
  // 單層編碼的合法名稱仍接受。
  assert.equal(sanitizeMediaUrl('/static/a%20b.png'), '/static/a%20b.png')
})

test('TurnaroundPreviewPanel wires estimateRegeneration, load guard and preview-rotate label', () => {
  const panel = readFileSync(new URL('../src/features/director-console/TurnaroundPreviewPanel.tsx', import.meta.url), 'utf8')
  assert.ok(panel.includes('estimateRegeneration'))
  assert.ok(panel.includes('預覽旋轉'))
  assert.ok(!panel.includes('轉動畫'))
  assert.ok(panel.includes('createLoadGuard'))
  assert.ok(panel.includes('isCurrent'))
  assert.ok(panel.includes('invalidate()'))
})

test('describeEstimateGap returns actionable text for every reason', () => {
  assert.match(describeEstimateGap('ESTIMATE_IMAGE_UNSUPPORTED'), /t2v/)
  assert.match(describeEstimateGap(MODEL_ID_REQUIRED), /模型 ID/)
  assert.match(describeEstimateGap('INVALID_DURATION'), /秒數/)
  assert.match(describeEstimateGap(null), /無法取得/)
})