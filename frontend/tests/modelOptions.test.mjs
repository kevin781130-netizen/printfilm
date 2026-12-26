import assert from 'node:assert/strict'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { JSDOM } from 'jsdom'
import {
  DEFAULT_MODEL_OVERVIEW,
  MODEL_CAPABILITIES,
  effectiveSelection,
  parseModelOverview,
  selectModel,
} from '../src/lib/modelOptions.ts'

const backend = () => ({
  revision: 3,
  capabilities: MODEL_CAPABILITIES.map((m) => ({
    capability: m.key,
    selected: null,
    options: [{ id: `${m.key}-a`, name: 'A', available: true, note: '' }, { id: `${m.key}-b`, name: 'B', available: false, note: 'off' }],
  })),
})

test('default overview has six capabilities and only indextts2 enabled for TTS', () => {
  assert.deepEqual(DEFAULT_MODEL_OVERVIEW.capabilities.map((c) => c.capability), ['llm', 'image', 'video', 'tts', 'upscale', 'music'])
  const tts = DEFAULT_MODEL_OVERVIEW.capabilities.find((c) => c.capability === 'tts')
  assert.deepEqual(tts.options.filter((o) => o.available).map((o) => o.id), ['indextts2'])
})

test('parseModelOverview accepts backend shape and rejects malformed input (fallback, no crash)', () => {
  assert.deepStrictEqual(parseModelOverview(backend()).revision, 3)
  for (const bad of [null, undefined, 5, 'x', [], {}, { revision: 1 }, { revision: 'a', capabilities: [] },
    { ...backend(), capabilities: backend().capabilities.slice(1) },
    { ...backend(), capabilities: [...backend().capabilities.slice(1), { ...backend().capabilities[1] }] },
    { ...backend(), capabilities: backend().capabilities.map((c, i) => (i === 0 ? { ...c, capability: 'sapi' } : c)) },
    { ...backend(), capabilities: backend().capabilities.map((c, i) => (i === 0 ? { ...c, selected: 5 } : c)) },
    { ...backend(), capabilities: backend().capabilities.map((c, i) => (i === 0 ? { ...c, options: [{ id: 1 }] } : c)) }]) {
    assert.deepStrictEqual(parseModelOverview(bad), null)
  }
})

test('selectModel switches state, and rejects unknown/unavailable without mutating', () => {
  const base = parseModelOverview(backend())
  const r = selectModel(base, 'video', 'video-a')
  assert.deepStrictEqual(r.ok, true)
  assert.deepStrictEqual(r.overview.capabilities.find((c) => c.capability === 'video').selected, 'video-a')
  assert.deepStrictEqual(base.capabilities.find((c) => c.capability === 'video').selected, null)
  assert.deepEqual(selectModel(base, 'video', 'video-b'), { ok: false, code: 'OPTION_UNAVAILABLE' })
  assert.deepEqual(selectModel(base, 'video', 'nope'), { ok: false, code: 'UNKNOWN_OPTION' })
  assert.deepEqual(selectModel(base, 'sapi', 'x'), { ok: false, code: 'UNKNOWN_CAPABILITY' })
  const sapi = selectModel(DEFAULT_MODEL_OVERVIEW, 'tts', 'sapi')
  assert.deepStrictEqual(sapi.ok, false)
  assert.deepStrictEqual(selectModel(DEFAULT_MODEL_OVERVIEW, 'tts', 'qwen3_tts').ok, false) // 未啟用
})

test('effectiveSelection shows the first available option as default', () => {
  const cap = parseModelOverview(backend()).capabilities[0]
  assert.deepEqual(effectiveSelection(cap), { id: 'llm-a', isDefault: true })
  assert.deepEqual(effectiveSelection({ ...cap, selected: 'llm-b' }), { id: 'llm-b', isDefault: false })
  assert.deepEqual(effectiveSelection({ ...cap, options: [] }), { id: null, isDefault: true })
})

test('ModelSettingsPanel and BatchGeneratePanel render and react to selection / gate state', async () => {
  const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost' })
  for (const name of ['window', 'document']) {
    Object.defineProperty(globalThis, name, { configurable: true, writable: true, value: dom.window[name] })
  }
  Object.defineProperty(globalThis, 'IS_REACT_ACT_ENVIRONMENT', { configurable: true, writable: true, value: true })
  const { createServer } = await import('vite')
  const react = (await import('@vitejs/plugin-react')).default
  const { act, createElement } = await import('react')
  const { createRoot } = await import('react-dom/client')
  const server = await createServer({
    configFile: false,
    root: fileURLToPath(new URL('..', import.meta.url)),
    plugins: [react()],
    cacheDir: '.tmp/vite-model-options-tests',
    server: { middlewareMode: true, hmr: false, ws: false, watch: null },
  })
  let root
  try {
    const { default: Models } = await server.ssrLoadModule('/src/features/director-console/ModelSettingsPanel.tsx')
    const { default: Batch } = await server.ssrLoadModule('/src/features/director-console/BatchGeneratePanel.tsx')
    const doc = dom.window.document
    root = createRoot(doc.querySelector('#root'))
    const picks = []
    await act(async () => root.render(createElement(Models, {
      overview: DEFAULT_MODEL_OVERVIEW, status: 'fallback', error: null, onSelect: (c, o) => picks.push([c, o]),
    })))
    assert.deepStrictEqual(doc.querySelectorAll('select').length, 6)
    assert.ok(doc.body.textContent.includes('後端模型清單暫不可用'))
    const tts = doc.querySelector('select[data-capability="tts"]')
    assert.ok([...tts.options].find((o) => o.value === 'qwen3_tts').disabled, '未啟用引擎不可選')
    const video = doc.querySelector('select[data-capability="video"]')
    video.value = 'minimax-h3-fl2va'
    await act(async () => video.dispatchEvent(new dom.window.Event('change', { bubbles: true })))
    assert.deepEqual(picks, [['video', 'minimax-h3-fl2va']])
    await act(async () => root.render(createElement(Models, { overview: DEFAULT_MODEL_OVERVIEW, status: 'saving', error: 'x', onSelect: () => {} })))
    assert.ok(doc.querySelector('select').disabled)

    let started = 0
    const mount = (enabled) => act(async () => root.render(createElement(Batch, { shotCount: 2, enabled, running: false, message: null, onStart: () => { started += 1 } })))
    await mount(false)
    const btn = () => doc.querySelector('[data-testid="batch-start"]')
    assert.deepStrictEqual(btn().disabled, true)
    assert.ok(btn().textContent.includes('確認無誤，建立批量生成任務'))
    await act(async () => btn().dispatchEvent(new dom.window.MouseEvent('click', { bubbles: true })))
    assert.deepStrictEqual(started, 0)
    await mount(true)
    assert.deepStrictEqual(btn().disabled, false)
    await act(async () => btn().dispatchEvent(new dom.window.MouseEvent('click', { bubbles: true })))
    assert.deepStrictEqual(started, 1)
  } finally {
    if (root) await act(async () => root.unmount())
    await server.close()
    dom.window.close()
  }
})

test('page wiring: batch start is gated by canStartBatch and never auto-dispatches generation', async () => {
  const { readFileSync } = await import('node:fs')
  const page = readFileSync(new URL('../src/features/director-console/DirectorConsolePage.tsx', import.meta.url), 'utf8')
  assert.match(page, /enabled=\{batchEnabled\}/)
  assert.match(page, /const batchEnabled = canStartBatch\(gate, batchRunning\)/)
  assert.match(page, /if \(!canStartBatch\(gate, batchRunning\)\) return/)
  assert.doesNotMatch(page, /productionApi\.dispatch/)
})
