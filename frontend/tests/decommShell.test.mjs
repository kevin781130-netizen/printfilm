// W4183／W4187：去商用化外殼——頂欄只剩品牌＋首頁＋語言切換（AI 短劇／AI MV／模型自選設定只留在導演台頁首）；無微信群鈕、無計費輪詢。
import assert from 'node:assert/strict'
import test from 'node:test'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { JSDOM } from 'jsdom'
import { LOCAL_NAV, resolveLocalNavActive } from '../src/lib/siteNavigation.ts'

const read = (rel) => readFileSync(new URL(rel, import.meta.url), 'utf8')

test('LOCAL_NAV：頂欄只剩首頁一個入口，label 走 i18n', () => {
  assert.deepEqual(LOCAL_NAV, [{ key: 'home', path: '/', label: 'nav.home' }])
})

test('resolveLocalNavActive：只有 / 高亮首頁，其他頁（含導演台）都不高亮', () => {
  assert.equal(resolveLocalNavActive('/', ''), 'home')
  assert.equal(resolveLocalNavActive('/', '?x=1'), 'home')
  for (const p of ['/director', '/drama/projects/36/director-console', '/canvas', '/studio', '/drama', '/code-video', '/pricing']) assert.equal(resolveLocalNavActive(p, '?view=mv'), undefined, p)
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

const DUP = [/AI 短[剧劇]/, /AI MV/, /模型自[选選][设設]定/, /模型[设設]定/, /[导導][演]台|[导導]演臺/]

test('SiteNav：只有品牌＋首頁＋語言切換，絕不重複放 AI 短劇／AI MV／模型自選設定；無漢堡選單；不打 /api/me', async () => {
  const h = await harness()
  try {
    const { default: SiteNav } = await h.server.ssrLoadModule('/src/components/layout/SiteNav.tsx')
    const { I18nProvider } = await h.server.ssrLoadModule('/src/i18n/index.ts')
    const { MemoryRouter } = await import('react-router-dom')
    const mount = (path) => h.act(async () => h.root.render(h.createElement(MemoryRouter, { key: path, initialEntries: [path] }, h.createElement(I18nProvider, null, h.createElement(SiteNav)))))
    for (const path of ['/drama/projects/36/director-console?view=mv', '/canvas']) {
      await mount(path)
      const links = [...document.querySelectorAll('header a')]
      const nav = [...document.querySelectorAll('nav.pf-topbar-links a')]
      assert.deepEqual(nav.map((a) => a.getAttribute('href')), ['/'], path)
      assert.match(nav[0].textContent, /首[页頁]/)
      assert.equal(nav[0].getAttribute('aria-current'), null, path)
      assert.ok(links.every((a) => a.getAttribute('href') === '/'), '頂欄所有連結（含品牌）都只回首頁')
      const text = document.querySelector('header').textContent
      for (const re of DUP) assert.doesNotMatch(text, re, String(re))
      for (const bad of ['定价', '定價', '漫剧', '漫劇', '自由画布', '自由畫布', '短视频', '短影片', '代码生', '程式碼', '开始创作', '開始創作']) assert.ok(!text.includes(bad), bad)
      assert.equal(document.querySelector('.pf-topbar-language') !== null, true)
      assert.equal(document.querySelector('.pf-topbar-menu-toggle'), null, '只剩一個入口，不需要漢堡選單')
      assert.equal(document.querySelector('header [aria-haspopup="menu"]'), null, '無帳號選單')
    }
    await mount('/')
    assert.equal(document.querySelector('nav.pf-topbar-links a').getAttribute('aria-current'), 'page')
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
    assert.equal(home.querySelectorAll('[data-primary="true"]').length, 1)
    const hrefs = [...document.querySelectorAll('a[href]')].map((a) => a.getAttribute('href'))
    for (const p of ['/director', '/canvas', '/studio', '/drama', '/code-video']) assert.equal(hrefs.filter((x) => x === p).length, 1, `${p} 全頁只出現一次`)
    assert.equal(hrefs.filter((x) => x.startsWith('/director')).length, 1, '不再有導演台次級膠囊')
    assert.equal(home.querySelector('[data-testid="director-quick"]'), null)
    assert.equal(home.querySelectorAll('.lh-bento .lh-side [data-testid="mode-card"]').length, 4, '右側 2×2 四張次卡')
    assert.match(home.querySelector('[data-primary="true"]').textContent, /MAIN WORKSPACE · MiniMax-H3/)
    const text = home.textContent
    for (const k of ['AI 短[剧劇]、AI MV', '节点式|節點式', '单条短片快速生成|單條短片快速生成', '多集分[镜鏡]', 'Remotion']) assert.match(text, new RegExp(k), k)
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
