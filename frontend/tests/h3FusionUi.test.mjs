// W4144 H3 融合版單頁三區導演台：jsdom 實際渲染與互動（素材條 9/3/3/12 鎖、一鍵貼合、新增鏡頭、預填不覆蓋手動、底部無字幕預設）。
import assert from 'node:assert/strict'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { JSDOM } from 'jsdom'

// react／react-dom／vite 必須在 JSDOM 全域安裝「之後」才動態載入，否則 textarea onChange 不會觸發（見 directorConsoleGateTimeline 測試開頭說明）。
let act, createElement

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
  ;({ act, createElement } = await import('react'))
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

// W4151：單鏡素材條改為「圖片／音訊／影片」三排直選 +（無浮層），9/3/3/12 鎖與本機選檔的互動測試移到 tests/directorV4.test.mjs。

const statusBody = { generated: [], assembled_url: null, assembled_stale: false, character_refs: ['/static/g/char_sheet.png', '/static/g/char_head.png'] }
const fetchStatus = async (url, init) => String(url).includes('/director-workflow/upload/') ? Response.json({ url: '/static/' + init.body.get('file').name }) : String(url).includes('/api/director-workflow/status/') ? Response.json(statusBody) : new Response('{}', { status: 404 })

async function mountPage(h) {
  const { default: Page } = await h.server.ssrLoadModule('/src/features/director-console/DirectorConsolePage.tsx')
  const { I18nProvider } = await h.server.ssrLoadModule('/src/i18n/index.ts')
  const { MemoryRouter, Routes, Route } = await import('react-router-dom')
  await act(async () => h.root.render(createElement(MemoryRouter, { initialEntries: ['/drama/projects/35/director-console'] },
    createElement(I18nProvider, null, createElement(Routes, null, createElement(Route, { path: '/drama/projects/:projectId/director-console', element: createElement(Page) }))))))
}

test('V2 頁面：角色 1 取後端頭肩＋三視圖；一鍵貼合每鏡 2 張，重按不堆疊', async () => {
  const h = await harness(fetchStatus)
  try {
    await mountPage(h)
    await h.waitFor(() => document.querySelectorAll('[data-testid="cast-card"] img').length === 2, 'cast refs')
    const card = document.querySelector('[data-testid="cast-card"]')
    assert.deepEqual([...card.querySelectorAll('.dc-cast-slot span')].map((x) => x.textContent), ['頭肩', '三視圖'])
    assert.match(document.querySelector('[data-testid="fit-all"]').textContent, /一鍵貼合全鏡/)
    const cards = document.querySelectorAll('[data-testid="shot-card"]')
    await click(h.dom, document.querySelector('[data-testid="fit-all"]'))
    assert.equal(document.querySelectorAll('[data-testid="auto-badge"]').length, cards.length * 2)
    assert.match(document.querySelector('[data-testid="fit-message"]').textContent, /已貼合 \d+ 鏡/)
    await click(h.dom, document.querySelector('[data-testid="fit-all"]'))
    assert.equal(document.querySelectorAll('[data-testid="auto-badge"]').length, cards.length * 2, '再按一次不堆疊')
  } finally { await h.cleanup() }
})

test('V2 頁面：最多 3 位角色共 6 張，依勾選貼合（2／4／6）', async () => {
  const h = await harness(fetchStatus)
  try {
    await mountPage(h)
    await h.waitFor(() => document.querySelectorAll('[data-testid="cast-card"] img').length === 2, 'cast refs')
    const cards = document.querySelectorAll('[data-testid="shot-card"]').length
    for (let n = 2; n <= 3; n++) {
      await click(h.dom, document.querySelector('[data-testid="add-cast"]'))
      const card = document.querySelectorAll('[data-testid="cast-card"]')[n - 1]
      const inputs = card.querySelectorAll('.dc-cast-slot input')
      for (const [index, type] of ["head", "sheet"].entries()) {
        const file = new File(["image"], `c${n}_${type}.png`, { type: "image/png" })
        Object.defineProperty(inputs[index], "files", { value: [file] })
        await act(async () => inputs[index].dispatchEvent(new h.dom.window.Event("change", { bubbles: true })))
      }
    }
    assert.equal(document.querySelectorAll('[data-testid="cast-card"]').length, 3)
    assert.equal(document.querySelector('[data-testid="add-cast"]'), null, '最多 3 位')
    await click(h.dom, document.querySelector('[data-testid="fit-all"]'))
    assert.equal(document.querySelectorAll('[data-testid="auto-badge"]').length, cards * 6)
    // 取消勾選角色 2 → 4 張
    await click(h.dom, document.querySelectorAll('[data-testid="cast-card"] input[type=checkbox]')[1])
    await click(h.dom, document.querySelector('[data-testid="fit-all"]'))
    assert.equal(document.querySelectorAll('[data-testid="auto-badge"]').length, cards * 4)
  } finally { await h.cleanup() }
})

test('V2 頁面：後端只有「既有成果鏡 N」空殼時自動綁上 5 鏡示範腳本與預填參數；空鏡不貼角色圖', async () => {
  const placeholder = { ...statusBody, generated: [1, 2, 3, 4, 5], shots: [1, 2, 3, 4, 5].map((n) => ({ shot_no: n, url: `/static/g/shot_00${n}.mp4` })) }
  const h = await harness(async (url) => String(url).includes('/api/director-workflow/status/') ? Response.json(placeholder) : new Response('{}', { status: 404 }))
  try {
    await mountPage(h)
    await h.waitFor(() => document.querySelectorAll('[data-testid="shot-card"]').length === 5, '5 shot cards')
    await h.waitFor(() => document.querySelector('[data-testid="shot-card"] .dc-card-text').value.includes('便利店'), 'demo bound')
    const texts = [...document.querySelectorAll('[data-testid="shot-card"] .dc-card-text')].map((t) => t.value)
    assert.ok(texts.every((t) => t.length > 15 && !t.includes('既有成果鏡')))
    assert.equal(document.querySelector('#dc-script').value.split('\n').length, 5)
    const sel = (i) => [...document.querySelectorAll('[data-testid="shot-card"]')[i].querySelectorAll('.dc-caps select')].map((x) => x.value)
    assert.deepEqual(sel(0).slice(0, 3), ['wide', 'eye_level', 'static'])
    assert.deepEqual(sel(1).slice(0, 3), ['medium_close', 'eye_level', 'push_in'])
    assert.equal(sel(4)[2], 'pull_out')
    assert.equal(document.querySelectorAll('[data-testid="shot-card"] video').length >= 5, true, '成果影片仍綁在對應鏡')
    await click(h.dom, document.querySelector('[data-testid="fit-all"]'))
    assert.equal(document.querySelectorAll('[data-testid="auto-badge"]').length, 4 * 2, '鏡 1 是空鏡，只貼其餘 4 鏡')
    // 自動拆鏡按鈕：改一行腳本後綁回對應卡
    const ta = document.querySelector('#dc-script')
    await setValue(h.dom, ta, ta.value.replace('小雨低頭整理關東煮', '小雨低頭整理雜誌'))
    await click(h.dom, document.querySelector('[data-testid="auto-split"]'))
    assert.ok(document.querySelectorAll('[data-testid="shot-card"] .dc-card-text')[2].value.includes('雜誌'))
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

test('H3 頁面：前置抽屜可折成單行摘要；底部列預設鎖定無字幕且無打架聲音按鈕', async () => {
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
    assert.equal(bar.querySelector('[data-testid="no-subtitles"] button').getAttribute('aria-pressed') === 'true', true)
    // W4155 V5：底部只留 字幕二選一＋全片配樂＋確認進度＋組裝／預覽，不再有打架的聲音模式。
    for (const label of ['配樂墊底', '音樂主導', '保留原聲', '靜音', '旁白音色', '音檔／乾跑']) assert.ok(!bar.textContent.includes(label), label)
    assert.ok(bar.querySelector('[data-testid="bgm-pick"]') && bar.querySelector('[data-testid="assemble"]'))
    assert.equal(bar.querySelector('[data-testid="plan-shots"]'), null, '乾跑移到進階')
    assert.equal(document.querySelector('[data-testid="bar-panel"]'), null, '播放器區預設收起')
    await click(h.dom, document.querySelector('[data-testid="bar-toggle"]'))
    assert.ok(document.querySelector('[data-testid="bar-panel"]'))
    assert.ok(!document.body.textContent.includes('指令碼'))
  } finally { await h.cleanup() }
})
