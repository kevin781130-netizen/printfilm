// W4183：去商用化外殼——頂欄只剩品牌＋AI 短劇／AI MV／模型自選設定＋語言切換；無微信群鈕、無計費輪詢；Solo 根路由直達導演台。
import assert from 'node:assert/strict'
import test from 'node:test'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { JSDOM } from 'jsdom'
import { LOCAL_NAV, resolveLocalNavActive } from '../src/lib/siteNavigation.ts'

const read = (rel) => readFileSync(new URL(rel, import.meta.url), 'utf8')

test('LOCAL_NAV：首頁＋三個本機入口、路徑固定、label 走 i18n', () => {
  assert.deepEqual(LOCAL_NAV, [
    { key: 'home', path: '/', label: 'nav.home' },
    { key: 'drama', path: '/director', label: 'nav.aiDrama' },
    { key: 'mv', path: '/director?view=mv', label: 'nav.aiMv' },
    { key: 'models', path: '/director?view=models', label: 'nav.modelSettings' },
  ])
})

test('resolveLocalNavActive：依 pathname＋view 高亮；非導演台頁不高亮', () => {
  const dc = '/drama/projects/36/director-console'
  assert.equal(resolveLocalNavActive('/director', ''), 'drama')
  assert.equal(resolveLocalNavActive(dc, ''), 'drama')
  assert.equal(resolveLocalNavActive(dc, '?view=drama'), 'drama')
  assert.equal(resolveLocalNavActive(dc, '?view=mv'), 'mv')
  assert.equal(resolveLocalNavActive(dc, '?view=models&x=1'), 'models')
  assert.equal(resolveLocalNavActive('/director', '?view=bogus'), 'drama')
  assert.equal(resolveLocalNavActive('/pricing', ''), undefined)
  assert.equal(resolveLocalNavActive('/', ''), 'home')
  assert.equal(resolveLocalNavActive('/', '?x=1'), 'home')
})

test('App.tsx：不再掛微信群浮動鈕與計費提醒輪詢元件', () => {
  const app = read('../src/App.tsx')
  assert.doesNotMatch(app, /WeChatGroupFab/)
  assert.doesNotMatch(app, /BillingAlertHost/)
})

const rootDir = fileURLToPath(new URL('..', import.meta.url))
async function harness() {
  const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost/' })
  const prev = new Map()
  const calls = []
  const install = (n, v) => { prev.set(n, Object.getOwnPropertyDescriptor(globalThis, n)); Object.defineProperty(globalThis, n, { configurable: true, writable: true, value: v }) }
  dom.window.matchMedia = (q) => ({ matches: true, media: q, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {} })
  for (const n of ['window', 'document', 'localStorage']) install(n, dom.window[n])
  install('IS_REACT_ACT_ENVIRONMENT', true)
  install('fetch', async (url) => { calls.push(String(url)); return new Response('{}', { status: 404 }) })
  const { act, createElement } = await import('react')
  const { createRoot } = await import('react-dom/client')
  const { createServer } = await import('vite')
  const react = (await import('@vitejs/plugin-react')).default
  const server = await createServer({ configFile: false, root: rootDir, plugins: [react()], cacheDir: '.tmp/vite-decomm-tests', server: { middlewareMode: true, hmr: false, ws: false, watch: null } })
  const root = createRoot(document.querySelector('#root'))
  const cleanup = async () => { await act(async () => root.unmount()); await server.close(); dom.window.close(); for (const [n, d] of prev) { if (d) Object.defineProperty(globalThis, n, d); else delete globalThis[n] } }
  return { dom, server, root, act, createElement, cleanup, calls }
}

test('SiteNav：只有首頁＋三個本機入口＋語言切換，沒有定價／漫劇／畫布／創作鈕／帳號選單／說明；不打 /api/me', async () => {
  const h = await harness()
  try {
    const { default: SiteNav } = await h.server.ssrLoadModule('/src/components/layout/SiteNav.tsx')
    const { I18nProvider } = await h.server.ssrLoadModule('/src/i18n/index.ts')
    const { MemoryRouter } = await import('react-router-dom')
    const mount = (path) => h.act(async () => h.root.render(h.createElement(MemoryRouter, { key: path, initialEntries: [path] }, h.createElement(I18nProvider, null, h.createElement(SiteNav)))))
    await mount('/drama/projects/36/director-console?view=mv')
    const links = [...document.querySelectorAll('nav.pf-topbar-links a')]
    assert.deepEqual(links.map((a) => a.getAttribute('href')), ['/', '/director', '/director?view=mv', '/director?view=models'])
    assert.deepEqual(links.map((a) => a.getAttribute('aria-current')), [null, null, 'page', null])
    assert.match(links[0].textContent, /首[页頁]/)
    assert.match(links[1].textContent, /AI 短[剧劇]/)
    assert.equal(links[2].textContent.trim(), 'AI MV')
    assert.match(links[3].textContent, /模型自选设定|模型自選設定/)
    assert.equal(document.querySelector('.pf-topbar-create'), null)
    assert.equal(document.querySelector('.pf-topbar-help'), null)
    assert.equal(document.querySelector('.pf-topbar-language') !== null, true)
    const text = document.querySelector('header').textContent
    for (const bad of ['定价', '定價', '漫剧', '漫劇', '自由画布', '自由畫布', '短视频', '短影片', '代码生', '程式碼', '开始创作', '開始創作']) assert.ok(!text.includes(bad), bad)
    assert.equal(document.querySelector('header [aria-haspopup="menu"]'), null, '無帳號選單')
    await h.act(async () => { await new Promise((r) => setTimeout(r, 50)) })
    assert.deepEqual(h.calls.filter((u) => /\/api\/(me|auth|billing|marketplace)/.test(u)), [], '頂欄不再發任何商業／帳號請求')
  } finally { await h.cleanup() }
})

test('根路由 /（Solo）顯示本機首頁：5 張模式卡連到真實路由、零商用雜訊、不發 billing／me 請求', async () => {
  const h = await harness()
  try {
    const { default: App } = await h.server.ssrLoadModule('/src/App.tsx')
    const { I18nProvider } = await h.server.ssrLoadModule('/src/i18n/index.ts')
    localStorage.setItem('token', 'x')
    await h.act(async () => h.root.render(h.createElement(I18nProvider, null, h.createElement(App))))
    await h.act(async () => { await new Promise((r) => setTimeout(r, 300)) })
    assert.equal(window.location.pathname, '/')
    const home = document.querySelector('[data-testid="local-home"]')
    assert.ok(home, '本機首頁存在')
    const cards = [...home.querySelectorAll('[data-testid="mode-card"]')]
    assert.deepEqual(cards.map((a) => a.getAttribute('href')), ['/director', '/canvas', '/studio', '/drama', '/code-video'])
    assert.equal(cards[0].getAttribute('data-primary'), 'true')
    const quick = [...home.querySelectorAll('[data-testid="director-quick"]')].map((a) => a.getAttribute('href'))
    assert.deepEqual(quick, ['/director', '/director?view=mv', '/director?view=models'])
    const text = home.textContent
    for (const k of ['AI 短[剧劇]・AI MV', '节点式|節點式', '快速生成单条短视频|快速生成單條短影片', '多集漫[剧劇]', 'Remotion']) assert.match(text, new RegExp(k), k)
    for (const bad of ['定价', '定價', '市集', '市场', '套餐', '方案', '微信', '客服', '客服', '开始创作', '開始創作']) assert.ok(!document.body.textContent.includes(bad), bad)
    assert.equal(document.querySelector('.pf-shell-footer'), null)
    assert.equal(document.querySelector('.pf-wx-fab-root'), null)
    assert.deepEqual(h.calls.filter((u) => /\/api\/(me|billing|marketplace)/.test(u)), [])
    const top = [...document.querySelectorAll('nav.pf-topbar-links a')]
    assert.equal(top[0].getAttribute('href'), '/')
    assert.equal(top[0].getAttribute('aria-current'), 'page')
  } finally { await h.cleanup() }
})

test('非 Solo 時 HomeOrDirector 仍顯示原首頁', () => {
  const src = read('../src/pages/DirectorEntry.tsx')
  assert.match(src, /isLocalSoloMode\(\)\s*\?\s*<LocalHomePage/)
  assert.match(src, /:\s*home/)
})
