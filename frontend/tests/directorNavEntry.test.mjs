// W4181：導演台主入口——頂欄「導演台」（首頁旁第一位）、/director 快捷路由、記住最後一次專案。
import assert from 'node:assert/strict'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { JSDOM } from 'jsdom'
import { HOME_NAV, CREATION_NAV, RESOURCE_NAV, PERSONAL_NAV, DIRECTOR_NAV, resolveNavActive } from '../src/lib/siteNavigation.ts'
import { DEFAULT_DIRECTOR_PROJECT_ID, DIRECTOR_LAST_PROJECT_KEY, directorEntryTarget, readLastDirectorProjectId, rememberDirectorProjectId } from '../src/lib/directorEntry.ts'

const mem = (init = {}) => { const m = new Map(Object.entries(init)); return { getItem: (k) => (m.has(k) ? m.get(k) : null), setItem: (k, v) => m.set(k, String(v)), _m: m } }

test('導演台導覽項：路徑 /director，label 走 i18n，路徑與其他入口不重複', () => {
  assert.deepEqual(DIRECTOR_NAV, { key: 'director', path: '/director', label: 'nav.director' })
  const all = [HOME_NAV, DIRECTOR_NAV, ...CREATION_NAV, ...RESOURCE_NAV, ...PERSONAL_NAV]
  assert.equal(new Set(all.map((i) => i.path)).size, all.length)
})

test('active：/director 與各專案 director-console 都高亮導演台，其他漫剧頁仍是 drama', () => {
  assert.equal(resolveNavActive('/director'), 'director')
  assert.equal(resolveNavActive('/drama/projects/36/director-console'), 'director')
  assert.equal(resolveNavActive('/drama/projects/7/director-console/'), 'director')
  assert.equal(resolveNavActive('/drama/projects/36'), 'drama')
  assert.equal(resolveNavActive('/drama/projects/36/printfilm-studio'), 'drama')
  assert.equal(resolveNavActive('/directorx'), undefined)
})

test('readLastDirectorProjectId：無／壞值預設 36，正整數照用', () => {
  assert.equal(DEFAULT_DIRECTOR_PROJECT_ID, 36)
  assert.equal(DIRECTOR_LAST_PROJECT_KEY, 'pf_last_director_project_id')
  assert.equal(readLastDirectorProjectId(mem()), 36)
  assert.equal(readLastDirectorProjectId(mem({ pf_last_director_project_id: '12' })), 12)
  for (const bad of ['', 'abc', '0', '-3', '1.5', '../x', '12abc']) assert.equal(readLastDirectorProjectId(mem({ pf_last_director_project_id: bad })), 36, bad)
  assert.equal(readLastDirectorProjectId({ getItem() { throw new Error('denied') } }), 36)
})

test('directorEntryTarget：導向該專案導演台並保留整段 query', () => {
  assert.equal(directorEntryTarget(36, ''), '/drama/projects/36/director-console')
  assert.equal(directorEntryTarget(12, '?view=mv'), '/drama/projects/12/director-console?view=mv')
  assert.equal(directorEntryTarget(12, '?view=models&x=1'), '/drama/projects/12/director-console?view=models&x=1')
})

test('rememberDirectorProjectId：只記正整數', () => {
  const s = mem()
  rememberDirectorProjectId(s, '5'); assert.equal(s._m.get('pf_last_director_project_id'), '5')
  rememberDirectorProjectId(s, 'abc'); assert.equal(s._m.get('pf_last_director_project_id'), '5')
  rememberDirectorProjectId(s, undefined); assert.equal(s._m.get('pf_last_director_project_id'), '5')
})

const rootDir = fileURLToPath(new URL('..', import.meta.url))
async function harness(url) {
  const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost' + url })
  const prev = new Map()
  const install = (n, v) => { prev.set(n, Object.getOwnPropertyDescriptor(globalThis, n)); Object.defineProperty(globalThis, n, { configurable: true, writable: true, value: v }) }
  dom.window.matchMedia = (q) => ({ matches: true, media: q, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {} })
  for (const n of ['window', 'document', 'localStorage']) install(n, dom.window[n])
  install('IS_REACT_ACT_ENVIRONMENT', true)
  install('fetch', async () => new Response('{}', { status: 404 }))
  const { act, createElement } = await import('react')
  const { createRoot } = await import('react-dom/client')
  const { createServer } = await import('vite')
  const react = (await import('@vitejs/plugin-react')).default
  const server = await createServer({ configFile: false, root: rootDir, plugins: [react()], cacheDir: '.tmp/vite-nav-tests', server: { middlewareMode: true, hmr: false, ws: false, watch: null } })
  const root = createRoot(document.querySelector('#root'))
  const cleanup = async () => { await act(async () => root.unmount()); await server.close(); dom.window.close(); for (const [n, d] of prev) { if (d) Object.defineProperty(globalThis, n, d); else delete globalThis[n] } }
  return { dom, server, root, act, createElement, cleanup }
}

test('i18n：簡體 导演台、英文 Director（繁體由全站簡繁轉換呈現）', async () => {
  const zh = (await import('../src/i18n/locales/zh/shell.ts')).default ?? (await import('../src/i18n/locales/zh/shell.ts'))
  const en = (await import('../src/i18n/locales/en/shell.ts')).default ?? (await import('../src/i18n/locales/en/shell.ts'))
  const pick = (m) => (m.nav ?? m.shell?.nav ?? Object.values(m).find((v) => v && v.nav)?.nav)
  assert.equal(pick(zh).director, '导演台')
  assert.equal(pick(en).director, 'Director')
})

test('/director 路由元件：讀記住的專案並保留 query 導向導演台', async () => {
  const h = await harness('/director?view=mv')
  try {
    localStorage.setItem('pf_last_director_project_id', '12')
    const { DirectorEntryRedirect } = await h.server.ssrLoadModule('/src/pages/DirectorEntry.tsx')
    const { MemoryRouter, Routes, Route, useLocation } = await import('react-router-dom')
    const Where = () => { const l = useLocation(); return h.createElement('p', { id: 'where' }, l.pathname + l.search) }
    await h.act(async () => h.root.render(h.createElement(MemoryRouter, { initialEntries: ['/director?view=mv'] },
      h.createElement(Routes, null, h.createElement(Route, { path: '/director', element: h.createElement(DirectorEntryRedirect) }), h.createElement(Route, { path: '*', element: h.createElement(Where) })))))
    assert.equal(document.querySelector('#where').textContent, '/drama/projects/12/director-console?view=mv')
    localStorage.removeItem('pf_last_director_project_id')
    await h.act(async () => h.root.render(h.createElement(MemoryRouter, { key: 'second', initialEntries: ['/director'] },
      h.createElement(Routes, null, h.createElement(Route, { path: '/director', element: h.createElement(DirectorEntryRedirect) }), h.createElement(Route, { path: '*', element: h.createElement(Where) })))))
    assert.equal(document.querySelector('#where').textContent, '/drama/projects/36/director-console')
  } finally { await h.cleanup() }
})

test('SiteNav（本機 Solo）：頂欄「首頁」之後第一個就是「導演台」→ /director，導演台路徑下高亮', async () => {
  const h = await harness('/')
  try {
    const { default: SiteNav } = await h.server.ssrLoadModule('/src/components/layout/SiteNav.tsx')
    const { I18nProvider } = await h.server.ssrLoadModule('/src/i18n/index.ts')
    const { MemoryRouter } = await import('react-router-dom')
    const mount = (path) => h.act(async () => h.root.render(h.createElement(MemoryRouter, { key: path, initialEntries: [path] }, h.createElement(I18nProvider, null, h.createElement(SiteNav)))))
    await mount('/')
    const links = () => [...document.querySelectorAll('a.pf-topbar-link')].filter((a) => !a.classList.contains('pf-topbar-menu-link'))
    const first2 = links().slice(0, 2)
    assert.equal(first2[0].getAttribute('href'), '/')
    assert.equal(first2[1].getAttribute('href'), '/director')
    assert.match(first2[1].textContent, /导演[台臺]|導演[台臺]/)
    assert.notEqual(first2[1].getAttribute('aria-current'), 'page')
    await mount('/drama/projects/36/director-console?view=mv')
    const d = links().find((a) => a.getAttribute('href') === '/director')
    assert.equal(d.getAttribute('aria-current'), 'page')
    assert.ok(d.classList.contains('is-active'))
  } finally { await h.cleanup() }
})
