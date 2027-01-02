// W4219 T4 吸收漫劇：① 模型頁畫幅／解析度設定與持久化 ② ShotMediaStrip 既有素材按鈕（點擊才打、404 友善、守 9/3/3 與 12 上限）。零 GPU。
// W4223 收口：③ 畫幅×解析度→引擎合法 size 實送每鏡 payload ④ 既有素材依真實副檔名分類（影片只收 .mp4/.mov/.webm、音訊只收 .wav/.mp3/.m4a/.ogg、PNG 封面只當圖片候選）。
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
  const server = await createServer({ configFile: false, root: rootDir, plugins: [react()], cacheDir: '.tmp/vite-t4-manga-tests', server: { middlewareMode: true, hmr: false, ws: false, watch: null } })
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
const wait = (ms = 80) => act(async () => { await new Promise((r) => setTimeout(r, ms)) })

// ───────── P1：模型頁畫幅／解析度 ─────────

test('W4219 ①：模型頁顯示輸出畫幅與解析度下拉；預設 9:16 與 480p；更改時送出完整設定', async () => {
  const h = await harness()
  try {
    const { default: ModelsPage } = await h.server.ssrLoadModule('/src/features/director-console/ModelsPage.tsx')
    const { DEFAULT_SETTINGS } = await h.server.ssrLoadModule('/src/lib/directorV6.ts')
    const { DEFAULT_MODEL_OVERVIEW } = await h.server.ssrLoadModule('/src/lib/modelOptions.ts')
    const { useState } = await import('react')
    const seen = []
    const base = {
      overview: DEFAULT_MODEL_OVERVIEW, status: 'ready', error: null,
      onSelect: () => {}, onToggleExtra: () => {},
      loras: { image: [], video: [], status: 'ready' },
    }
    // Stateful 外殼：真實頁面會把 onSettings 寫回 settings 再渲染。
    const Wrap = () => {
      const [s, setS] = useState({ ...DEFAULT_SETTINGS })
      return createElement(ModelsPage, { ...base, settings: s, onSettings: (next) => { seen.push(next); setS(next) } })
    }
    await act(async () => h.root.render(createElement(Wrap)))
    await wait()
    const ratio = document.querySelector('[data-testid="output-ratio"]')
    const res = document.querySelector('[data-testid="output-resolution"]')
    assert.ok(ratio, '輸出畫幅下拉出現')
    assert.ok(res, '解析度下拉出現')
    assert.equal(ratio.value, '9:16', '預設 9:16 豎屏短劇')
    assert.equal(res.value, '480p', '預設 480p')
    assert.deepEqual([...ratio.options].map((o) => o.value), ['9:16', '16:9', '1:1'], '畫幅三選項')
    assert.ok([...res.options].map((o) => o.value).includes('1080p'), '解析度含 1080p')
    // 改畫幅 → 16:9
    ratio.value = '16:9'
    await act(async () => ratio.dispatchEvent(new h.dom.window.Event('change', { bubbles: true })))
    assert.equal(seen.length, 1)
    assert.equal(seen[0].aspectRatio, '16:9')
    assert.equal(seen[0].resolution, '480p', '其餘欄位保留')
    assert.equal(seen[0].textBaseUrl, DEFAULT_SETTINGS.textBaseUrl)
    // 改解析度 → 1080p（先前選擇保留）
    res.value = '1080p'
    await act(async () => res.dispatchEvent(new h.dom.window.Event('change', { bubbles: true })))
    assert.equal(seen.length, 2)
    assert.equal(seen[1].resolution, '1080p')
    assert.equal(seen[1].aspectRatio, '16:9', '先前選擇保留')
  } finally { await h.cleanup() }
})

test('W4219 ①：loadSettings 持久化畫幅與解析度；非法值回預設', async () => {
  const h = await harness()
  try {
    const { loadSettings, DEFAULT_SETTINGS } = await h.server.ssrLoadModule('/src/lib/directorV6.ts')
    const saved = JSON.stringify({ textModel: 'm', aspectRatio: '16:9', resolution: '1080p' })
    const loaded = loadSettings({ getItem: () => saved }, 35)
    assert.equal(loaded.aspectRatio, '16:9')
    assert.equal(loaded.resolution, '1080p')
    const bad = loadSettings({ getItem: () => JSON.stringify({ aspectRatio: '4:3', resolution: '9k' }) }, 35)
    assert.equal(bad.aspectRatio, '9:16', '非法畫幅回預設')
    assert.equal(bad.resolution, '480p', '非法解析度回預設')
    assert.deepEqual(loadSettings({ getItem: () => '{oops' }, 35), DEFAULT_SETTINGS)
  } finally { await h.cleanup() }
})

test('W4219 ①：workspace 快照帶畫幅與解析度且可還原（存進 workspace.json 重整不遺失）', async () => {
  const h = await harness()
  try {
    const v11 = await h.server.ssrLoadModule('/src/lib/directorV11.ts')
    const snapshot = v11.buildWorkspaceSnapshot({
      idea: 'x',
      shots: [{ id: 's1', shot_no: 1, narration: '鏡 1', visual: '', durationSec: 5, selected: true }],
      dialogues: {}, confirmed: {}, inherit: {}, seeds: {}, skillPrompts: {},
      shotScenes: {}, cast: [], scenes: [], shotMedia: {}, noSubtitles: true, musicUrl: '', musicName: '',
      aspectRatio: '1:1', resolution: '768p',
    })
    assert.equal(snapshot.aspectRatio, '1:1')
    assert.equal(snapshot.resolution, '768p')
    const restored = v11.parseWorkspace(snapshot, () => 'v')
    assert.ok(restored, '還原成功')
    assert.equal(restored.aspectRatio, '1:1')
    assert.equal(restored.resolution, '768p')
    const none = v11.parseWorkspace({ version: 1, idea: '', shots: [{ id: 's1', shot_no: 1, narration: 'a', duration_s: 5, selected: true }], noSubtitles: true }, () => 'v')
    assert.equal(none.aspectRatio, null, '無該欄位時為 null（向後相容）')
    assert.equal(none.resolution, null)
  } finally { await h.cleanup() }
})

// ───────── P4：既有素材按鈕 ─────────

const libItem = (kind, url, name) => ({ key: `k-${url}`, id: 1, source_kind: 'drama', source_id: 1, type: 'all', asset_type: 'character', media_kind: kind, name, url, cover: url })

async function renderStrip(h, { items, fetchLibraryAssets }) {
  const { default: ShotMediaStrip } = await h.server.ssrLoadModule('/src/features/director-console/ShotMediaStrip.tsx')
  const changes = []
  const props = {
    shotNo: 1, items, onChange: (next) => { changes.push(next) },
    pick: async () => 'blob:local', fetchBlocking: undefined,
  }
  if (fetchLibraryAssets) props.fetchLibraryAssets = fetchLibraryAssets
  await act(async () => h.root.render(createElement(ShotMediaStrip, props)))
  await wait()
  return { changes }
}

test('W4219 ②：點擊前零請求；點擊後載入清單；點選加入對應媒體列', async () => {
  let calls = 0
  const h = await harness()
  try {
    const { changes } = await renderStrip(h, {
      items: [],
      fetchLibraryAssets: async () => { calls += 1; return [libItem('image', '/static/lib/pic.png', '角色圖')] },
    })
    assert.equal(calls, 0, '點擊前零請求（預設不打 404）')
    assert.equal(document.querySelector('[data-testid="library-pick"]')?.textContent, '既有素材')
    assert.equal(document.querySelector('[data-testid="library-list"]'), null, '點擊前無清單')
    await click(h.dom, document.querySelector('[data-testid="library-pick"]'))
    await wait(120)
    assert.equal(calls, 1, '點擊才打一次')
    const assetBtn = document.querySelector('[data-testid="library-asset"]')
    assert.ok(assetBtn, '清單出現')
    assert.match(assetBtn.textContent, /角色圖/)
    await click(h.dom, assetBtn)
    await wait()
    assert.equal(changes.length, 1, '加入一次')
    assert.equal(changes[0].length, 1)
    assert.equal(changes[0][0].kind, 'image')
    assert.equal(changes[0][0].url, '/static/lib/pic.png')
    assert.equal(changes[0][0].origin, 'manual')
  } finally { await h.cleanup() }
})

test('W4219 ②：後端 404／無資產 → 友善提示「尚無既有資產」', async () => {
  const h1 = await harness()
  try {
    await renderStrip(h1, { items: [], fetchLibraryAssets: async () => { throw Object.assign(new Error('404'), { status: 404 }) } })
    await click(h1.dom, document.querySelector('[data-testid="library-pick"]'))
    await wait(120)
    assert.equal(document.querySelector('[data-testid="library-note"]')?.textContent, '尚無既有資產', '404 友善提示')
  } finally { await h1.cleanup() }
  const h2 = await harness()
  try {
    await renderStrip(h2, { items: [], fetchLibraryAssets: async () => [] })
    await click(h2.dom, document.querySelector('[data-testid="library-pick"]'))
    await wait(120)
    assert.equal(document.querySelector('[data-testid="library-note"]')?.textContent, '尚無既有資產', '空清單友善提示')
  } finally { await h2.cleanup() }
})

test('W4219 ②：未傳 fetchLibraryAssets 時不顯示按鈕（向後相容零請求）', async () => {
  const h = await harness()
  try {
    await renderStrip(h, { items: [], fetchLibraryAssets: undefined })
    assert.equal(document.querySelector('[data-testid="library-pick"]'), null, '無 fetchLibraryAssets 不顯示')
  } finally { await h.cleanup() }
})

test('W4219 ②：守住 9 張圖片上限與 12 合計上限（滿額時給提示、不加入）', async () => {
  const nine = Array.from({ length: 9 }, (_, i) => ({ id: `i${i}`, kind: 'image', url: `/static/i${i}.png`, origin: 'manual', label: `圖${i}` }))
  const h1 = await harness()
  try {
    const { changes } = await renderStrip(h1, { items: nine, fetchLibraryAssets: async () => [libItem('image', '/static/lib/pic.png', '第十張')] })
    await click(h1.dom, document.querySelector('[data-testid="library-pick"]'))
    await wait(120)
    await click(h1.dom, document.querySelector('[data-testid="library-asset"]'))
    await wait()
    assert.equal(changes.length, 0, '9 張已滿：不加入')
    assert.match(document.querySelector('[role="alert"]')?.textContent ?? '', /上限 9/, '給上限提示')
  } finally { await h1.cleanup() }
  const twelve = [...nine, ...Array.from({ length: 3 }, (_, i) => ({ id: `a${i}`, kind: 'audio', url: `/static/a${i}.wav`, origin: 'manual', label: `音${i}` }))]
  const h2 = await harness()
  try {
    const { changes } = await renderStrip(h2, { items: twelve, fetchLibraryAssets: async () => [libItem('video', '/static/lib/v.mp4', '新影片')] })
    await click(h2.dom, document.querySelector('[data-testid="library-pick"]'))
    await wait(120)
    await click(h2.dom, document.querySelector('[data-testid="library-asset"]'))
    await wait()
    assert.equal(changes.length, 0, '合計 12 已滿：不加入')
    assert.match(document.querySelector('[role="alert"]')?.textContent ?? '', /上限 12|合計/, '給合計提示')
  } finally { await h2.cleanup() }
})

// ───────── W4223 ③：畫幅×解析度→引擎 size 實送每鏡 ─────────

test('W4223 ③：engineSizeFor 九種組合＋768p 獨立層＋非法值回 9:16/480p', async () => {
  const h = await harness()
  try {
    const wf = await h.server.ssrLoadModule('/src/lib/directorWorkflow.ts')
    assert.equal(wf.engineSizeFor('9:16', '480p'), '480x832')
    assert.equal(wf.engineSizeFor('9:16', '720p'), '576x1024')
    assert.equal(wf.engineSizeFor('9:16', '1080p'), '720x1280')
    assert.equal(wf.engineSizeFor('16:9', '480p'), '832x480')
    assert.equal(wf.engineSizeFor('16:9', '720p'), '1024x576')
    assert.equal(wf.engineSizeFor('16:9', '1080p'), '1280x720')
    assert.equal(wf.engineSizeFor('1:1', '480p'), '512x512')
    assert.equal(wf.engineSizeFor('1:1', '720p'), '768x768')
    assert.equal(wf.engineSizeFor('1:1', '1080p'), '1024x1024')
    assert.equal(wf.engineSizeFor('9:16', '768p'), '768x1376', 'W4379：768p 獨立一層，不再退成 576x1024')
    assert.equal(wf.engineSizeFor('16:9', '768p'), '1376x768')
    assert.equal(wf.engineSizeFor('1:1', '768p'), '768x768')
    assert.equal(wf.engineSizeFor('4:3', '9k'), '480x832', '非法畫幅與解析度回預設層')
    assert.equal(wf.engineSizeFor(undefined, undefined), '480x832')
  } finally { await h.cleanup() }
})

test('W4223 ③：buildPlanRequest 帶畫幅解析度時每鏡送 size；未帶時不送（向後相容）；render/batch 保留 size', async () => {
  const h = await harness()
  try {
    const wf = await h.server.ssrLoadModule('/src/lib/directorWorkflow.ts')
    const v4 = await h.server.ssrLoadModule('/src/lib/directorV4.ts')
    const v12 = await h.server.ssrLoadModule('/src/lib/directorV12.ts')
    const shot = { id: 's1', shot_no: 1, narration: '鏡 1', visual: '', durationSec: 5, selected: true }
    const base = { shots: [shot], mode: 'short_drama', refCap: 6, selectedModels: ['minimax-h3-ref2va'], allowedModels: ['minimax-h3-ref2va'], characterRefs: [], extraRefs: [] }
    const req = wf.buildPlanRequest({ ...base, aspectRatio: '16:9', resolution: '1080p' })
    assert.ok(req, 'plan 請求建立')
    assert.equal(req.shots.length, 1)
    assert.equal(req.shots[0].size, '1280x720', '每鏡送正確 size')
    const plain = wf.buildPlanRequest(base)
    assert.ok(plain)
    assert.equal('size' in plain.shots[0], false, '未帶畫幅解析度時不送 size')
    const single = v4.buildSingleShotRender(req, 1)
    assert.equal(single?.shots[0].size, '1280x720', '單鏡重繪保留 size')
    const batch = v12.buildBatchRenderBody(req)
    assert.equal(batch?.shots[0].size, '1280x720', '批次出片保留 size')
  } finally { await h.cleanup() }
})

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

test('W4223 ③：頁面層——設定 16:9/1080p 後乾跑預覽，實際送出的每鏡 payload 帶 size 1280x720', async () => {
  const bodies = []
  const h = await harness(async (url, init) => {
    const u = String(url)
    if (u.includes('/director-workflow/plan')) {
      bodies.push(JSON.parse(init.body))
      return Response.json({ mode: 'short_drama', music: 'bed', models: ['minimax-h3-ref2va'], shots: [] })
    }
    if (u.includes('/director-workflow/status/')) return Response.json(statusBody)
    if (u.includes('/director-workflow/workspace/')) return Response.json(workspaceBody)
    return new Response('{}', { status: 404 })
  })
  try {
    h.dom.window.localStorage.setItem('pf-director-settings:1', JSON.stringify({ aspectRatio: '16:9', resolution: '1080p' }))
    await mountPage(h)
    await click(h.dom, document.querySelector('[data-testid="advanced-toggle"]'))
    await wait(120)
    await click(h.dom, document.querySelector('[data-testid="plan-shots"]'))
    await wait(250)
    assert.equal(bodies.length, 1, '乾跑預覽送一次 plan')
    assert.ok(bodies[0].shots.length >= 1, 'plan 內有鏡頭')
    for (const shot of bodies[0].shots) {
      assert.equal(shot.size, '1280x720', `鏡 ${shot.shot_no} 帶 16:9/1080p 的合法 size`)
    }
  } finally { await h.cleanup() }
})

// ───────── W4223 ④：既有素材依真實副檔名分類 ─────────

test('W4223 ④：libraryAssetMedia 只收真實副檔名——影片 .mp4/.mov/.webm、音訊 .wav/.mp3/.m4a/.ogg、其餘走封面當圖片', async () => {
  const h = await harness()
  try {
    const absorb = await h.server.ssrLoadModule('/src/api/directorAbsorb.ts')
    assert.deepEqual(absorb.libraryAssetMedia({ media_kind: 'video', url: '/static/v.mp4' }), { kind: 'video', url: '/static/v.mp4' })
    assert.deepEqual(absorb.libraryAssetMedia({ media_kind: 'video', url: '/static/v.MOV' }), { kind: 'video', url: '/static/v.MOV' }, '大小寫與 .mov')
    assert.deepEqual(absorb.libraryAssetMedia({ media_kind: 'video', url: '/static/v.webm?t=1' }), { kind: 'video', url: '/static/v.webm' }, '帶查詢參數仍收、回傳純路徑（W4227）')
    assert.deepEqual(absorb.libraryAssetMedia({ media_kind: 'audio', url: '/static/a.wav' }), { kind: 'audio', url: '/static/a.wav' })
    assert.deepEqual(absorb.libraryAssetMedia({ media_kind: 'audio', url: '/static/a.mp3' }), { kind: 'audio', url: '/static/a.mp3' })
    assert.deepEqual(absorb.libraryAssetMedia({ media_kind: 'audio', url: '/static/a.m4a' }), { kind: 'audio', url: '/static/a.m4a' })
    assert.deepEqual(absorb.libraryAssetMedia({ media_kind: 'audio', url: '/static/a.ogg' }), { kind: 'audio', url: '/static/a.ogg' })
    // 只有 PNG 封面、沒有影片 URL → 封面只當圖片候選。
    assert.deepEqual(absorb.libraryAssetMedia({ media_kind: 'video', url: null, cover: '/static/cover.png' }), { kind: 'image', url: '/static/cover.png' })
    // 聲稱影片但 url 是 PNG（非影片副檔名）→ 不進影片列。
    assert.deepEqual(absorb.libraryAssetMedia({ media_kind: 'video', url: '/static/cover.png', cover: '/static/cover.png' }), { kind: 'image', url: '/static/cover.png' })
    assert.equal(absorb.libraryAssetMedia({ media_kind: 'video', url: null, cover: null }), null, '無任何位址回 null')
  } finally { await h.cleanup() }
})

test('W4227：libraryAssetMedia 只取路徑部分判副檔名——?name=clip.mp4 與 #sample.mp3 不誤判、合法影片附 ?t=1 回傳純路徑', async () => {
  const h = await harness()
  try {
    const absorb = await h.server.ssrLoadModule('/src/api/directorAbsorb.ts')
    // ① cover.png?name=clip.mp4 → 路徑是 .png，不誤判成影片；回傳純路徑。
    const a = absorb.libraryAssetMedia({ media_kind: 'video', url: '/static/cover.png?name=clip.mp4', cover: null })
    assert.ok(a)
    assert.notEqual(a.kind, 'video', '?name=clip.mp4 不誤判成影片')
    assert.equal(a.url, '/static/cover.png', '回傳去除 ?query 的純路徑')
    // ② cover.png#sample.mp3 → 路徑是 .png，不誤判成音訊；回傳純路徑。
    const b = absorb.libraryAssetMedia({ media_kind: 'audio', url: '/static/cover.png#sample.mp3', cover: null })
    assert.ok(b)
    assert.notEqual(b.kind, 'audio', '#sample.mp3 不誤判成音訊')
    assert.equal(b.url, '/static/cover.png', '回傳去除 #hash 的純路徑')
    // ③ 合法影片附 ?t=1 → 仍收影片，但回傳去除 ?t=1 的純路徑（後端 resolve_static_ref 100% 可解析）。
    assert.deepEqual(absorb.libraryAssetMedia({ media_kind: 'video', url: '/static/v.mp4?t=1', cover: null }),
      { kind: 'video', url: '/static/v.mp4' }, '合法影片附 ?t=1 回傳純路徑')
  } finally { await h.cleanup() }
})

test('W4223 ④ 反例：只有 PNG 封面的影片草稿點加入 → 進圖片列而非影片列（video_refs 不收封面）', async () => {
  const draft = { key: 'k-draft', id: 2, source_kind: 'drama', source_id: 2, type: 'all', asset_type: 'character', media_kind: 'video', name: '草稿', url: null, cover: '/static/lib/cover.png' }
  const h = await harness()
  try {
    const { changes } = await renderStrip(h, { items: [], fetchLibraryAssets: async () => [draft] })
    await click(h.dom, document.querySelector('[data-testid="library-pick"]'))
    await wait(120)
    await click(h.dom, document.querySelector('[data-testid="library-asset"]'))
    await wait()
    assert.equal(changes.length, 1, '加入一次')
    assert.equal(changes[0][0].kind, 'image', '封面進圖片列')
    assert.equal(changes[0][0].url, '/static/lib/cover.png')
    assert.notEqual(changes[0][0].kind, 'video', '絕不進影片列（video_refs）')
  } finally { await h.cleanup() }
})

test('W4223 ④ 正例：真實 .mp4 進影片列、.wav 進音訊列', async () => {
  const video = { key: 'k-v', id: 3, source_kind: 'drama', source_id: 3, type: 'all', asset_type: 'character', media_kind: 'video', name: '實片', url: '/static/lib/real.mp4', cover: '/static/lib/real.png' }
  const audio = { key: 'k-a', id: 4, source_kind: 'drama', source_id: 4, type: 'all', asset_type: 'voice', media_kind: 'audio', name: '語音', url: '/static/lib/voice.wav', cover: '/static/lib/voice.png' }
  const h = await harness()
  try {
    const { changes } = await renderStrip(h, { items: [], fetchLibraryAssets: async () => [video, audio] })
    await click(h.dom, document.querySelector('[data-testid="library-pick"]'))
    await wait(120)
    const buttons = [...document.querySelectorAll('[data-testid="library-asset"]')]
    assert.equal(buttons.length, 2)
    await click(h.dom, buttons[0])
    await wait()
    await click(h.dom, buttons[1])
    await wait()
    assert.equal(changes.length, 2, '兩筆都加入')
    const kinds = changes.map((c) => c[c.length - 1].kind)
    assert.ok(kinds.includes('video'), '.mp4 進影片列')
    assert.ok(kinds.includes('audio'), '.wav 進音訊列')
    assert.equal(changes.find((c) => c[c.length - 1].kind === 'video')[0].url, '/static/lib/real.mp4', '影片用真實 URL 而非封面')
  } finally { await h.cleanup() }
})