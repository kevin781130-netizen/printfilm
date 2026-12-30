// W4160：模型自選設定頁的「導演寫稿 SKILL（.md 可替換）」卡。
import assert from 'node:assert/strict'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { JSDOM } from 'jsdom'

const rootDir = fileURLToPath(new URL('..', import.meta.url))
let act, createElement

async function harness(fetchImpl) {
  const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost' })
  const previous = new Map()
  const install = (name, value) => { previous.set(name, Object.getOwnPropertyDescriptor(globalThis, name)); Object.defineProperty(globalThis, name, { configurable: true, writable: true, value }) }
  for (const name of ['window', 'document', 'localStorage']) install(name, dom.window[name])
  install('IS_REACT_ACT_ENVIRONMENT', true)
  install('fetch', fetchImpl)
  ;({ act, createElement } = await import('react'))
  const { createRoot } = await import('react-dom/client')
  const { createServer } = await import('vite')
  const react = (await import('@vitejs/plugin-react')).default
  const server = await createServer({ configFile: false, root: rootDir, plugins: [react()], cacheDir: '.tmp/vite-skill-card-tests', server: { middlewareMode: true, hmr: false, ws: false, watch: null } })
  const root = createRoot(document.querySelector('#root'))
  const { default: Card } = await server.ssrLoadModule('/src/features/director-console/SkillCard.tsx')
  await act(async () => root.render(createElement(Card)))
  const settle = () => act(async () => { await new Promise((r) => setTimeout(r, 60)) })
  await settle()
  const cleanup = async () => { await act(async () => root.unmount()); await server.close(); dom.window.close(); for (const [n, d] of previous) { if (d) Object.defineProperty(globalThis, n, d); else delete globalThis[n] } }
  return { dom, settle, cleanup }
}
const setValue = (dom, el, value, type = 'change') => act(async () => {
  Object.getOwnPropertyDescriptor(dom.window.HTMLSelectElement.prototype, 'value').set.call(el, value)
  el.dispatchEvent(new dom.window.Event(type, { bubbles: true }))
})

test('後端 404：顯示「minimax_h3_director_skill.md（內建預設）」友善狀態，還原鈕停用', async () => {
  const h = await harness(async () => new Response('{}', { status: 404 }))
  try {
    assert.match(document.querySelector('[data-testid="skill-active"]').textContent, /minimax_h3_director_skill\.md（內建預設）/)
    assert.ok(document.querySelector('[data-testid="skill-offline"]'))
    assert.equal(document.querySelector('[data-testid="skill-reset"]').disabled, true)
    assert.equal(document.querySelector('[data-testid="skill-upload"]').getAttribute('accept'), '.md')
    assert.ok(document.querySelector('[data-testid="skill-preview"]'))
    assert.ok(!document.body.textContent.includes('指令碼'))
  } finally { await h.cleanup() }
})

test('有後端：顯示生效 .md、可切換、可還原預設、可預覽內容', async () => {
  const calls = []
  let active = 'noir.md'
  const h = await harness(async (url, init) => {
    url = String(url)
    calls.push([url, init?.method ?? 'GET', init?.body])
    if (url.endsWith('/skill/select')) { active = JSON.parse(init.body).name; return Response.json({ ok: true }) }
    if (url.endsWith('/api/director-workflow/skill')) return Response.json({ active, available: ['noir.md', 'comedy.md'], content: '# 黑色電影風\n鏡頭一律低調光' })
    return new Response('{}', { status: 404 })
  })
  try {
    assert.equal(document.querySelector('[data-testid="skill-offline"]'), null)
    assert.match(document.querySelector('[data-testid="skill-active"]').textContent, /noir\.md/)
    assert.match(document.querySelector('[data-testid="skill-preview"] pre').textContent, /黑色電影風/)
    await setValue(h.dom, document.querySelector('[data-testid="skill-select"]'), 'comedy.md')
    await h.settle()
    const sel = calls.find(([u]) => u.endsWith('/skill/select'))
    assert.equal(sel[1], 'POST'); assert.deepEqual(JSON.parse(sel[2]), { name: 'comedy.md' })
    assert.match(document.querySelector('[data-testid="skill-active"]').textContent, /comedy\.md/)
    await act(async () => document.querySelector('[data-testid="skill-reset"]').dispatchEvent(new h.dom.window.MouseEvent('click', { bubbles: true })))
    await h.settle()
    const last = calls.filter(([u]) => u.endsWith('/skill/select')).pop()
    assert.deepEqual(JSON.parse(last[2]), { name: 'minimax_h3_director_skill.md' })
    assert.match(document.querySelector('[data-testid="skill-active"]').textContent, /內建預設/)
  } finally { await h.cleanup() }
})

test('上傳 .md 走 POST /skill/upload（multipart）；非 .md 在前端擋下不送', async () => {
  const calls = []
  const h = await harness(async (url, init) => {
    url = String(url); calls.push([url, init?.method ?? 'GET', init?.body])
    if (url.endsWith('/skill/upload')) return Response.json({ ok: true })
    if (url.endsWith('/api/director-workflow/skill')) return Response.json({ active: 'minimax_h3_director_skill.md', available: [] })
    return new Response('{}', { status: 404 })
  })
  try {
    const input = document.querySelector('[data-testid="skill-upload"]')
    const send = (file) => act(async () => { Object.defineProperty(input, 'files', { configurable: true, value: [file] }); input.dispatchEvent(new h.dom.window.Event('change', { bubbles: true })) })
    await send(new h.dom.window.File(['x'], 'bad.txt', { type: 'text/plain' }))
    await h.settle()
    assert.equal(calls.filter(([u]) => u.endsWith('/skill/upload')).length, 0)
    assert.match(document.querySelector('[data-testid="skill-note"]').textContent, /\.md/)
    await send(new h.dom.window.File(['# 新規則'], 'mine.md', { type: 'text/markdown' }))
    await h.settle()
    const up = calls.find(([u]) => u.endsWith('/skill/upload'))
    assert.ok(up); assert.equal(up[1], 'POST'); assert.ok(up[2] instanceof globalThis.FormData || typeof up[2]?.get === 'function')
    assert.match(document.querySelector('[data-testid="skill-note"]').textContent, /mine\.md/)
  } finally { await h.cleanup() }
})
