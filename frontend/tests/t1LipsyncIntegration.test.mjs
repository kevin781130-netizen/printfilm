// W4205 收口：真正透過 DirectorConsolePage 驗證「對嘴精修」→ 頁內 GpuConfirm →
// 取消不送／確定送 POST /lipsync-shot/{pid} 並刷新 status 回填。零 GPU。
import assert from 'node:assert/strict'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { JSDOM } from 'jsdom'

const rootDir = fileURLToPath(new URL('..', import.meta.url))
let act, createElement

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
  const server = await createServer({ configFile: false, root: rootDir, plugins: [react()], cacheDir: '.tmp/vite-t1-integration-tests', server: { middlewareMode: true, hmr: false, ws: false, watch: null } })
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
const wait = (ms = 120) => act(async () => { await new Promise((r) => setTimeout(r, ms)) })
const dialog = () => document.querySelector('[data-testid="gpu-confirm"]')

// status：鏡 1 已有成片；前後皆回傳真實純路徑（不帶假 ?v=）。
const statusBody = {
  generated: [1], assembled_url: null, assembled_stale: false,
  character_refs: [],
  shots: [{ shot_no: 1, url: '/static/generated/director/p1/shot_001.mp4' }],
}
// workspace：同一鏡 id 帶一條音訊素材（觸發對嘴精修按鈕的音訊條件）。
const workspaceBody = {
  workspace: {
    version: 1, idea: '',
    shots: [{ id: 'status-shot-1', shot_no: 1, narration: '鏡 1 雨夜街頭', duration_s: 5, selected: true }],
    dialogues: {},
    shotMedia: {
      'status-shot-1': [{ id: 'a1', kind: 'audio', url: '/static/p1/audio/shot_001_role1.wav', origin: 'manual', label: '音', dialogueSlot: 1 }],
    },
    noSubtitles: true, musicUrl: '', musicName: '',
  },
}

async function mountPage(h) {
  const { default: Page } = await h.server.ssrLoadModule('/src/features/director-console/DirectorConsolePage.tsx')
  const { I18nProvider } = await h.server.ssrLoadModule('/src/i18n/index.ts')
  const { MemoryRouter, Routes, Route } = await import('react-router-dom')
  await act(async () => h.root.render(createElement(MemoryRouter, { initialEntries: ['/drama/projects/1/director-console'] },
    createElement(I18nProvider, null, createElement(Routes, null, createElement(Route, { path: '/drama/projects/:projectId/director-console', element: createElement(Page) }))))))
  await wait(200)
}

function makeFetch() {
  const calls = []
  let statusCount = 0
  const plain = '/static/generated/director/p1/shot_001.mp4'
  const impl = async (url, init) => {
    const u = String(url)
    calls.push({ url: u, method: init?.method ?? 'GET', body: init?.body })
    if (u.includes('/director-workflow/status/')) { statusCount += 1; return Response.json(statusBody) }
    if (u.includes('/director-workflow/workspace/')) return Response.json(workspaceBody)
    if (u.includes('/director-workflow/lipsync-shot/')) return Response.json({ shot_no: 1, url: plain })
    return new Response('{}', { status: 404 })
  }
  return { impl, calls, statusCount: () => statusCount }
}

test('W4205 整合：DirectorConsolePage 對嘴精修 → 頁內 GpuConfirm；取消不送；確定送 POST 並刷新 status 回填', async () => {
  const f = makeFetch()
  const h = await harness(f.impl)
  try {
    await mountPage(h)
    const btn = document.querySelector('[data-testid="lipsync-refine"]')
    assert.ok(btn, '有成片＋音訊時「對嘴精修」按鈕出現（真實頁面整合）')
    assert.match(btn.textContent, /對嘴精修/)

    // 取消路徑：弹确认框 → 取消 → 不送任何 lipsync 请求。
    await click(h.dom, btn)
    const box = dialog()
    assert.ok(box, '頁內 GpuConfirm 出現')
    assert.equal(box.getAttribute('role'), 'dialog')
    assert.match(box.textContent, /對嘴精修鏡 1/)
    assert.equal(f.calls.filter((c) => c.url.includes('/lipsync-shot/')).length, 0, '確認前不送')
    await click(h.dom, box.querySelector('[data-testid="gpu-confirm-cancel"]'))
    await wait()
    assert.equal(dialog(), null, '取消後關閉')
    assert.equal(f.calls.filter((c) => c.url.includes('/lipsync-shot/')).length, 0, '取消不送')

    // 確定路徑：再點 → 確定 → POST /lipsync-shot/1（confirm_gpu=true）→ 刷新 status 回填＋cache-busting。
    await click(h.dom, btn)
    assert.ok(dialog(), '再次點按钮弹確認框')
    const before = f.statusCount()
    const videoBefore = document.querySelector('video.dc-shot-video')
    assert.ok(videoBefore, '成片預覽影片存在')
    const oldSrc = videoBefore.getAttribute('src') ?? ''
    assert.equal(oldSrc, '/static/generated/director/p1/shot_001.mp4', '後端純路徑（不帶假 ?v=）')
    assert.doesNotMatch(oldSrc, /\?t=/, '舊 src 無 cache-busting')
    const beforeTs = Date.now()
    await click(h.dom, dialog().querySelector('[data-testid="gpu-confirm-ok"]'))
    await wait(250)
    assert.equal(dialog(), null, '確定後關閉')
    const lips = f.calls.filter((c) => c.url.includes('/lipsync-shot/'))
    assert.equal(lips.length, 1, '確定送一次 POST')
    assert.equal(lips[0].method, 'POST')
    assert.equal(JSON.parse(lips[0].body).shot_no, 1)
    assert.equal(JSON.parse(lips[0].body).confirm_gpu, true)
    assert.ok(f.statusCount() > before, '完成後刷新 status')
    const note = document.querySelector('[data-testid="regen-note"]')
    assert.ok(note, '結果回填提示出現')
    assert.match(note.textContent, /對嘴精修完成/)
    // W4213：後端 status 回相同純路徑，前端仍主動加 ?t= → 瀏覽器 <video> 立刻重載新成片。
    const videoAfter = document.querySelector('video.dc-shot-video')
    assert.ok(videoAfter, '刷新後仍有成片預覽')
    const newSrc = videoAfter.getAttribute('src') ?? ''
    assert.notEqual(newSrc, oldSrc, '畫面 src 已更新（非舊 src）')
    const m = newSrc.match(/^\/static\/generated\/director\/p1\/shot_001\.mp4\?t=(\d{10,})$/)
    assert.ok(m, `src 未附新 ?t= cache-busting：${newSrc}`)
    assert.ok(Number(m[1]) >= beforeTs, `?t= 時間戳非新：${m[1]}`)
  } finally { await h.cleanup() }
})