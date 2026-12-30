// W4189：4 處 GPU 確認改頁內對話框（零 window.confirm）＋重生成失敗顯示真實錯誤＋音訊格整格點聽、▶/⏸、互斥播放。
import assert from 'node:assert/strict'
import test from 'node:test'
import { readFileSync, readdirSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { JSDOM } from 'jsdom'

let act, createElement, useState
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
  ;({ act, createElement, useState } = await import('react'))
  const { createRoot } = await import('react-dom/client')
  const { createServer } = await import('vite')
  const react = (await import('@vitejs/plugin-react')).default
  const server = await createServer({ configFile: false, root: rootDir, plugins: [react()], cacheDir: '.tmp/vite-fixconfirm-tests', server: { middlewareMode: true, hmr: false, ws: false, watch: null } })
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

async function mountStrip(h, initial) {
  const { default: Strip } = await h.server.ssrLoadModule('/src/features/director-console/ShotMediaStrip.tsx')
  const Wrap = () => { const [items, setItems] = useState(initial); return createElement(Strip, { shotNo: 1, items, onChange: setItems, pick: async () => 'blob:local-preview' }) }
  await act(async () => h.root.render(createElement(Wrap)))
}

async function mountPage(h) {
  const { default: Page } = await h.server.ssrLoadModule('/src/features/director-console/DirectorConsolePage.tsx')
  const { I18nProvider } = await h.server.ssrLoadModule('/src/i18n/index.ts')
  const { MemoryRouter, Routes, Route } = await import('react-router-dom')
  await act(async () => h.root.render(createElement(MemoryRouter, { initialEntries: ['/drama/projects/35/director-console'] },
    createElement(I18nProvider, null, createElement(Routes, null, createElement(Route, { path: '/drama/projects/:projectId/director-console', element: createElement(Page) }))))))
  await act(async () => { await new Promise((r) => setTimeout(r, 120)) })
}

const dcDir = new URL('../src/features/director-console/', import.meta.url)
const statusBody = { generated: [1], assembled_url: null, assembled_stale: false, character_refs: ['/static/g/head.png'] }
const wait = (ms = 80) => act(async () => { await new Promise((r) => setTimeout(r, ms)) })
const dialog = () => document.querySelector('[data-testid="gpu-confirm"]')

test('原始碼：director-console 內零 window.confirm', () => {
  for (const f of readdirSync(dcDir).filter((n) => /\.tsx?$/.test(n))) {
    assert.doesNotMatch(readFileSync(new URL(f, dcDir), 'utf8'), /window\.confirm|\bconfirm\(`/, f)
  }
})

test('CSS：音訊格徽章不擋點擊（pointer-events: none）', () => {
  const css = readFileSync(new URL('directorConsole.css', dcDir), 'utf8')
  assert.match(css, /\.dc-tile-badge\s*\{[^}]*pointer-events:\s*none/)
})

test('重生成此鏡：彈頁內確認框（不呼叫 window.confirm），取消不送，確定才送 render＋confirm_gpu', async () => {
  const calls = []
  const h = await harness(async (url, init) => {
    calls.push([String(url), init?.body])
    if (String(url).includes('/director-workflow/status/')) return Response.json(statusBody)
    if (String(url).includes('/director-workflow/render')) return Response.json({ results: [] })
    return new Response('{}', { status: 404 })
  })
  try {
    let native = 0
    h.dom.window.confirm = () => { native += 1; return true }
    await mountPage(h)
    const regen = () => document.querySelector('[data-testid="regen-shot"]')
    const renders = () => calls.filter(([u]) => u.includes('/director-workflow/render'))
    await click(h.dom, regen())
    const box = dialog()
    assert.ok(box, '頁內確認框出現')
    assert.equal(box.getAttribute('role'), 'dialog')
    assert.match(box.textContent, /GPU/)
    assert.match(box.textContent, /重生成鏡 1/)
    assert.equal(renders().length, 0, '尚未確定前不送')
    await click(h.dom, box.querySelector('[data-testid="gpu-confirm-cancel"]'))
    await wait()
    assert.equal(dialog(), null, '取消後關閉')
    assert.equal(renders().length, 0, '取消不送')
    await click(h.dom, regen())
    assert.match(dialog().querySelector('[data-testid="gpu-confirm-ok"]').textContent, /確定送出/)
    await click(h.dom, dialog().querySelector('[data-testid="gpu-confirm-ok"]'))
    await wait()
    assert.equal(dialog(), null)
    assert.equal(renders().length, 1)
    assert.equal(JSON.parse(renders()[0][1]).confirm_gpu, true)
    assert.equal(native, 0, '從未呼叫 window.confirm')
  } finally { await h.cleanup() }
})

test('重生成失敗：顯示後端回傳的真實錯誤訊息', async () => {
  const h = await harness(async (url) => {
    if (String(url).includes('/director-workflow/status/')) return Response.json(statusBody)
    if (String(url).includes('/director-workflow/render')) return Response.json({ detail: 'tela 佇列已滿，請稍候' }, { status: 503 })
    return new Response('{}', { status: 404 })
  })
  try {
    await mountPage(h)
    await click(h.dom, document.querySelector('[data-testid="regen-shot"]'))
    await click(h.dom, dialog().querySelector('[data-testid="gpu-confirm-ok"]'))
    await wait(150)
    const note = document.querySelector('[data-testid="regen-note"]')
    assert.ok(note, '有失敗提示')
    assert.match(note.textContent, /重生成失敗/)
    assert.match(note.textContent, /tela 佇列已滿，請稍候/)
  } finally { await h.cleanup() }
})

test('音訊格：未播 ▶、播放中 ⏸；整格點擊播／停；點另一格自動停掉舊的', async () => {
  const h = await harness()
  try {
    const played = []
    const P = h.dom.window.HTMLMediaElement.prototype
    P.play = function () { played.push(this.getAttribute('src')); this.dispatchEvent(new h.dom.window.Event('play')); return Promise.resolve() }
    P.pause = function () { this.dispatchEvent(new h.dom.window.Event('pause')) }
    const a = (n) => ({ id: `a${n}`, kind: 'audio', url: `/static/a${n}.wav`, origin: 'manual', label: `音訊${n}`, dialogueSlot: n })
    await mountStrip(h, [a(1), a(2)])
    const tiles = () => [...document.querySelectorAll('.dc-tile-audio')]
    assert.equal(tiles().length, 2)
    for (const t of tiles()) { assert.ok(t.querySelector('.lucide-play'), '未播放顯示 ▶'); assert.equal(t.getAttribute('aria-pressed'), 'false') }
    await click(h.dom, tiles()[0])
    assert.deepEqual(played, ['/static/a1.wav'])
    assert.equal(tiles()[0].getAttribute('aria-pressed'), 'true')
    assert.ok(tiles()[0].querySelector('.lucide-pause'), '播放中顯示 ⏸')
    await click(h.dom, tiles()[1])
    assert.deepEqual(played, ['/static/a1.wav', '/static/a2.wav'])
    assert.equal(tiles()[0].getAttribute('aria-pressed'), 'false', '舊的一格自動停止')
    assert.ok(tiles()[0].querySelector('.lucide-play'))
    assert.equal(tiles()[1].getAttribute('aria-pressed'), 'true')
    await click(h.dom, tiles()[1])
    assert.equal(tiles()[1].getAttribute('aria-pressed'), 'false', '再點一次暫停')
  } finally { await h.cleanup() }
})
