// W4170 導演台 V9：角色三視圖生成（GPU 確認→generate-character→自動填入角色 1/2/3 鎖臉槽）、鏡卡只留 3 枚鏡位下拉。
import assert from 'node:assert/strict'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { JSDOM } from 'jsdom'
import { answerGpuConfirm } from './helpers/gpuConfirm.mjs'
import { applyGeneratedCharacter, parseGeneratedCharacter } from '../src/lib/directorV9.ts'

test('parseGeneratedCharacter：只收 /static、角色槽 1～3', () => {
  assert.deepEqual(parseGeneratedCharacter({ role_slot: 2, name: '阿哲', head_url: '/static/h.png', sheet_url: '/static/s.png' }), { roleSlot: 2, name: '阿哲', head: '/static/h.png', sheet: '/static/s.png' })
  assert.equal(parseGeneratedCharacter({ role_slot: 4, head_url: '/static/h.png' }), null)
  assert.equal(parseGeneratedCharacter({ role_slot: 1, head_url: 'http://x/h.png' }), null)
  assert.equal(parseGeneratedCharacter(null), null)
})

test('applyGeneratedCharacter：只有角色 1 時填角色 2 會自動展開並啟用，其他角色不動', () => {
  const cur = [{ id: 'cast-1', name: '角色 1', head: '/static/a.png', sheet: '', enabled: true, voice: '四川男聲' }]
  const out = applyGeneratedCharacter(cur, { roleSlot: 2, name: '阿哲', head: '/static/h.png', sheet: '/static/s.png' })
  assert.equal(out.length, 2)
  assert.deepEqual(out[0], cur[0])
  assert.deepEqual([out[1].id, out[1].name, out[1].head, out[1].sheet, out[1].enabled], ['cast-2', '阿哲', '/static/h.png', '/static/s.png', true])
  const empty = applyGeneratedCharacter([], { roleSlot: 3, name: '', head: '/static/h.png', sheet: '' })
  assert.deepEqual(empty.map((c) => c.id), ['cast-1', 'cast-2', 'cast-3'])
  assert.equal(empty[2].name, '角色 3', '沒給名字維持預設')
  const off = applyGeneratedCharacter([{ id: 'cast-1', name: '角色 1', head: '', sheet: '', enabled: false, voice: '北京男聲' }], { roleSlot: 1, name: '小雨', head: '/static/h.png', sheet: '/static/s.png' })
  assert.deepEqual([off[0].enabled, off[0].voice, off[0].name], [true, '北京男聲', '小雨'], '保留聲線、重新啟用')
})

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
  const server = await createServer({ configFile: false, root: rootDir, plugins: [react()], cacheDir: '.tmp/vite-v9-tests', server: { middlewareMode: true, hmr: false, ws: false, watch: null } })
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

async function mountPage(h, view = 'drama') {
  const { default: Page } = await h.server.ssrLoadModule('/src/features/director-console/DirectorConsolePage.tsx')
  const { I18nProvider } = await h.server.ssrLoadModule('/src/i18n/index.ts')
  const { MemoryRouter, Routes, Route } = await import('react-router-dom')
  await act(async () => h.root.render(createElement(MemoryRouter, { initialEntries: [`/drama/projects/35/director-console?view=${view}`] },
    createElement(I18nProvider, null, createElement(Routes, null, createElement(Route, { path: '/drama/projects/:projectId/director-console', element: createElement(Page) }))))))
  await act(async () => { await new Promise((r) => setTimeout(r, 120)) })
}
const setValue = (dom, el, value, type = 'input') => act(async () => {
  const proto = el.tagName === 'TEXTAREA' ? dom.window.HTMLTextAreaElement.prototype : el.tagName === 'SELECT' ? dom.window.HTMLSelectElement.prototype : dom.window.HTMLInputElement.prototype
  Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, value)
  el.dispatchEvent(new dom.window.Event(type, { bubbles: true }))
})


const statusBody = { generated: [1, 2], assembled_url: null, assembled_stale: false, character_refs: ['/static/g/head.png'], shots: [] }
const status = (extra) => async (url, init) => {
  if (String(url).includes('/director-workflow/status/')) return Response.json(statusBody)
  return extra ? extra(String(url), init) : new Response('{}', { status: 404 })
}
const wait = (ms = 100) => act(async () => { await new Promise((r) => setTimeout(r, ms)) })
const unprocessable = () => new Response(JSON.stringify({ detail: 'extra' }), { status: 422, headers: { 'Content-Type': 'application/json' } })

test('V9 生成角色三視圖：預設收合、GPU 確認後送 generate-character，回填角色 2 頭肩＋三視圖', async () => {
  const calls = []
  const h = await harness(status((url, init) => {
    if (url.includes('/generate-character/35')) { calls.push(JSON.parse(init.body)); return Response.json({ role_slot: 2, name: '阿哲', head_url: '/static/generated/director/p35/c2_head.png', sheet_url: '/static/generated/director/p35/c2_sheet.png' }) }
    return new Response('{}', { status: 404 })
  }))
  try {
    let asked = 0
    answerGpuConfirm(h.dom, () => { asked += 1; return asked > 1 })
    await mountPage(h)
    const box = document.querySelector('[data-testid="chargen"]')
    assert.ok(box && box.tagName === 'DETAILS' && !box.open, '預設收合')
    assert.match(box.querySelector('summary').textContent, /生成角色三視圖/)
    assert.match(box.textContent, /2304×1536.*1024×1024.*6 steps/)
    await setValue(h.dom, box.querySelector('[data-testid="chargen-slot"]'), '2', 'change')
    await setValue(h.dom, box.querySelector('[data-testid="chargen-name"]'), '阿哲')
    await setValue(h.dom, box.querySelector('[data-testid="chargen-desc"]'), '短髮、深藍外套、三十歲')
    const go = box.querySelector('[data-testid="chargen-go"]')
    assert.match(go.textContent, /使用 GPU/)
    await click(h.dom, go)
    await wait()
    assert.equal(calls.length, 0, '取消確認就不送')
    await click(h.dom, go)
    await wait()
    assert.deepEqual(calls, [{ role_slot: 2, name: '阿哲', description: '短髮、深藍外套、三十歲', confirm_gpu: true }])
    const cards = [...document.querySelectorAll('[data-testid="cast-card"]')]
    assert.equal(cards.length, 2, '自動展開角色 2')
    const imgs = [...cards[1].querySelectorAll('img')].map((i) => i.getAttribute('src'))
    assert.deepEqual(imgs, ['/static/generated/director/p35/c2_head.png', '/static/generated/director/p35/c2_sheet.png'])
    assert.match(cards[1].textContent, /阿哲/)
    assert.match(box.querySelector('[data-testid="chargen-note"]').textContent, /已填入角色 2/)
  } finally { await h.cleanup() }
})

test('V9 生成失敗：顯示提示、不動角色卡；沒填描述按鈕停用', async () => {
  const h = await harness(status((url) => url.includes('/generate-character/') ? new Response('{"detail":"boom"}', { status: 503 }) : new Response('{}', { status: 404 })))
  try {
    answerGpuConfirm(h.dom, () => true)
    await mountPage(h)
    const box = document.querySelector('[data-testid="chargen"]')
    const before = document.querySelectorAll('[data-testid="cast-card"]').length
    assert.equal(box.querySelector('[data-testid="chargen-go"]').disabled, true)
    await setValue(h.dom, box.querySelector('[data-testid="chargen-desc"]'), '長髮')
    await click(h.dom, box.querySelector('[data-testid="chargen-go"]'))
    await wait()
    assert.match(box.querySelector('[data-testid="chargen-note"]').textContent, /失敗/)
    assert.equal(document.querySelectorAll('[data-testid="cast-card"]').length, before)
  } finally { await h.cleanup() }
})

test('V9 鏡卡：只剩鏡頭大小／機位角度／運鏡 3 枚下拉，沒有所屬節拍', async () => {
  const h = await harness(status())
  try {
    await mountPage(h)
    for (const card of document.querySelectorAll('[data-testid="shot-card"]')) {
      const caps = card.querySelector('.dc-caps')
      assert.equal(caps.querySelectorAll('select').length, 3)
      assert.deepEqual([...caps.querySelectorAll('label > span')].map((s) => s.textContent), ['鏡頭大小', '機位角度', '運鏡'])
      assert.ok(!card.textContent.includes('所屬節拍'))
    }
  } finally { await h.cleanup() }
})

test('V9 後端回 200 但格式不對（非 /static）：視為失敗、不動角色卡', async () => {
  const h = await harness(status((url) => url.includes('/generate-character/') ? Response.json({ role_slot: 1, head_url: 'http://evil/x.png' }) : new Response('{}', { status: 404 })))
  try {
    answerGpuConfirm(h.dom, () => true)
    await mountPage(h)
    const box = document.querySelector('[data-testid="chargen"]')
    const before = [...document.querySelectorAll('[data-testid="cast-card"] img')].length
    await setValue(h.dom, box.querySelector('[data-testid="chargen-desc"]'), '長髮')
    await click(h.dom, box.querySelector('[data-testid="chargen-go"]'))
    await wait()
    assert.match(box.querySelector('[data-testid="chargen-note"]')?.textContent ?? '', /失敗/)
    assert.equal(document.querySelectorAll('[data-testid="cast-card"] img').length, before)
  } finally { await h.cleanup() }
})
