// W4144 H3 融合版單頁三區導演台：jsdom 實際渲染與互動（素材條 9/3/3/12 鎖、一鍵貼合、新增鏡頭、預填不覆蓋手動、底部無字幕預設）。
import assert from 'node:assert/strict'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { JSDOM } from 'jsdom'

// react／react-dom／vite 必須在 JSDOM 全域安裝「之後」才動態載入，否則 textarea onChange 不會觸發（見 directorConsoleGateTimeline 測試開頭說明）。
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
  const server = await createServer({ configFile: false, root: rootDir, plugins: [react()], cacheDir: '.tmp/vite-h3-fusion-tests', server: { middlewareMode: true, hmr: false, ws: false, watch: null } })
  const root = createRoot(document.querySelector('#root'))
  const waitFor = async (pred, label) => {
    const end = Date.now() + 5000
    while (Date.now() < end) { if (pred()) return; await act(async () => { await new Promise((r) => setTimeout(r, 25)) }) }
    throw new Error(`timeout waiting for ${label}`)
  }
  const cleanup = async () => {
    await act(async () => root.unmount())
    await server.close()
    dom.window.close()
    for (const [name, d] of previous) { if (d) Object.defineProperty(globalThis, name, d); else delete globalThis[name] }
  }
  return { dom, server, root, waitFor, cleanup }
}

const click = (dom, el) => act(async () => el.dispatchEvent(new dom.window.MouseEvent('click', { bubbles: true })))
const setValue = (dom, el, value, type = 'input') => act(async () => {
  const proto = el.tagName === 'TEXTAREA' ? dom.window.HTMLTextAreaElement.prototype : el.tagName === 'SELECT' ? dom.window.HTMLSelectElement.prototype : dom.window.HTMLInputElement.prototype
  Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, value)
  el.dispatchEvent(new dom.window.Event(type, { bubbles: true }))
})

const item = (kind, n, origin = 'manual') => ({ id: `${kind}${n}`, kind, url: `/static/${kind}${n}`, origin, label: `${kind}${n}` })

async function mountStrip(h, initial) {
  const { default: Strip } = await h.server.ssrLoadModule('/src/features/director-console/ShotMediaStrip.tsx')
  const Wrap = () => { const [items, setItems] = useState(initial); return createElement(Strip, { shotNo: 1, items, onChange: setItems }) }
  await act(async () => h.root.render(createElement(Wrap)))
  await click(h.dom, document.querySelector('[data-testid="media-add-1"]'))
}

test('H3 素材條：卡片只顯示已放入素材與「+ 素材 (n/12)」，不畫空方格', async () => {
  const h = await harness()
  try {
    await mountStrip(h, [item('image', 1, 'character_auto'), item('image', 2)])
    const btn = document.querySelector('[data-testid="media-add-1"]')
    assert.match(btn.textContent, /素材 \(2\/12\)/)
    assert.equal(document.querySelectorAll('.dc-media-thumbs li').length, 2)
    assert.equal(document.querySelectorAll('[data-testid="auto-badge"]').length, 1, '只有自動角色槽有鎖臉徽章')
    assert.ok(document.querySelector('[data-testid="media-pop-1"]'), '點開才有三類面板')
    assert.equal(document.querySelector('[data-testid="count-image"]').textContent, '2/9')
    assert.equal(document.querySelector('[data-testid="count-audio"]').textContent, '0/3')
    assert.equal(document.querySelector('[data-testid="count-video"]').textContent, '0/3')
  } finally { await h.cleanup() }
})

test('H3 素材條：圖 9/9 只鎖圖；音 3/3 只鎖音；影 3/3 只鎖影', async () => {
  for (const [kind, n, others] of [['image', 9, ['audio', 'video']], ['audio', 3, ['image', 'video']], ['video', 3, ['image', 'audio']]]) {
    const h = await harness()
    try {
      await mountStrip(h, Array.from({ length: n }, (_, i) => item(kind, i + 1)))
      assert.equal(document.querySelector(`[data-testid="plus-${kind}"]`).disabled, true, `${kind} locked`)
      for (const o of others) assert.equal(document.querySelector(`[data-testid="plus-${o}"]`).disabled, false, `${o} stays open`)
      assert.ok(!document.querySelector('[data-testid="media-full"]'))
    } finally { await h.cleanup() }
  }
})

test('H3 素材條：合計 12 時所有 + 鎖死並提示 MiniMax-H3 上限，移除一項即解鎖', async () => {
  const h = await harness()
  try {
    const items = [...[1, 2, 3, 4, 5, 6].map((i) => item('image', i)), ...[1, 2, 3].map((i) => item('audio', i)), ...[1, 2, 3].map((i) => item('video', i))]
    await mountStrip(h, items)
    for (const k of ['image', 'audio', 'video']) assert.equal(document.querySelector(`[data-testid="plus-${k}"]`).disabled, true, k)
    assert.match(document.querySelector('[data-testid="media-full"]').textContent, /MiniMax-H3[\s\S]*12/)
    assert.match(document.querySelector('[data-testid="media-add-1"]').textContent, /12\/12/)
    await click(h.dom, document.querySelector('button[aria-label="移除 image1"]'))
    assert.equal(document.querySelector('[data-testid="plus-image"]').disabled, false)
    assert.equal(document.querySelector('[data-testid="plus-audio"]').disabled, true, '音訊仍 3/3')
    assert.ok(!document.querySelector('[data-testid="media-full"]'))
  } finally { await h.cleanup() }
})

const statusBody = { generated: [], assembled_url: null, assembled_stale: false, character_refs: ['/static/g/char_sheet.png', '/static/g/char_head.png'] }
const fetchStatus = async (url) => String(url).includes('/api/director-workflow/status/') ? Response.json(statusBody) : new Response('{}', { status: 404 })

async function mountPage(h) {
  const { default: Page } = await h.server.ssrLoadModule('/src/features/director-console/DirectorConsolePage.tsx')
  const { I18nProvider } = await h.server.ssrLoadModule('/src/i18n/index.ts')
  const { MemoryRouter, Routes, Route } = await import('react-router-dom')
  await act(async () => h.root.render(createElement(MemoryRouter, { initialEntries: ['/drama/projects/35/director-console'] },
    createElement(I18nProvider, null, createElement(Routes, null, createElement(Route, { path: '/drama/projects/:projectId/director-console', element: createElement(Page) }))))))
}

test('H3 頁面：一鍵貼合把 status 的 character_refs 鎖入每鏡第 1～3 格，並顯示鎖臉徽章與頭肩／三視圖標籤', async () => {
  const h = await harness(fetchStatus)
  try {
    await mountPage(h)
    await h.waitFor(() => document.querySelectorAll('[data-testid="cast-thumbs"] li').length === 2, 'status character refs')
    const labels = [...document.querySelectorAll('[data-testid="cast-thumbs"] li')].map((li) => li.textContent)
    assert.deepEqual(labels, ['三視圖', '頭肩鎖臉'])
    assert.match(document.querySelector('[data-testid="fit-all"]').textContent, /一鍵貼合全鏡（鎖入第 1～3 格）/)
    const cards = document.querySelectorAll('[data-testid="shot-card"]')
    assert.ok(cards.length >= 2)
    assert.equal(document.querySelectorAll('[data-testid="auto-badge"]').length, 0)
    await click(h.dom, document.querySelector('[data-testid="fit-all"]'))
    assert.equal(document.querySelectorAll('[data-testid="auto-badge"]').length, cards.length * 2, '每鏡 2 張角色參考')
    assert.match(document.querySelector('[data-testid="fit-message"]').textContent, /已貼合 \d+ 鏡/)
    await click(h.dom, document.querySelector('[data-testid="fit-all"]'))
    assert.equal(document.querySelectorAll('[data-testid="auto-badge"]').length, cards.length * 2, '再按一次不堆疊')
  } finally { await h.cleanup() }
})

test('H3 頁面：+ 新增鏡頭無上限、可刪單鏡；腳本同步', async () => {
  const h = await harness(fetchStatus)
  try {
    await mountPage(h)
    await h.waitFor(() => document.querySelector('[data-testid="add-shot"]'), 'add shot')
    const before = document.querySelectorAll('[data-testid="shot-card"]').length
    for (let i = 0; i < 8; i++) await click(h.dom, document.querySelector('[data-testid="add-shot"]'))
    assert.equal(document.querySelectorAll('[data-testid="shot-card"]').length, before + 8, '不再卡死 4/5 鏡')
    assert.match(document.querySelector('#dc-script').value, /新鏡頭/)
    await click(h.dom, document.querySelector('[data-testid="remove-shot"]'))
    assert.equal(document.querySelectorAll('[data-testid="shot-card"]').length, before + 7)
  } finally { await h.cleanup() }
})

test('H3 頁面：腳本預填 4 參數；手動改過的欄位在重寫腳本後不被覆蓋', async () => {
  const h = await harness(fetchStatus)
  try {
    await mountPage(h)
    await h.waitFor(() => document.querySelector('#dc-script'), 'script')
    await setValue(h.dom, document.querySelector('#dc-script'), '特寫：少女的眼睛，鏡頭緩緩推近\n全景：俯拍城市夜景')
    const selects = () => [...document.querySelectorAll('[data-testid="shot-card"]')[0].querySelectorAll('.dc-caps select')]
    assert.equal(selects()[0].value, 'close_up')
    assert.equal(selects()[2].value, 'push_in')
    assert.equal(selects()[1].value, 'eye_level')
    await setValue(h.dom, selects()[0], 'wide', 'change')
    assert.equal(selects()[0].value, 'wide')
    await setValue(h.dom, document.querySelector('#dc-script'), '特寫：少女的眼睛，鏡頭緩緩推近，淚水滑落\n全景：俯拍城市夜景')
    assert.equal(selects()[0].value, 'wide', '手動欄位保留')
    assert.equal(selects()[2].value, 'push_in', '未手動的欄位仍依文字預填')
  } finally { await h.cleanup() }
})

test('H3 頁面：前置抽屜可折成單行摘要；底部列預設鎖定無字幕並有四種聲音模式', async () => {
  const h = await harness(fetchStatus)
  try {
    await mountPage(h)
    await h.waitFor(() => document.querySelector('[data-testid="prep-toggle"]'), 'prep')
    const body = document.querySelector('#dc-prep-body')
    assert.equal(body.hidden, false)
    await click(h.dom, document.querySelector('[data-testid="prep-toggle"]'))
    assert.equal(body.hidden, true)
    assert.match(document.querySelector('[data-testid="prep-summary"]').textContent, /腳本 \d+ 鏡/)
    const bar = document.querySelector('[data-testid="global-bar"]')
    assert.equal(bar.querySelector('[data-testid="no-subtitles"] input').checked, true)
    for (const label of ['配樂墊底', '音樂主導', '保留原聲', '靜音']) assert.ok(bar.textContent.includes(label), label)
    assert.ok(bar.querySelector('[data-testid="plan-shots"]') && bar.querySelector('[data-testid="assemble"]'))
    assert.equal(document.querySelector('[data-testid="bar-panel"]'), null, '播放器區預設收起')
    await click(h.dom, document.querySelector('[data-testid="bar-toggle"]'))
    assert.ok(document.querySelector('[data-testid="bar-panel"]'))
    assert.ok(!document.body.textContent.includes('指令碼'))
  } finally { await h.cleanup() }
})
