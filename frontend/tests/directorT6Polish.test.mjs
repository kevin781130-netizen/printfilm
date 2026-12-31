// W4217 T6 校準：① 導演台主頁載入零打 3 支舊路由 ② 母帶交接包顯示「下集首幀 PNG」 ③ assemble 送 audio_offset_ms 並 422 降級。零 GPU。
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
  const server = await createServer({ configFile: false, root: rootDir, plugins: [react()], cacheDir: '.tmp/vite-t6-polish-tests', server: { middlewareMode: true, hmr: false, ws: false, watch: null } })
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

const statusBody = {
  generated: [1], assembled_url: null, assembled_stale: false, character_refs: [],
  shots: [{ shot_no: 1, url: '/static/generated/director/p1/shot_001.mp4' }],
}
const workspaceBody = {
  workspace: {
    version: 1, idea: '',
    shots: [{ id: 'status-shot-1', shot_no: 1, narration: '鏡 1 雨夜街頭', duration_s: 5, selected: true }],
    dialogues: {}, shotMedia: {}, noSubtitles: true, musicUrl: '', musicName: '',
  },
}

async function mountPage(h) {
  const { default: Page } = await h.server.ssrLoadModule('/src/features/director-console/DirectorConsolePage.tsx')
  const { I18nProvider } = await h.server.ssrLoadModule('/src/i18n/index.ts')
  const { MemoryRouter, Routes, Route } = await import('react-router-dom')
  await act(async () => h.root.render(createElement(MemoryRouter, { initialEntries: ['/drama/projects/1/director-console'] },
    createElement(I18nProvider, null, createElement(Routes, null, createElement(Route, { path: '/drama/projects/:projectId/director-console', element: createElement(Page) }))))))
  await wait(250)
}

// W4343：production/status 改為預設載入（真資料不被「進階」遮擋）；其餘 2 支舊路由仍須零打。
const OLD_ROUTES = (u) => u.includes('/api/drama/assets') || u.includes('/blocking/latest')

test('W4217 ①／W4343：打開導演台主頁時 assets／blocking 舊路由零打，production/status 預設載入，核心功能仍載入', async () => {
  const calls = []
  const h = await harness(async (url, init) => {
    const u = String(url)
    calls.push(u)
    if (u.includes('/director-workflow/status/')) return Response.json(statusBody)
    if (u.includes('/director-workflow/workspace/')) return Response.json(workspaceBody)
    return new Response('{}', { status: 404 })
  })
  try {
    await mountPage(h)
    const hits = calls.filter(OLD_ROUTES)
    assert.deepEqual(hits, [], `2 支舊路由不得主動打：${hits.join(', ')}`)
    assert.ok(calls.some((u) => u.includes('/production/status')), 'W4343：production/status 預設就載入（不需展開進階）')
    assert.ok(calls.some((u) => u.includes('/director-workflow/status/')), '核心 status 仍載入')
    assert.ok(document.querySelector('[data-testid="shot-stage"]'), '分鏡主舞台仍渲染')
  } finally { await h.cleanup() }
})

test('W4217 ②：exportMaster 回傳 end_frame_url 時顯示「下集首幀 PNG」連結', async () => {
  const h = await harness(async (url) => {
    if (String(url).includes('/export-master/')) {
      return Response.json({
        master_video_url: '/static/p1/master/assembled.mp4',
        handoff_url: '/static/p1/master/cutpilot_handoff.json',
        end_frame_url: '/static/p1/master/episode_end_frame.png',
        shot_count: 1,
      })
    }
    return new Response('{}', { status: 404 })
  })
  try {
    const { EpisodeSidebar } = await h.server.ssrLoadModule('/src/features/director-console/DirectorV3Panels.tsx')
    const status = { generated: [1], assembled_url: '/static/p1/assembled.mp4', assembled_stale: false, shots: [{ shot_no: 1, url: '/static/p1/shot_001.mp4' }] }
    await act(async () => h.root.render(createElement(EpisodeSidebar, { status, mode: 'short_drama', projectId: 1 })))
    await wait(50)
    const btn = document.querySelector('[data-testid="export-master"]')
    assert.ok(btn, '匯出母帶交接包按鈕出現')
    await click(h.dom, btn)
    await wait(200)
    const links = document.querySelector('[data-testid="export-links"]')
    assert.ok(links, '匯出連結區出現')
    const png = [...links.querySelectorAll('a')].find((a) => a.textContent.includes('下集首幀 PNG'))
    assert.ok(png, '「下集首幀 PNG」連結出現')
    assert.equal(png.getAttribute('href'), '/static/p1/master/episode_end_frame.png')
    const master = [...links.querySelectorAll('a')].find((a) => a.textContent.includes('母帶 MP4'))
    assert.ok(master, '母帶 MP4 連結仍出現（向後相容）')
  } finally { await h.cleanup() }
})

test('W4217 ② 負例：無 end_frame_url 時不顯示該連結（100% 向後相容）', async () => {
  const h = await harness(async (url) => {
    if (String(url).includes('/export-master/')) {
      return Response.json({
        master_video_url: '/static/p1/master/assembled.mp4',
        handoff_url: '/static/p1/master/cutpilot_handoff.json',
        shot_count: 1,
      })
    }
    return new Response('{}', { status: 404 })
  })
  try {
    const { EpisodeSidebar } = await h.server.ssrLoadModule('/src/features/director-console/DirectorV3Panels.tsx')
    const status = { generated: [1], assembled_url: '/static/p1/assembled.mp4', assembled_stale: false, shots: [{ shot_no: 1, url: '/static/p1/shot_001.mp4' }] }
    await act(async () => h.root.render(createElement(EpisodeSidebar, { status, mode: 'short_drama', projectId: 1 })))
    await wait(50)
    await click(h.dom, document.querySelector('[data-testid="export-master"]'))
    await wait(200)
    const links = document.querySelector('[data-testid="export-links"]')
    assert.ok(links)
    assert.equal([...links.querySelectorAll('a')].find((a) => a.textContent.includes('下集首幀 PNG')), undefined, '無 end_frame_url 不顯示')
    assert.ok([...links.querySelectorAll('a')].some((a) => a.textContent.includes('母帶 MP4')), '既有連結不受影響')
  } finally { await h.cleanup() }
})

test('W4217 ② parseExportMaster 解析 end_frame_url（有則收、無則 undefined）', async () => {
  const h = await harness()
  try {
    const v12 = await h.server.ssrLoadModule('/src/lib/directorV12.ts')
    const withEnd = v12.parseExportMaster({ master_video_url: '/static/a.mp4', handoff_url: '/static/h.json', shot_count: 1, end_frame_url: '/static/e.png' })
    assert.equal(withEnd.endFrame, '/static/e.png')
    const noEnd = v12.parseExportMaster({ master_video_url: '/static/a.mp4', handoff_url: '/static/h.json', shot_count: 1 })
    assert.equal(noEnd.endFrame, undefined)
    assert.equal(noEnd.master, '/static/a.mp4')
  } finally { await h.cleanup() }
})

test('W4217 ③＋W4221：assemble 非零時送 audio_offset_ms；422 只拿掉 no_subtitles、保留 audio_mode 與 audio_offset_ms', async () => {
  const bodies = []
  let first = true
  const h = await harness(async (url, init) => {
    bodies.push(JSON.parse(init.body))
    if (first && String(url).includes('/assemble')) { first = false; return Response.json({ detail: 'unexpected field' }, { status: 422 }) }
    return Response.json({ music: 'bed', url: '/static/p1/a.mp4' })
  })
  try {
    const api = await h.server.ssrLoadModule('/src/api/directorWorkflow.ts')
    const out = await api.assembleDirector({ project_id: 1, mode: 'short_drama', expected_shots: [1], no_subtitles: true, audio_mode: 'original', audio_offset_ms: 80 })
    assert.equal(out.url, '/static/p1/a.mp4')
    assert.equal(bodies[0].audio_offset_ms, 80, '非零時帶上 audio_offset_ms')
    assert.equal(bodies.length, 2, '422 後重試一次')
    assert.equal(bodies[1].no_subtitles, undefined, '降級拿掉 no_subtitles')
    assert.equal(bodies[1].audio_mode, 'original', '降級保留 audio_mode（W4221）')
    assert.equal(bodies[1].audio_offset_ms, 80, '降級保留 audio_offset_ms（W4221）')
    assert.equal(bodies[1].project_id, 1, '其餘欄位保留')
  } finally { await h.cleanup() }
})

test('W4221：頁面組裝契約——無配樂送 original、422 只拿 no_subtitles 保留 audio_mode＋offset；有配樂送 bed', async () => {
  const bodies = []
  const h = await harness(async (url, init) => {
    const u = String(url)
    if (u.includes('/director-workflow/assemble')) {
      const body = JSON.parse(init.body)
      bodies.push(body)
      if (body.no_subtitles !== undefined) return Response.json({ detail: 'unexpected field' }, { status: 422 })
      return Response.json({ music: 'bed', url: '/static/p1/assembled.mp4' })
    }
    if (u.includes('/director-workflow/upload/')) return Response.json({ url: '/static/p1/bgm.wav' })
    if (u.includes('/director-workflow/status/')) return Response.json(statusBody)
    if (u.includes('/director-workflow/workspace/')) return Response.json(workspaceBody)
    return new Response('{}', { status: 404 })
  })
  try {
    await mountPage(h)
    await click(h.dom, document.querySelector('[data-testid="advanced-toggle"]'))
    await wait(120)
    const offset = document.querySelector('[data-testid="dialogue-offset-ms"]')
    assert.ok(offset, '展開進階後出現微調輸入框')
    await act(async () => {
      Object.getOwnPropertyDescriptor(h.dom.window.HTMLInputElement.prototype, 'value').set.call(offset, '80')
      offset.dispatchEvent(new h.dom.window.Event('input', { bubbles: true }))
    })
    await wait(60)
    // 第一階段：未選全片配樂 → audio_mode 應為 original；後端拒 no_subtitles（422）→ 降級保留 audio_mode 與 audio_offset_ms。
    await click(h.dom, document.querySelector('[data-testid="assemble"]'))
    await wait(300)
    assert.equal(bodies.length, 2, '422 後重試一次')
    assert.equal(bodies[0].audio_mode, 'original', '未選配樂送 original')
    assert.equal(bodies[0].audio_offset_ms, 80, '首送帶微調偏移')
    assert.equal(bodies[0].no_subtitles, true, '首送帶 no_subtitles')
    assert.equal(bodies[1].no_subtitles, undefined, '降級拿掉 no_subtitles')
    assert.equal(bodies[1].audio_mode, 'original', '降級保留 audio_mode')
    assert.equal(bodies[1].audio_offset_ms, 80, '降級保留 audio_offset_ms')
    assert.equal(bodies[1].project_id, 1, '其餘欄位保留')
    // 第二階段：選全片配樂 → audio_mode 應為 bed 並帶 music_url；降級同樣保留 offset。
    const fileInput = document.querySelector('[data-testid="bgm-pick"] input[type="file"]')
    assert.ok(fileInput, '配樂檔案輸入存在')
    const file = new h.dom.window.File([new Uint8Array([1, 2])], 'bgm.wav', { type: 'audio/wav' })
    Object.defineProperty(fileInput, 'files', { value: [file], configurable: true })
    await act(async () => fileInput.dispatchEvent(new h.dom.window.Event('change', { bubbles: true })))
    await wait(200)
    bodies.length = 0
    await click(h.dom, document.querySelector('[data-testid="assemble"]'))
    await wait(300)
    assert.equal(bodies.length, 2, '422 後重試一次')
    assert.equal(bodies[0].audio_mode, 'bed', '有選配樂送 bed')
    assert.equal(bodies[0].music_url, '/static/p1/bgm.wav', '帶 music_url')
    assert.equal(bodies[0].audio_offset_ms, 80, '仍帶微調偏移')
    assert.equal(bodies[1].no_subtitles, undefined, '降級拿掉 no_subtitles')
    assert.equal(bodies[1].audio_mode, 'bed', '降級保留 audio_mode')
    assert.equal(bodies[1].audio_offset_ms, 80, '降級保留 audio_offset_ms')
  } finally { await h.cleanup() }
})
test('W4343：專案完全無資料時顯示範例並標「本機範例」，不標成果鏡頭', async () => {
  const empty = { generated: [], shots: [], character_refs: [], scene_refs: [], episodes: [], assembled_url: null, assembled_stale: false }
  const h = await harness(async (url) => {
    const u = String(url)
    if (u.includes('/director-workflow/status/')) return Response.json(empty)
    if (u.includes('/production/status')) return Response.json({ shots: {} })
    return new Response('{}', { status: 404 })
  })
  try {
    await mountPage(h)
    const text = document.body.textContent || ''
    assert.ok(text.includes('本機範例'), '標示「本機範例」')
    assert.ok(!text.includes('成果鏡頭（production 不可用）'), '不誤標成果鏡頭')
  } finally { await h.cleanup() }
})

const capBody = (capability, options, selected = null) => ({ capability, selected, selected_ids: selected ? [selected] : [], options })
const modelsBody = () => ({
  revision: 1,
  capabilities: [
    capBody('llm', [{ id: 'openai-compatible-router', name: 'LLM', available: true, note: '' }]),
    capBody('image', [{ id: 'minimax-h3-image', name: 'Img', available: true, note: '' }]),
    capBody('video', [{ id: 'minimax-h3-ref2va', name: 'Vid', available: true, note: '' }]),
    capBody('tts', [{ id: 'edge-tts', name: 'Edge-TTS', available: true, note: '' }, { id: 'qwen3-tts', name: 'Qwen3-TTS（本機 8190）', available: true, note: '' }], 'qwen3-tts'),
    capBody('upscale', [{ id: 'seedvr2', name: 'SeedVR2', available: true, note: '' }]),
    capBody('music', [{ id: 'ace-step', name: 'ACE-Step', available: true, note: '' }]),
  ],
})

test('W4352：模型清單先失敗落到離線預設（不再標「尚未啟用」），視窗取得焦點後自動重讀並顯示後端的 Qwen3-TTS', async () => {
  let backendUp = false
  let modelCalls = 0
  const h = await harness(async (url) => {
    const u = String(url)
    if (u.includes('/model-options')) {
      modelCalls += 1
      return backendUp ? Response.json(modelsBody()) : new Response('{"detail":"unauthorized"}', { status: 401 })
    }
    if (u.includes('/director-workflow/status/')) return Response.json(statusBody)
    if (u.includes('/director-workflow/workspace/')) return Response.json(workspaceBody)
    return new Response('{}', { status: 404 })
  })
  try {
    const { default: Page } = await h.server.ssrLoadModule('/src/features/director-console/DirectorConsolePage.tsx')
    const { I18nProvider } = await h.server.ssrLoadModule('/src/i18n/index.ts')
    const { MemoryRouter, Routes, Route } = await import('react-router-dom')
    await act(async () => h.root.render(createElement(MemoryRouter, { initialEntries: ['/drama/projects/3/director-console?view=models'] },
      createElement(I18nProvider, null, createElement(Routes, null, createElement(Route, { path: '/drama/projects/:projectId/director-console', element: createElement(Page) }))))))
    await wait(250)
    const page = () => document.querySelector('[data-testid="models-page"]')?.textContent ?? ''
    assert.ok(page().includes('尚未取得後端狀態'), '離線預設誠實標示尚未取得後端狀態')
    assert.ok(!page().includes('尚未啟用'), '不再硬標「尚未啟用」')
    assert.ok(!page().includes('本機 8190'), '離線時不顯示後端才有的 Qwen3-TTS 本機 8190')
    backendUp = true
    await act(async () => { dom_focus(h.dom) })
    await wait(300)
    assert.ok(modelCalls >= 2, '焦點事件觸發重讀')
    assert.ok(page().includes('Qwen3-TTS（本機 8190）'), '重讀後改用後端清單')
    assert.ok(!page().includes('尚未取得後端狀態'), '離線預設標示消失')
  } finally { await h.cleanup() }
})
function dom_focus(dom) { dom.window.dispatchEvent(new dom.window.Event('focus')) }
