// int2：左右雙欄預覽確認、鏡頭白模按需評估、字幕模式開關、Step 3 batch-generate 請求組裝與 API。
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { JSDOM } from 'jsdom'
import {
  canProceed,
  canStartBatch,
  initialGateState,
  shotsFingerprint,
  step2Blockers,
  whiteboxConfirmed,
} from '../src/lib/directorConsole.ts'
import {
  assessShotBlocking,
  buildBatchRequest,
  defaultDecision,
  effectiveBlockingDecisions,
  parseBatchPlan,
  whiteboxNotNeeded,
} from '../src/lib/shotBlocking.ts'

const shot = (id, narration, over = {}) => ({ id, shot_no: Number(id.replace(/\D/g, '')) || 1, narration, visual: '', durationSec: 5, selected: true, ...over })
const read = (rel) => readFileSync(new URL(rel, import.meta.url), 'utf8')

test('assessment: strong camera work recommends whitebox, static/dialogue is skippable, unknown is ambiguous', () => {
  assert.deepStrictEqual(assessShotBlocking(shot('a1', '賽車在巷口甩尾，鏡頭跟拍')).level, 'recommended')
  assert.deepStrictEqual(assessShotBlocking(shot('a2', '兩人坐著對話')).level, 'skippable')
  assert.deepStrictEqual(assessShotBlocking(shot('a3', '輪胎摩擦地面')).level, 'ambiguous')
  assert.deepStrictEqual(assessShotBlocking(shot('a4', 'x', { visual: 'slow dolly in on hero' })).level, 'recommended')
  assert.deepStrictEqual(assessShotBlocking(shot('a5', 'x', { visual: 'close-up, static' })).level, 'skippable')
  // 強運鏡優先於靜態詞：特寫＋緩推仍建議白模
  assert.deepStrictEqual(assessShotBlocking(shot('a6', '臉部特寫，鏡頭緩緩推進')).level, 'recommended')
  // 英文單字邊界：panel 不得命中 pan，stillness 不得命中 still
  assert.deepStrictEqual(assessShotBlocking(shot('a7', 'a control panel with stillness')).level, 'ambiguous')
  assert.deepEqual(assessShotBlocking(shot('a8', '追逐與追逐')).reasons, ['追逐'])
})

test('default decision: only explicit static skips; ambiguous stays conservative (use)', () => {
  assert.deepStrictEqual(defaultDecision({ level: 'skippable', reasons: [] }), 'skip')
  assert.deepStrictEqual(defaultDecision({ level: 'ambiguous', reasons: [] }), 'use')
  assert.deepStrictEqual(defaultDecision({ level: 'recommended', reasons: [] }), 'use')
})

test('effective decisions: user override beats auto assessment; unselected shots are ignored', () => {
  const shots = [shot('s1', '甩尾追逐'), shot('s2', '兩人對話'), shot('s3', '對話', { selected: false })]
  assert.deepEqual(effectiveBlockingDecisions(shots, {}), { s1: 'use', s2: 'skip' })
  assert.deepEqual(effectiveBlockingDecisions(shots, { s1: 'skip', s2: 'use', bogus: 'skip' }), { s1: 'skip', s2: 'use' })
  assert.deepEqual(effectiveBlockingDecisions(shots, { s1: 'maybe' }), { s1: 'use', s2: 'skip' }) // 非法覆寫忽略
})

function gateOk(shots, decisions, over = {}) {
  return {
    ...initialGateState(shots),
    turnaroundCharacterIds: ['7'],
    turnaroundLocks: { 7: 'hash' },
    shotsConfirmedFingerprint: shotsFingerprint(shots),
    shotBlockingDecisions: decisions,
    ...over,
  }
}

test('whitebox not needed: all selected shots skip -> step 2 passes without any whitebox confirmation', () => {
  const shots = [shot('s1', '兩人對話'), shot('s2', '獨白特寫')]
  const dec = effectiveBlockingDecisions(shots, {})
  const g = gateOk(shots, dec)
  assert.deepStrictEqual(whiteboxNotNeeded(g), true)
  assert.deepStrictEqual(whiteboxConfirmed(g), true)
  assert.deepEqual(step2Blockers(g), [])
  assert.deepStrictEqual(canProceed('whitebox', g), true)
  assert.deepStrictEqual(canStartBatch(g), true)
})

test('whitebox not needed never bypasses step 1 (unconfirmed shots / unlocked turnaround still block)', () => {
  const shots = [shot('s1', '兩人對話')]
  const dec = effectiveBlockingDecisions(shots, {})
  assert.deepEqual(step2Blockers(gateOk(shots, dec, { shotsConfirmedFingerprint: null })), ['SHOTS_UNCONFIRMED'])
  assert.deepEqual(step2Blockers(gateOk(shots, dec, { turnaroundLocks: {} })), ['TURNAROUND_UNLOCKED'])
  assert.deepStrictEqual(canStartBatch(gateOk(shots, dec, { shotsConfirmedFingerprint: null })), false)
})

test('whitebox still required when any shot uses it, when ambiguous, when no decisions, or when nothing is selected', () => {
  const mixed = [shot('s1', '兩人對話'), shot('s2', '甩尾追逐')]
  const g = gateOk(mixed, effectiveBlockingDecisions(mixed, {}))
  assert.deepStrictEqual(whiteboxNotNeeded(g), false)
  assert.deepEqual(step2Blockers(g), ['WHITEBOX_UNCONFIRMED'])
  const amb = [shot('s1', '輪胎摩擦地面')]
  assert.deepStrictEqual(whiteboxNotNeeded(gateOk(amb, effectiveBlockingDecisions(amb, {}))), false)
  assert.deepStrictEqual(whiteboxNotNeeded(gateOk(amb, undefined)), false)
  const none = [shot('s1', '對話', { selected: false })]
  assert.deepStrictEqual(whiteboxNotNeeded(gateOk(none, {})), false)
  // 使用者逐鏡覆寫為 skip 後即可放行
  assert.deepStrictEqual(whiteboxNotNeeded(gateOk(mixed, effectiveBlockingDecisions(mixed, { s2: 'skip' }))), true)
})

test('batch request: refuses when gate not passed; builds approved/skipped bodies with burn flag', () => {
  const shots = [shot('s1', '甩尾追逐'), shot('s2', '兩人對話')]
  const dec = effectiveBlockingDecisions(shots, {})
  const blocked = gateOk(shots, dec)
  assert.deepEqual(buildBatchRequest(blocked, { burnSubtitles: true, blockingJobId: 'a'.repeat(32), decisions: dec }), { ok: false, code: 'GATE_NOT_PASSED' })

  const approvedGate = gateOk(shots, dec, {
    whiteboxConfirmation: { fingerprint: shotsFingerprint(shots), revision: 0, mode: 'whitebox' },
    whiteboxHasPreview: true,
  })
  const job = 'a'.repeat(32)
  const r = buildBatchRequest(approvedGate, { burnSubtitles: false, blockingJobId: job, decisions: dec })
  assert.ok(r.ok)
  assert.deepEqual(r.body.step2, { mode: 'approved', blocking_job_id: job })
  assert.deepEqual(r.body.shots.map((s) => [s.shot_id, s.blocking]), [['s1', 'use'], ['s2', 'skip']])
  assert.deepStrictEqual(r.body.burn_subtitles, false)
  assert.deepEqual(r.body.step1, { script_confirmed: true, storyboard_confirmed: true, turnaround_locked: true })
  assert.deepStrictEqual(buildBatchRequest(approvedGate, { burnSubtitles: true, blockingJobId: null, decisions: dec }).code, 'BLOCKING_JOB_UNKNOWN')
  assert.deepStrictEqual(buildBatchRequest(approvedGate, { burnSubtitles: true, blockingJobId: job, decisions: dec }).body.burn_subtitles, true)

  // 略過白模：所有鏡頭一律 skip（即使決定為 use），避免後端拒絕 skipped＋use
  const skipGate = gateOk(shots, dec, { whiteboxConfirmation: { fingerprint: shotsFingerprint(shots), revision: 0, mode: 'skipped' } })
  const s = buildBatchRequest(skipGate, { burnSubtitles: true, blockingJobId: job, decisions: dec })
  assert.ok(s.ok)
  assert.deepEqual(s.body.step2, { mode: 'skipped' })
  assert.ok(s.body.shots.every((x) => x.blocking === 'skip'))
})

test('batch request: durations outside (0,15] are rejected before any network call', () => {
  const shots = [shot('s1', '兩人對話', { durationSec: 16 })]
  const dec = effectiveBlockingDecisions(shots, {})
  assert.deepStrictEqual(buildBatchRequest(gateOk(shots, dec), { burnSubtitles: true, blockingJobId: null, decisions: dec }).code, 'DURATION_OUT_OF_RANGE')
})

test('parseBatchPlan only accepts queued_awaiting_gpu_approval with gpu_started=false', () => {
  const ok = { batch_job_id: 'b'.repeat(32), status: 'queued_awaiting_gpu_approval', gpu_started: false, burn_subtitles: false, cutpilot_handoff: 'cutpilot_handoff.json' }
  assert.deepEqual(parseBatchPlan(ok), { batchJobId: 'b'.repeat(32), status: 'queued_awaiting_gpu_approval', burnSubtitles: false, gpuStarted: false, handoff: 'cutpilot_handoff.json' })
  for (const bad of [null, 'x', {}, { ...ok, status: 'running' }, { ...ok, gpu_started: true }, { ...ok, gpu_started: undefined }, { ...ok, batch_job_id: '../x' }, { ...ok, burn_subtitles: 'no' }]) {
    assert.deepStrictEqual(parseBatchPlan(bad), null)
  }
})

test('api client posts to owner-scoped batch-generate and rejects unrecognized responses', async () => {
  const api = read('../src/api/batchGenerate.ts')
  assert.match(api, /\/api\/projects\/\$\{encodeURIComponent\(String\(projectId\)\)\}\/batch-generate/)
  assert.match(api, /method: 'POST'/)
  assert.match(api, /BATCH_RESPONSE_UNRECOGNIZED/)
})

test('page wiring: step 3 button builds request from passed gates and calls createBatchGenerate; never dispatches generation', () => {
  const page = read('../src/features/director-console/DirectorConsolePage.tsx')
  assert.match(page, /createBatchGenerate\(projectId, built\.body\)/)
  assert.match(page, /buildBatchRequest\(gate, \{ burnSubtitles,/)
  assert.match(page, /if \(!canStartBatch\(gate, batchRunning\)\) return/)
  assert.match(page, /shotBlockingDecisions: blockingDecisions/)
  assert.doesNotMatch(page, /productionApi\.dispatch|comfy|gpu_mutex/i)
  const panel = read('../src/features/director-console/BatchGeneratePanel.tsx')
  assert.doesNotMatch(panel, /fetch\(|method:\s*'(POST|PUT|PATCH)'/)
})

// ---------------- jsdom：雙欄版面、字幕開關、批量鈕 ----------------
async function withDom(fn) {
  const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost' })
  for (const name of ['window', 'document', 'localStorage']) {
    Object.defineProperty(globalThis, name, { configurable: true, writable: true, value: dom.window[name] })
  }
  Object.defineProperty(globalThis, 'IS_REACT_ACT_ENVIRONMENT', { configurable: true, writable: true, value: true })
  if (!dom.window.matchMedia) {
    dom.window.matchMedia = (query) => ({ matches: false, media: query, onchange: null, addListener() {}, removeListener() {}, addEventListener() {}, removeEventListener() {}, dispatchEvent: () => false })
  }
  const { createServer } = await import('vite')
  const react = (await import('@vitejs/plugin-react')).default
  const { act, createElement } = await import('react')
  const { createRoot } = await import('react-dom/client')
  const server = await createServer({
    configFile: false,
    root: fileURLToPath(new URL('..', import.meta.url)),
    plugins: [react()],
    cacheDir: '.tmp/vite-director-int2-tests',
    server: { middlewareMode: true, hmr: false, ws: false, watch: null },
  })
  const doc = dom.window.document
  const root = createRoot(doc.querySelector('#root'))
  try {
    await fn({ dom, doc, root, act, createElement, server })
  } finally {
    await act(async () => root.unmount())
    await server.close()
    dom.window.close()
  }
}

test('DirectorSplit puts editing on the left and the preview/confirm panel on the right', async () => {
  await withDom(async ({ doc, root, act, createElement, server }) => {
    const { default: Split } = await server.ssrLoadModule('/src/features/director-console/DirectorSplit.tsx')
    await act(async () => root.render(createElement(Split, { left: createElement('p', { id: 'L' }, 'left'), right: createElement('p', { id: 'R' }, 'right') })))
    assert.ok(doc.querySelector('[data-pane="left"] #L'))
    assert.ok(doc.querySelector('[data-pane="right"] #R'))
    assert.deepStrictEqual(doc.querySelector('[data-pane="left"] #R'), null)
  })
})

test('W4144 page: prep drawer (script+gate) / shot stage / global bar all on one page', async () => {
  await withDom(async ({ dom, doc, root, act, createElement, server }) => {
    const { default: Page } = await server.ssrLoadModule('/src/features/director-console/DirectorConsolePage.tsx')
    const { I18nProvider } = await server.ssrLoadModule('/src/i18n/context.tsx')
    const { MemoryRouter, Route, Routes } = await import('react-router-dom')
    await act(async () => root.render(createElement(MemoryRouter, { initialEntries: ['/drama/projects/1/director-console'] },
      createElement(I18nProvider, null, createElement(Routes, null, createElement(Route, { path: '/drama/projects/:id/director-console', element: createElement(Page) }))))))
    // W4144 單頁三區：前置抽屜（腳本＋三視圖）／中央分鏡主舞台／底部全局列，同頁並存。
    const prep = doc.querySelector('[data-testid="prep-drawer"]')
    const stage = doc.querySelector('[data-testid="shot-stage"]')
    const bar = doc.querySelector('[data-testid="global-bar"]')
    assert.ok(prep && stage && bar, 'three zones must render')
    assert.ok(prep.querySelector('textarea'), '腳本編輯在前置抽屜')
    assert.deepStrictEqual(stage.querySelector('#dc-script'), null)
    assert.ok(stage.querySelectorAll('[data-testid="shot-card"]').length >= 1, '分鏡卡在主舞台')
    const confirm = prep.querySelector('[data-testid="confirm-prep"]')
    assert.ok(confirm, '定案鈕在前置抽屜')
    assert.ok(!stage.querySelector('[data-gate-ok]'), '主舞台無閘門通過標記')
    // W4176：唯一允許的 tablist 是前置區左欄「角色 1–3｜場景 1–3」，頁面層仍不得有分頁切換。
    assert.deepStrictEqual([...doc.querySelectorAll('[role="tablist"]')].map((t) => t.getAttribute('aria-label')), ['角色與場景定稿'], '沒有頁面分頁切換')
    await act(async () => confirm.dispatchEvent(new dom.window.MouseEvent('click', { bubbles: true })))
    assert.ok(prep.textContent.includes('已定案'))
    assert.equal(prep.querySelector('#dc-prep-body').hidden, true, '定案後折成單行摘要')
    assert.ok(doc.querySelector('[data-testid="advanced-panel"]').textContent.includes('三視圖尚未通過並鎖定'), '三視圖未鎖定仍擋下（閘門收進進階）')
    assert.equal(doc.querySelector('[data-testid="advanced-panel"]').hidden, true, '進階預設收起')
  })
})

test('SubtitleModePanel toggles burn mode; BatchGeneratePanel disables after creation', async () => {
  await withDom(async ({ dom, doc, root, act, createElement, server }) => {
    const { default: Sub } = await server.ssrLoadModule('/src/features/director-console/SubtitleModePanel.tsx')
    const { default: Batch } = await server.ssrLoadModule('/src/features/director-console/BatchGeneratePanel.tsx')
    const seen = []
    await act(async () => root.render(createElement(Sub, { burnSubtitles: true, onChange: (v) => seen.push(v) })))
    const radios = () => [...doc.querySelectorAll('input[type=radio]')]
    assert.deepStrictEqual(radios().length, 2)
    assert.deepStrictEqual(radios().find((r) => r.value === 'burn').checked, true)
    assert.deepStrictEqual(doc.querySelector('[data-testid="subtitle-mode"]').dataset.burn, 'true')
    await act(async () => radios().find((r) => r.value === 'clean').dispatchEvent(new dom.window.MouseEvent('click', { bubbles: true })))
    assert.deepEqual(seen, [false])
    await act(async () => root.render(createElement(Sub, { burnSubtitles: false, onChange: () => {} })))
    assert.deepStrictEqual(doc.querySelector('[data-testid="subtitle-mode"]').dataset.burn, 'false')
    assert.ok(doc.body.textContent.includes('CutPilot'))
    assert.ok(doc.body.textContent.includes('cutpilot_handoff.json'))

    let started = 0
    const mount = (props) => act(async () => root.render(createElement(Batch, { shotCount: 2, running: false, message: null, onStart: () => { started += 1 }, ...props })))
    await mount({ enabled: true })
    const btn = () => doc.querySelector('[data-testid="batch-start"]')
    assert.ok(btn().textContent.includes('確認無誤，建立批量生成任務'))
    await act(async () => btn().dispatchEvent(new dom.window.MouseEvent('click', { bubbles: true })))
    assert.deepStrictEqual(started, 1)
    await mount({ enabled: true, done: true })
    assert.deepStrictEqual(btn().disabled, true)
    assert.ok(btn().textContent.includes('已建立'))
  })
})

test('ShotAssessmentPanel shows evaluation per shot and reports overrides', async () => {
  await withDom(async ({ dom, doc, root, act, createElement, server }) => {
    const { default: Panel } = await server.ssrLoadModule('/src/features/director-console/ShotAssessmentPanel.tsx')
    const shots = [shot('s1', '甩尾追逐'), shot('s2', '兩人對話')]
    const picks = []
    await act(async () => root.render(createElement(Panel, { shots, decisions: { s1: 'use', s2: 'skip' }, onDecide: (id, d) => picks.push([id, d]) })))
    const row = (id) => doc.querySelector(`li[data-shot-id="${id}"]`)
    assert.deepStrictEqual(row('s1').dataset.level, 'recommended')
    assert.deepStrictEqual(row('s2').dataset.level, 'skippable')
    assert.deepStrictEqual(row('s2').dataset.decision, 'skip')
    await act(async () => row('s2').querySelector('[data-action="use"]').dispatchEvent(new dom.window.MouseEvent('click', { bubbles: true })))
    assert.deepEqual(picks, [['s2', 'use']])
    await act(async () => root.render(createElement(Panel, { shots, decisions: { s1: 'skip', s2: 'skip' }, onDecide: () => {} })))
    assert.ok(doc.body.textContent.includes('可直接進入下一步'))
  })
})

test('createBatchGenerate posts the body to the owner route and parses the queued plan (stubbed fetch)', async () => {
  await withDom(async ({ server }) => {
    const calls = []
    const realFetch = globalThis.fetch
    const respond = (payload, status = 200) => async (url, init) => {
      calls.push({ url: String(url), init })
      return new Response(JSON.stringify(payload), { status, headers: { 'content-type': 'application/json' } })
    }
    try {
      const { createBatchGenerate } = await server.ssrLoadModule('/src/api/batchGenerate.ts')
      const body = { step1: { script_confirmed: true, storyboard_confirmed: true, turnaround_locked: true }, step2: { mode: 'skipped' }, shots: [{ shot_id: 's1', duration_sec: 5, blocking: 'skip' }], burn_subtitles: false }
      globalThis.fetch = respond({ batch_job_id: 'c'.repeat(32), status: 'queued_awaiting_gpu_approval', gpu_started: false, burn_subtitles: false, cutpilot_handoff: 'cutpilot_handoff.json' })
      const plan = await createBatchGenerate(7, body)
      assert.deepStrictEqual(plan.batchJobId, 'c'.repeat(32))
      assert.deepStrictEqual(plan.burnSubtitles, false)
      assert.match(calls[0].url, /\/api\/projects\/7\/batch-generate$/)
      assert.deepStrictEqual(calls[0].init.method, 'POST')
      assert.deepEqual(JSON.parse(calls[0].init.body), body)
      globalThis.fetch = respond({ batch_job_id: 'c'.repeat(32), status: 'running', gpu_started: true, burn_subtitles: false })
      await assert.rejects(() => createBatchGenerate(7, body), /BATCH_RESPONSE_UNRECOGNIZED/)
      globalThis.fetch = respond({ detail: { code: 'STEP1_NOT_CONFIRMED', message: 'x' } }, 409)
      await assert.rejects(() => createBatchGenerate(7, body))
    } finally {
      globalThis.fetch = realFetch
    }
  })
})
