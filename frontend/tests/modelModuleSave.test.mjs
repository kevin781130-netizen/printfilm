// W4364：模型頁「儲存此模組」——精簡模組標題列、六種狀態、失敗顯示真實步驟與後端原因、重試、讀回比對。
import assert from 'node:assert/strict'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { JSDOM } from 'jsdom'
import { describeSaveError, moduleSaveState } from '../src/lib/modelModuleSave.ts'

test('describeSaveError：細項 422 說明模型已寫入、帶 HTTP 狀態與後端原因、提示重啟舊版後端', () => {
  const e = Object.assign(new Error('Field required; Extra inputs are not permitted'), { status: 422 })
  const msg = describeSaveError({ step: 'details', cause: e, modelWritten: true })
  assert.match(msg, /模型選擇已寫入/)
  assert.match(msg, /細項設定/)
  assert.match(msg, /HTTP 422/)
  assert.match(msg, /Field required/)
  assert.match(msg, /重啟後端/)
})

test('describeSaveError：模型 409 衝突、網路錯誤、讀回不一致各有明確說明', () => {
  assert.match(describeSaveError({ step: 'model', cause: Object.assign(new Error('revision'), { status: 409 }), modelWritten: false }), /其他分頁.*已重新讀取.*重試/)
  assert.match(describeSaveError({ step: 'model', cause: new TypeError('Failed to fetch'), modelWritten: false }), /連不到後端/)
  assert.match(describeSaveError({ step: 'readback', cause: null, modelWritten: true, mismatch: ['videoLoras', '模型'] }), /讀回.*不一致.*videoLoras、模型/)
})

test('moduleSaveState：unavailable > saving > error > dirty > unset > saved', () => {
  const base = { backendReady: true, saving: false, error: null, draft: false, selected: true, detailsMatch: true, detailsNeverSaved: false, detailsAtDefault: true }
  assert.equal(moduleSaveState({ ...base, backendReady: false, saving: true }), 'unavailable')
  assert.equal(moduleSaveState({ ...base, saving: true, error: 'x' }), 'saving')
  assert.equal(moduleSaveState({ ...base, error: 'x', draft: true }), 'error')
  assert.equal(moduleSaveState({ ...base, draft: true }), 'dirty')
  assert.equal(moduleSaveState({ ...base, detailsMatch: false }), 'dirty')
  assert.equal(moduleSaveState({ ...base, selected: false, detailsMatch: false, detailsNeverSaved: true, detailsAtDefault: true }), 'unset', '從沒存過且仍是預設＝尚未設定，不是未儲存')
  assert.equal(moduleSaveState({ ...base, selected: false, detailsMatch: false, detailsNeverSaved: true, detailsAtDefault: false }), 'dirty')
  assert.equal(moduleSaveState(base), 'saved')
  assert.equal(moduleSaveState({ ...base, detailsMatch: false, detailsNeverSaved: true, detailsAtDefault: true }), 'saved', '模型已存、細項從沒存過且仍是預設：沒有東西要存＝已儲存')
  assert.equal(moduleSaveState({ ...base, detailsMatch: false, detailsNeverSaved: false, detailsAtDefault: true }), 'dirty', '細項存過別的值、現在改回預設：要存')
})

let act, createElement
const rootDir = fileURLToPath(new URL('..', import.meta.url))

async function harness(fetchImpl) {
  const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost' })
  const previous = new Map()
  const install = (name, value) => {
    previous.set(name, Object.getOwnPropertyDescriptor(globalThis, name))
    Object.defineProperty(globalThis, name, { configurable: true, writable: true, value })
  }
  dom.window.matchMedia = (query) => ({ matches: false, media: query, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {} })
  for (const name of ['window', 'document', 'localStorage']) install(name, dom.window[name])
  install('IS_REACT_ACT_ENVIRONMENT', true)
  install('fetch', fetchImpl ?? (async () => new Response('{}', { status: 404 })))
  ;({ act, createElement } = await import('react'))
  const { createRoot } = await import('react-dom/client')
  const { createServer } = await import('vite')
  const react = (await import('@vitejs/plugin-react')).default
  const server = await createServer({ configFile: false, root: rootDir, plugins: [react()], cacheDir: '.tmp/vite-modelsave-tests', server: { middlewareMode: true, hmr: false, ws: false, watch: null } })
  const root = createRoot(document.querySelector('#root'))
  const cleanup = async () => {
    await act(async () => root.unmount())
    await server.close()
    dom.window.close()
    for (const [name, d] of previous) { if (d) Object.defineProperty(globalThis, name, d); else delete globalThis[name] }
  }
  return { dom, server, root, cleanup }
}
const click = (dom, el) => act(async () => el.dispatchEvent(new dom.window.MouseEvent('click', { bubbles: true })))

async function mountPage(h, view = 'drama') {
  const { default: Page } = await h.server.ssrLoadModule('/src/features/director-console/DirectorConsolePage.tsx')
  const { I18nProvider } = await h.server.ssrLoadModule('/src/i18n/index.ts')
  const { MemoryRouter, Routes, Route } = await import('react-router-dom')
  await act(async () => h.root.render(createElement(MemoryRouter, { initialEntries: [`/drama/projects/35/director-console?view=${view}`] },
    createElement(I18nProvider, null, createElement(Routes, null, createElement(Route, { path: '/drama/projects/:projectId/director-console', element: createElement(Page) }))))))
  await act(async () => { await new Promise((r) => setTimeout(r, 120)) })
}
const setValue = (dom, el, value, type = 'input') => act(async () => {
  const proto = el.tagName === 'TEXTAREA' ? dom.window.HTMLTextAreaElement.prototype : el.tagName === 'SELECT' ? dom.window.HTMLSelectElement.prototype : dom.window.HTMLInputElement.prototype
  Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, value)
  el.dispatchEvent(new dom.window.Event(type, { bubbles: true }))
})



const wait = (ms = 120) => act(async () => { await new Promise((r) => setTimeout(r, ms)) })
const json = (body, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
const cap = (k, selected, opts) => ({ capability: k, selected, selected_ids: selected ? [selected] : [], options: opts.map((id) => ({ id, name: id.toUpperCase(), available: true, note: '' })) })
const overview = (rev, sel = {}) => ({ revision: rev, capabilities: [
  cap('llm', sel.llm ?? null, ['openai-compatible-router']), cap('image', sel.image ?? 'fineview-h3i-v2', ['minimax-h3-image', 'fineview-h3i-v2']),
  cap('video', sel.video ?? null, ['minimax-h3-ref2va']), cap('tts', sel.tts ?? 'qwen3-tts', ['qwen3-tts', 'edge-tts']),
  cap('upscale', null, ['seedvr2']), cap('music', null, ['ace-step'])] })

/** 可控後端：model-selection 與 lora-settings 的 PUT 行為由測試切換。 */
function backend() {
  const s = { rev: 7, sel: {}, details: null, loraPut: 'ok', hold: null, puts: [] }
  s.fetch = async (url, init) => {
    url = String(url)
    const m = init?.method ?? 'GET'
    if (url.includes('/model-options')) return json(overview(s.rev, s.sel))
    if (url.includes('/model-selection')) {
      const b = JSON.parse(init.body); s.puts.push(['model', b])
      if (s.hold) await s.hold
      Object.entries(b.selection).forEach(([k, v]) => { s.sel[k] = v[0] }); s.rev += 1
      return json(overview(s.rev, s.sel))
    }
    if (url.includes('/lora-settings/')) {
      if (m === 'PUT') {
        const b = JSON.parse(init.body); s.puts.push(['details', b])
        if (s.loraPut === '422') return json({ detail: [{ msg: 'Field required' }, { msg: 'Extra inputs are not permitted' }] }, 422)
        s.details = { ...(s.details ?? {}), ...b, ...(s.loraPut === 'drift' ? { textModel: 'something-else' } : {}) }
        return json({ ok: true })
      }
      return json({ settings: s.details })
    }
    if (url.includes('/director-workflow/status/')) return json({ generated: [], assembled_url: null, assembled_stale: false, character_refs: [], shots: [] })
    return json({}, 404)
  }
  return s
}
const tid = (id) => document.querySelector(`[data-testid="${id}"]`)
const state = (k) => tid(`model-module-${k}`).getAttribute('data-state')

test('頁面：初始狀態——TTS 已儲存、LLM 尚未設定（不是未儲存）；改 TTS 下拉變未儲存', async () => {
  const s = backend(); const h = await harness(s.fetch)
  try {
    await mountPage(h, 'models'); await wait(200)
    assert.equal(state('tts'), 'saved'); assert.match(tid('model-save-status-tts').textContent, /已儲存/)
    assert.equal(state('llm'), 'unset'); assert.match(tid('model-save-status-llm').textContent, /尚未設定/)
    assert.equal(tid('save-model-tts').disabled, true, '已儲存時按鈕不必按')
    await setValue(h.dom, document.querySelector('select[data-capability="tts"]'), 'edge-tts', 'change')
    assert.equal(state('tts'), 'dirty'); assert.match(tid('model-save-status-tts').textContent, /未儲存/)
    assert.equal(tid('save-model-tts').disabled, false)
  } finally { await h.cleanup() }
})

test('頁面：儲存中鎖按鈕；細項被拒（422）→ 失敗徽章＋真實原因＋重試；後端修好按重試→已儲存', async () => {
  const s = backend(); let release; s.hold = new Promise((r) => { release = r }); s.loraPut = '422'
  const h = await harness(s.fetch)
  try {
    await mountPage(h, 'models'); await wait(200)
    await click(h.dom, tid('save-model-llm'))
    assert.equal(state('llm'), 'saving'); assert.match(tid('model-save-status-llm').textContent, /儲存中/)
    assert.equal(tid('save-model-llm').disabled, true)
    assert.equal(tid('save-model-tts').disabled, true, '儲存中其他模組也先鎖住，避免 revision 衝突')
    assert.doesNotMatch(document.querySelector('.dc-models-note').textContent, /暫不可用/, '儲存中不能誤報後端不可用')
    s.hold = null; release(); await wait(200)
    assert.equal(state('llm'), 'error')
    assert.match(tid('model-save-status-llm').textContent, /儲存失敗/)
    const err = tid('model-save-error-llm').textContent
    assert.match(err, /模型選擇已寫入/); assert.match(err, /HTTP 422/); assert.match(err, /Field required/)
    assert.doesNotMatch(err, /^儲存或讀回失敗$/)
    assert.match(tid('save-model-llm').textContent, /重試/)
    s.loraPut = 'ok'
    await click(h.dom, tid('save-model-llm')); await wait(200)
    assert.equal(state('llm'), 'saved'); assert.equal(tid('model-save-error-llm'), null)
    assert.deepEqual(s.puts.filter(([k]) => k === 'details').at(-1)[1], { textModel: '' })
  } finally { await h.cleanup() }
})

test('頁面：讀回不一致 → 失敗並點名欄位', async () => {
  const s = backend(); s.loraPut = 'drift'
  const h = await harness(s.fetch)
  try {
    await mountPage(h, 'models'); await wait(200)
    await click(h.dom, tid('save-model-llm')); await wait(200)
    assert.equal(state('llm'), 'error')
    assert.match(tid('model-save-error-llm').textContent, /讀回.*不一致.*textModel/)
  } finally { await h.cleanup() }
})

test('頁面：後端模型清單不可用（如專案已刪 404）→ 無法儲存、說明原因、按鈕停用', async () => {
  const h = await harness(async (url) => String(url).includes('/model-options') ? json({ detail: 'Not Found' }, 404) : json({}, 404))
  try {
    await mountPage(h, 'models'); await wait(200)
    for (const k of ['llm', 'image', 'video', 'tts', 'music', 'upscale']) {
      assert.equal(state(k), 'unavailable', k)
      assert.equal(tid(`save-model-${k}`).disabled, true)
    }
    assert.match(tid('model-save-status-tts').textContent, /無法儲存/)
    assert.match(tid('model-save-status-tts').getAttribute('title'), /後端/)
  } finally { await h.cleanup() }
})

test('頁面：每個模組一條標題列（標題＋狀態徽章＋按鈕），不再有整排灰色大按鈕', async () => {
  const s = backend(); const h = await harness(s.fetch)
  try {
    await mountPage(h, 'models'); await wait(200)
    for (const k of ['llm', 'image', 'video', 'tts', 'music', 'upscale']) {
      const bar = tid(`model-module-${k}`)
      assert.ok(bar.classList.contains('dc-module-bar'), k)
      assert.ok(bar.querySelector('.dc-module-title'), `${k} 有標題`)
      assert.ok(bar.contains(tid(`model-save-status-${k}`)) && bar.contains(tid(`save-model-${k}`)), `${k} 狀態與按鈕在同一列`)
    }
    assert.equal(document.querySelectorAll('.dc-models-page .dc-actions [data-testid^="save-model-"]').length, 0)
  } finally { await h.cleanup() }
})
