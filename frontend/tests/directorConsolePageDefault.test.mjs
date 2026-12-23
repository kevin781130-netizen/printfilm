// FU2（#W1787）U7：DirectorConsolePage 預設音色必須是後端有效音色，
// 不得回退到 preset-female（會顯示「不受支援」且 select 為空白）。
import assert from 'node:assert/strict'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { JSDOM } from 'jsdom'

const BACKEND_IDS = ['narrator_calm', 'warm_storyteller', 'teacher_clear']

test('FU2 U7: DirectorConsolePage default voice is a valid backend voice (kills preset-female)', async () => {
  const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost' })
  for (const name of ['window', 'document', 'localStorage']) {
    Object.defineProperty(globalThis, name, {
      configurable: true, writable: true, value: dom.window[name],
    })
  }
  Object.defineProperty(globalThis, 'IS_REACT_ACT_ENVIRONMENT', {
    configurable: true, writable: true, value: true,
  })
  if (!dom.window.matchMedia) {
    dom.window.matchMedia = (query) => ({
      matches: false, media: query, onchange: null,
      addListener: () => {}, removeListener: () => {},
      addEventListener: () => {}, removeEventListener: () => {},
      dispatchEvent: () => false,
    })
  }

  const { createServer } = await import('vite')
  const react = (await import('@vitejs/plugin-react')).default
  const { act, createElement } = await import('react')
  const { createRoot } = await import('react-dom/client')
  const { MemoryRouter, Route, Routes } = await import('react-router-dom')

  const server = await createServer({
    configFile: false,
    root: fileURLToPath(new URL('..', import.meta.url)),
    plugins: [react()],
    cacheDir: '.tmp/vite-director-console-page-default-tests',
    server: { middlewareMode: true, hmr: false, ws: false, watch: null },
  })
  let root
  try {
    const { default: Page } = await server.ssrLoadModule(
      '/src/features/director-console/DirectorConsolePage.tsx')
    const { I18nProvider } = await server.ssrLoadModule('/src/i18n/context.tsx')
    const doc = dom.window.document
    root = createRoot(doc.querySelector('#root'))
    await act(async () => root.render(createElement(
      MemoryRouter,
      { initialEntries: ['/drama/projects/1/director-console'] },
      createElement(I18nProvider, null,
        createElement(Routes, null,
          createElement(Route, {
            path: '/drama/projects/:id/director-console',
            element: createElement(Page),
          }),
        ),
      ),
    )))

    const next = [...doc.querySelectorAll('button')]
      .find((b) => b.textContent.trim() === '下一步')
    assert.ok(next, '下一步 button must exist')
    for (let step = 0; step < 3; step += 1) {
      assert.equal(next.disabled, false, `step ${step} must be proceedable`)
      await act(async () => next.dispatchEvent(new dom.window.MouseEvent('click', { bubbles: true })))
    }

    const select = doc.querySelector('#dc-voice')
    assert.ok(select, 'voice select must exist on the final step')
    assert.ok(BACKEND_IDS.includes(select.value),
      `default voice must be a backend voice, got "${select.value}" (kills preset-female)`)
    assert.ok(!doc.body.textContent.includes('不受支援'),
      'default voice must not trigger the unsupported-voice alert')
  } finally {
    if (root) await act(async () => root.unmount())
    await server.close()
    dom.window.close()
  }
})