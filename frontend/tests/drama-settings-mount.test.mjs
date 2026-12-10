import assert from 'node:assert/strict'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { JSDOM } from 'jsdom'
import { createServer } from 'vite'
import react from '@vitejs/plugin-react'
import { act, createElement } from 'react'
import { createRoot } from 'react-dom/client'
import { MemoryRouter } from 'react-router-dom'

test('mounted drama settings read, edit, save and refresh without implicit generation; explicit 401 is isolated', async () => {
  const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost', pretendToBeVisual: true })
  const previous = new Map()
  const install = (name, value) => {
    previous.set(name, Object.getOwnPropertyDescriptor(globalThis, name))
    Object.defineProperty(globalThis, name, { configurable: true, writable: true, value })
  }
  for (const name of ['window', 'document', 'navigator', 'HTMLElement', 'Node', 'Event', 'MouseEvent', 'localStorage', 'getComputedStyle']) install(name, dom.window[name])
  install('IS_REACT_ACT_ENVIRONMENT', true)
  localStorage.setItem('printfilm.locale', 'zh')
  localStorage.setItem('printfilm.chineseScript', 'zh-Hans')
  const calls = [], errors = []
  let script = { id: 1, project_id: 12, name: 'saved', source: 'existing creative '.repeat(5),
    summary: { seriesTitle: 'Saved settings', synopsis: 'Read without a provider' },
    params: { summary_status: 'failed', summary_error: 'Incorrect API key provided: private-test-sentinel' } }
  const project = () => ({ id: 12, title: 'Test', params: {}, script, team_id: null })
  let generationFails = true
  install('fetch', async (url, init = {}) => {
    const path = new URL(url).pathname, method = init.method || 'GET'
    calls.push({ path, method })
    if (path === '/api/drama/scripts/12') {
      if (method === 'PATCH') Object.assign(script, JSON.parse(init.body))
      return Response.json(script)
    }
    if (path === '/api/drama/projects/12') return Response.json(project())
    if (path === '/api/drama/projects/12/episodes') return Response.json([])
    if (path === '/api/drama/agents/script_summary' && method === 'POST') {
      if (generationFails) return Response.json({ detail: 'Incorrect API key provided: private-test-sentinel' }, { status: 401 })
      script = { ...script, summary: { seriesTitle: 'Explicit result' }, params: { summary_status: 'completed' } }
      return Response.json({ queued: true, task_id: 99, script })
    }
    if (method !== 'GET') throw new Error(`Unexpected mutation: ${method} ${path}`)
    if (path.includes('media-models')) return Response.json({ image_models: [], video_models: [], text_models: [], audio_models: [], defaults: {} })
    return Response.json([])
  })
  let server, root
  try {
    server = await createServer({ configFile: false, root: fileURLToPath(new URL('..', import.meta.url)), plugins: [react()],
      server: { middlewareMode: true, hmr: false, ws: false, watch: null }, logLevel: 'error' })
    const { OutlineStep } = await server.ssrLoadModule('/src/pages/drama/OutlineStep.tsx')
    const { I18nProvider } = await server.ssrLoadModule('/src/i18n/context.tsx')
    root = createRoot(document.querySelector('#root'))
    const render = () => act(async () => root.render(createElement(MemoryRouter, null, createElement(I18nProvider, null, createElement(OutlineStep, {
      projectId: 12, project: project(), onProjectChange: () => {}, onError: message => errors.push(message),
    })))))
    const click = async text => {
      const button = [...document.querySelectorAll('button')].find(b => b.textContent.trim() === text)
      assert.ok(button, `button ${text} exists`)
      assert.equal(button.disabled, false, `${text} is usable`)
      await act(async () => button.dispatchEvent(new MouseEvent('click', { bubbles: true })))
    }
    const generatingCalls = () => calls.filter(c => c.path.includes('/agents/') || c.path.includes('seed_assets'))
    await render()
    await click('全局设定')
    assert.match(document.body.textContent, /Saved settings/)
    assert.doesNotMatch(document.body.textContent, /private-test-sentinel/)
    assert.deepEqual(errors, [], 'stored provider failure is not a settings load failure')
    assert.equal(generatingCalls().length, 0)
    await click('编辑')
    await click('保存')
    assert.ok(calls.some(c => c.method === 'PATCH' && c.path === '/api/drama/scripts/12'))
    assert.equal(generatingCalls().length, 0, 'manual save never generates')
    const closeModal = () => act(async () => document.querySelector('.pf-modal-close').dispatchEvent(new MouseEvent('click', { bubbles: true })))
    await closeModal()
    await click('项目设置')
    assert.equal(generatingCalls().length, 0, 'opening project settings never generates')
    await closeModal()
    await click('全局设定')
    await click('重新生成')
    assert.equal(generatingCalls().length, 1, 'explicit click dispatches once')
    assert.doesNotMatch(document.body.textContent, /private-test-sentinel/)
    assert.match(document.body.textContent, /Saved settings/)
    await click('编辑')
    await click('保存')
    assert.equal(generatingCalls().length, 1, '401 does not prevent editing or invoke fallback')
    generationFails = false
    await click('重新生成')
    assert.equal(generatingCalls().length, 2)
    assert.match(document.body.textContent, /Explicit result/)
    // Fresh mount with no summary must also remain idle, and allow manual creation.
    await act(async () => root.unmount())
    script = { ...script, summary: null, params: {} }
    root = createRoot(document.querySelector('#root'))
    await render()
    await click('全局设定')
    assert.equal(generatingCalls().length, 2)
    await click('编辑')
    await click('保存')
    assert.equal(generatingCalls().length, 2)
    // Refresh of a completed saved summary cannot seed assets or fill episodes.
    await act(async () => root.unmount())
    script = { ...script, summary: { seriesTitle: 'Persisted manually' }, params: { summary_status: 'completed' } }
    root = createRoot(document.querySelector('#root'))
    await render()
    await click('全局设定')
    assert.match(document.body.textContent, /Persisted manually/)
    assert.equal(generatingCalls().length, 2)
    // Already-running work is observed to completion, never resumed or requeued.
    await act(async () => root.unmount())
    script = { ...script, summary: null, params: { summary_status: 'generating' } }
    const originalTimeout = globalThis.setTimeout
    let scheduledRead
    install('setTimeout', (callback, ms, ...args) => {
      if (ms === 2000) { scheduledRead = callback; return undefined }
      return originalTimeout(callback, ms, ...args)
    })
    root = createRoot(document.querySelector('#root'))
    await render()
    assert.equal(generatingCalls().length, 2)
    assert.equal(typeof scheduledRead, 'function')
    script = { ...script, summary: { seriesTitle: 'Existing job finished' }, params: { summary_status: 'completed' } }
    await act(async () => scheduledRead())
    await click('全局设定')
    assert.match(document.body.textContent, /Existing job finished/)
    assert.equal(generatingCalls().length, 2, 'terminal poll never starts assets/episodes')
  } finally {
    if (root) await act(async () => root.unmount())
    await server?.close()
    dom.window.close()
    for (const [name, descriptor] of previous) {
      if (descriptor) Object.defineProperty(globalThis, name, descriptor)
      else delete globalThis[name]
    }
  }
})
