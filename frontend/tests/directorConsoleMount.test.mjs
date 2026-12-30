import assert from 'node:assert/strict'
import { readFileSync, readdirSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import test from 'node:test'
import { JSDOM } from 'jsdom'
import { createServer } from 'vite'
import react from '@vitejs/plugin-react'
import { act, createElement } from 'react'
import { createRoot } from 'react-dom/client'

const rootDir = fileURLToPath(new URL('..', import.meta.url))
const read = (rel) => readFileSync(new URL(rel, import.meta.url), 'utf8')

// ---- 原始碼層級斷言（仿 legal-documents.test.mjs 的 regex 模式） ----

test('App.tsx 掛載導演台路由', () => {
  const app = read('../src/App.tsx')
  assert.match(app, /import\s+DirectorConsolePage\s+from\s+['"]\.\/features\/director-console\/DirectorConsolePage['"]/)
  assert.match(app, /path="\/drama\/projects\/:projectId\/director-console"/)
})

test('導演台頁面標「未存檔」、編輯設 dirty，且切專案有重置、回填有 dirty 守衛', () => {
  const page = read('../src/features/director-console/DirectorConsolePage.tsx')
  assert.match(page, /未存檔/)
  // editScript / editShots 都設 dirty（dirty 永不設的突變會打紅）。
  assert.match(page, /const editScript = \(raw: string\) => \{\s*dirtyRef\.current = true\s*setDirty\(true\)/)
  assert.match(page, /const editShots = \(next: DirectorShot\[\]\) => \{\s*dirtyRef\.current = true\s*setDirty\(true\)/)
  // 切專案重置 effect：依 projectId 依賴並清 backendLoaded/backendError/dirty/shots/script＋W4131 成果鏡頭狀態。
  assert.match(
    page,
    /useEffect\(\(\) => \{\s*dirtyRef\.current = false\s*setBackendLoaded\(false\)\s*setBackendError\(false\)\s*setDirty\(false\)\s*shotLoadRef\.current = 'pending'\s*dirStatusRef\.current = null\s*setStatusShots\(false\)\s*setScript\(SAMPLE_SCRIPT\)\s*setShots\(prefillShotParams\(parseDirectorScript\(SAMPLE_SCRIPT\)\)\)\s*\}, \[projectId\]\)/,
  )
  // 後端回填前檢查 dirtyRef（載入覆蓋 dirty 的突變會打紅）；production 無鏡頭時改走成果鏡頭 fallback。
  assert.match(page, /if \(controller\.signal\.aborted \|\| dirtyRef\.current\) return\s*if \(!backendShots\.length\) \{\s*shotLoadRef\.current = 'empty'/)
})

test('導演台全目錄沒有任何存檔呼叫', () => {
  const dir = new URL('../src/features/director-console/', import.meta.url)
  const files = readdirSync(dir).filter((name) => /\.(tsx?|css)$/.test(name))
  assert.ok(files.length > 0)
  for (const name of files) {
    const source = readFileSync(new URL(name, dir), 'utf8')
    assert.doesNotMatch(source, /method:\s*['"`](POST|PUT|PATCH|DELETE)['"`]/, `${name} 不得有寫入呼叫`)
    assert.doesNotMatch(source, /updateShotDirector|saveDirectorShots|saveScript/, `${name} 不得有存檔呼叫`)
  }
})

// ---- 渲染行為：切專案重置與 dirty 回填守衛 ----

const makeShot = (shot_id, order, title) => ({
  shot_id, order, title, prompt: `prompt-${shot_id}`, duration: 5, camera: 'static', revision: 1,
  stale: false, stale_reason: '', asset_ids: [], asset_revisions: {}, previs: null, video_task: null, video: null,
})
const makeView = (shots) => ({
  document_version: 1,
  status: {
    in_flight_shots: [], qc_failed_shots: [], failed_shots: [], unconfirmed_assets: [], stale_shots: [],
    needs_previs: [], needs_video: [], completed_shots: [], qc_passed_shots: [], qc_pending_shots: [],
    complete: false, qc_complete: false,
  },
  assets: {},
  shots: Object.fromEntries(shots.map((shot) => [shot.shot_id, shot])),
})

async function renderPage({ fetchImpl, initialPath }) {
  const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost' })
  const previous = new Map()
  const install = (name, value) => {
    previous.set(name, Object.getOwnPropertyDescriptor(globalThis, name))
    Object.defineProperty(globalThis, name, { configurable: true, writable: true, value })
  }
  dom.window.matchMedia = (query) => ({ matches: false, media: query, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {} })
  for (const name of ['window', 'document', 'localStorage']) install(name, dom.window[name])
  install('IS_REACT_ACT_ENVIRONMENT', true)
  install('fetch', fetchImpl)
  let server
  let root
  let router
  try {
    server = await createServer({
      configFile: false,
      root: rootDir,
      plugins: [react()],
      cacheDir: '.tmp/vite-director-console-mount-tests',
      server: { middlewareMode: true, hmr: false, ws: false, watch: null },
    })
    const { default: DirectorConsolePage } = await server.ssrLoadModule('/src/features/director-console/DirectorConsolePage.tsx')
    const { I18nProvider } = await server.ssrLoadModule('/src/i18n/index.ts')
    const { MemoryRouter, Routes, Route, useNavigate } = await import('react-router-dom')
    const nav = {}
    const Probe = () => { nav.go = useNavigate(); return null }
    root = createRoot(document.querySelector('#root'))
    await act(async () => {
      root.render(createElement(
        MemoryRouter,
        { initialEntries: [initialPath] },
        createElement(I18nProvider, null,
          createElement(Probe),
          createElement(Routes, null,
            createElement(Route, { path: '/drama/projects/:projectId/director-console', element: createElement(DirectorConsolePage) }),
          ),
        ),
      ))
    })
    router = { navigate: (to) => nav.go(to) }
    const waitFor = async (predicate, label) => {
      const deadline = Date.now() + 5000
      while (Date.now() < deadline) {
        if (predicate()) return
        await act(async () => { await new Promise((resolve) => setTimeout(resolve, 25)) })
      }
      throw new Error(`timeout waiting for ${label}`)
    }
    const text = () => document.body.textContent ?? ''
    return { dom, server, root, router, waitFor, text, previous }
  } catch (error) {
    await server?.close()
    dom.window.close()
    for (const [name, descriptor] of previous) {
      if (descriptor) Object.defineProperty(globalThis, name, descriptor)
      else delete globalThis[name]
    }
    throw error
  }
}

async function cleanup(h) {
  if (h.root) await act(async () => h.root.unmount())
  await h.server?.close()
  h.dom.window.close()
  for (const [name, descriptor] of h.previous) {
    if (descriptor) Object.defineProperty(globalThis, name, descriptor)
    else delete globalThis[name]
  }
}

test('切換專案後重置：新專案空回傳不殘留舊專案後端鏡頭', async () => {
  const fetchImpl = async (url) => {
    const pid = Number(/\/projects\/(\d+)\/production\/status/.exec(String(url))?.[1])
    if (pid === 42) return Response.json(makeView([makeShot('a', 1, '後端鏡頭甲')]))
    return Response.json(makeView([]))
  }
  const h = await renderPage({ fetchImpl, initialPath: '/drama/projects/42/director-console' })
  try {
    // W4217：production 舊路由僅當進階展開時才打——先展開進階再等後端鏡頭（切换重置意圖不變）。
    await h.waitFor(() => Boolean(document.querySelector('[data-testid="advanced-toggle"]')), 'advanced toggle')
    await act(async () => document.querySelector('[data-testid="advanced-toggle"]').click())
    await h.waitFor(() => h.text().includes('後端鏡頭甲'), 'project 42 backend shot')
    assert.match(h.text(), /後端鏡頭/)
    await act(async () => { await h.router.navigate('/drama/projects/43/director-console') })
    await h.waitFor(() => h.text().includes('開場：台北夜空'), 'sample script after switch')
    assert.doesNotMatch(h.text(), /後端鏡頭甲/)
    assert.doesNotMatch(h.text(), /已載入後端 production 鏡頭/)
  } finally {
    await cleanup(h)
  }
})

test('後端載入回填前若已編輯（dirty），不覆蓋使用者內容', async () => {
  let resolveFetch
  const pending = new Promise((resolve) => { resolveFetch = resolve })
  const fetchImpl = async () => Response.json(await pending)
  const h = await renderPage({ fetchImpl, initialPath: '/drama/projects/44/director-console' })
  try {
    await h.waitFor(() => Boolean(document.querySelector('#dc-script')), 'script textarea')
    // 先編輯：進分鏡步並切換一鏡勾選（editShots → dirty）。
    // 四分頁重設計：分鏡就在步驟 1（預設分頁），不需再按下一步。
    // W4144 單頁三區：分鏡主舞台常駐，勾選框在每張分鏡卡上。
    await h.waitFor(() => Boolean(document.querySelector('[data-testid="shot-card"] input[type=checkbox]')), 'shot card checkbox')
    await act(async () => document.querySelector('[data-testid="shot-card"] input[type=checkbox]').click())
    await h.waitFor(() => h.text().includes('未存檔'), 'dirty marker')
    // 後端此時才回傳：dirty 守衛應擋下回填。
    await act(async () => {
      resolveFetch(makeView([makeShot('b', 1, '後端鏡頭乙')]))
      await new Promise((resolve) => setTimeout(resolve, 50))
    })
    assert.doesNotMatch(h.text(), /後端鏡頭乙/)
    assert.match(h.text(), /開場：台北夜空|開場：臺北夜空/)
  } finally {
    await cleanup(h)
  }
})
