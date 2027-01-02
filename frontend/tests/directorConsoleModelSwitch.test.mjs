// FIX1 P2-1：模型儲存進行中切換專案，舊專案的回應不得寫入新專案的面板。
import assert from 'node:assert/strict'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { JSDOM } from 'jsdom'
import { DEFAULT_MODEL_OVERVIEW } from '../src/lib/modelOptions.ts'

const overview = (revision, videoSelected) => ({
  revision,
  capabilities: DEFAULT_MODEL_OVERVIEW.capabilities.map((cap) => ({
    ...cap,
    selected: cap.capability === 'video' ? videoSelected : null,
  })),
})
const json = (body) => new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } })

test('late model-selection response from the previous project is discarded after switching projects', async () => {
  const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost' })
  for (const name of ['window', 'document', 'localStorage']) {
    Object.defineProperty(globalThis, name, { configurable: true, writable: true, value: dom.window[name] })
  }
  Object.defineProperty(globalThis, 'IS_REACT_ACT_ENVIRONMENT', { configurable: true, writable: true, value: true })
  if (!dom.window.matchMedia) {
    dom.window.matchMedia = (query) => ({
      matches: false, media: query, onchange: null, addListener() {}, removeListener() {},
      addEventListener() {}, removeEventListener() {}, dispatchEvent: () => false,
    })
  }
  dom.window.requestAnimationFrame = (cb) => setTimeout(() => cb(Date.now()), 0)
  dom.window.cancelAnimationFrame = (id) => clearTimeout(id)
  const realFetch = globalThis.fetch
  let releasePut
  const putGate = new Promise((resolve) => { releasePut = resolve })
  const puts = []
  globalThis.fetch = async (url, init) => {
    const u = String(url)
    const method = (init?.method ?? 'GET').toUpperCase()
    if (/\/lora-settings\//.test(u)) return json({ settings: null })
    if (/\/api\/projects\/1\/model-options$/.test(u)) return json(overview(0, null))
    if (/\/api\/projects\/2\/model-options$/.test(u)) return json(overview(5, 'minimax-h3-ref2va'))
    if (/\/api\/projects\/1\/model-selection$/.test(u) && method === 'PUT') {
      puts.push(JSON.parse(init.body))
      await putGate
      return json(overview(1, 'minimax-h3-fl2va')) // 舊專案（1）遲到的儲存結果
    }
    throw new Error('network disabled in test')
  }

  const { createServer } = await import('vite')
  const react = (await import('@vitejs/plugin-react')).default
  const { act, createElement } = await import('react')
  const { createRoot } = await import('react-dom/client')
  const { MemoryRouter, Route, Routes, useNavigate } = await import('react-router-dom')
  const server = await createServer({
    configFile: false,
    root: fileURLToPath(new URL('..', import.meta.url)),
    plugins: [react()],
    cacheDir: '.tmp/vite-director-console-model-switch-tests',
    server: { middlewareMode: true, hmr: false, ws: false, watch: null },
  })
  let root
  try {
    const { default: Page } = await server.ssrLoadModule('/src/features/director-console/DirectorConsolePage.tsx')
    const { I18nProvider } = await server.ssrLoadModule('/src/i18n/context.tsx')
    const doc = dom.window.document
    let navigate
    const Nav = () => { navigate = useNavigate(); return null }
    root = createRoot(doc.querySelector('#root'))
    const flush = () => act(async () => { await new Promise((resolve) => setTimeout(resolve, 60)) })
    await act(async () => root.render(createElement(
      MemoryRouter,
      { initialEntries: ['/drama/projects/1/director-console'] },
      createElement(I18nProvider, null,
        createElement(Nav),
        createElement(Routes, null,
          createElement(Route, { path: '/drama/projects/:id/director-console', element: createElement(Page) }),
        ),
      ),
    )))
    await flush()
    // W4157 V6：模型設定改為獨立頁籤（?view=models），不再是彈窗按鈕。
    const toggle = [...doc.querySelectorAll('a, button')].find((b) => /模型自/.test(b.textContent) && !b.closest('.pf-app-topbar'))
    assert.ok(toggle, 'model settings toggle must exist')
    await act(async () => toggle.dispatchEvent(new dom.window.MouseEvent('click', { bubbles: true })))
    await flush()
    assert.equal(doc.querySelector('[data-model-status]').getAttribute('data-model-status'), 'ready')

    const video = () => doc.querySelector('select[data-capability="video"]')
    video().value = 'minimax-h3-fl2va'
    await act(async () => video().dispatchEvent(new dom.window.Event('change', { bubbles: true })))
    assert.equal(puts.length, 0, 'W4363：切換只是草稿，未按儲存不送 PUT')
    await act(async () => doc.querySelector('[data-testid="save-model-video"]').dispatchEvent(new dom.window.MouseEvent('click', { bubbles: true })))
    assert.equal(puts.length, 1, 'PUT for project 1 must be in flight')
    assert.equal(doc.querySelector('[data-model-status]').getAttribute('data-model-status'), 'saving')

    // 儲存尚未回應就切到專案 2
    await act(async () => navigate('/drama/projects/2/director-console?view=models'))
    await flush()
    assert.equal(video().value, 'minimax-h3-ref2va', 'project 2 panel shows project 2 selection')

    // 舊專案的儲存回應此時才到：必須被丟棄
    releasePut()
    await flush()
    assert.equal(video().value, 'minimax-h3-ref2va', 'late response from project 1 must not overwrite project 2')
    assert.equal(doc.querySelector('[data-model-status]').getAttribute('data-model-status'), 'ready')
  } finally {
    globalThis.fetch = realFetch
    if (root) await act(async () => root.unmount())
    await server.close()
    dom.window.close()
  }
})
