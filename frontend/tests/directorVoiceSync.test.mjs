// W4191：聲線清單隨 TTS 引擎動態更新、角色聲線鎖定（持久化＋台詞同 voice/engine）、自動拆鏡後自動貼合角色圖。
import assert from 'node:assert/strict'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { JSDOM } from 'jsdom'
import { FALLBACK_VOICES, engineKey, voicesForEngine, parseVoiceList, parseTtsAvailable, resolveVoice, reconcileCastVoices, voiceLabel } from '../src/lib/directorVoices.ts'
import { buildWorkspaceSnapshot, parseWorkspace } from '../src/lib/directorV11.ts'

test('engineKey：qwen3_tts／qwen3-tts、edge_tts／edge-tts、indextts2 正規化；未知與空值退 qwen3', () => {
  assert.equal(engineKey('qwen3_tts'), 'qwen3-tts')
  assert.equal(engineKey('Qwen3-TTS'), 'qwen3-tts')
  assert.equal(engineKey('edge_tts'), 'edge-tts')
  assert.equal(engineKey('indextts2'), 'indextts2')
  assert.equal(engineKey(null), 'qwen3-tts')
  assert.equal(engineKey('cosyvoice3'), 'cosyvoice3')
})

test('voicesForEngine：內建 fallback 表——Edge 為台灣／普通話神經聲線，Qwen3／IndexTTS-2 為中文標籤；未知引擎退 Qwen3 表', () => {
  const edge = voicesForEngine('edge_tts')
  assert.ok(edge.length >= 4)
  assert.ok(edge.some((v) => v.id === 'zh-TW-HsiaoChenNeural' && /曉臻/.test(v.label)))
  assert.ok(voicesForEngine('qwen3_tts').some((v) => v.id === '溫柔女聲'))
  assert.ok(voicesForEngine('indextts2').length >= 3)
  assert.deepEqual(voicesForEngine('cosyvoice3'), FALLBACK_VOICES['qwen3-tts'])
})

test('parseVoiceList：只收 {voices:[{id,label}]}，缺 label 用 id；壞資料回 null', () => {
  assert.deepEqual(parseVoiceList({ engine: 'edge-tts', voices: [{ id: 'a', label: 'A 聲' }, { id: 'b' }, { label: 'x' }, null] }), [{ id: 'a', label: 'A 聲' }, { id: 'b', label: 'b' }])
  assert.equal(parseVoiceList({ voices: [] }), null)
  assert.equal(parseVoiceList(null), null)
  assert.equal(parseVoiceList({ detail: 'x' }), null)
})

test('resolveVoice：在清單內照用；不在清單時退該角色預設（若在清單）否則清單第一項', () => {
  const q = voicesForEngine('qwen3_tts'), e = voicesForEngine('edge_tts')
  assert.equal(resolveVoice('四川男聲', q, 1), '四川男聲')
  assert.equal(resolveVoice(undefined, q, 2), '沉穩男聲')
  assert.equal(resolveVoice('溫柔女聲', e, 1), e[0].id)
  assert.equal(voiceLabel('zh-TW-HsiaoChenNeural', e), e.find((v) => v.id === 'zh-TW-HsiaoChenNeural').label)
  assert.equal(voiceLabel('不存在', e), '不存在')
})

test('reconcileCastVoices：聲線不在新清單→換第一項並解除鎖定、回報角色名；在清單的不動（含鎖定）', () => {
  const e = voicesForEngine('edge_tts')
  const cast = [
    { id: 'cast-1', name: '小雨', head: '', sheet: '', enabled: true, voice: '溫柔女聲', voiceLocked: true },
    { id: 'cast-2', name: '阿哲', head: '', sheet: '', enabled: true, voice: e[1].id, voiceLocked: true },
  ]
  const r = reconcileCastVoices(cast, e)
  assert.equal(r.cast[0].voice, e[0].id)
  assert.equal(r.cast[0].voiceLocked, false)
  assert.deepEqual(r.cast[1], cast[1])
  assert.deepEqual(r.changed, ['小雨'])
  assert.equal(reconcileCastVoices(r.cast, e).cast, r.cast, '沒變就回同一個陣列（避免多餘重繪）')
})

test('workspace：角色鎖定狀態存讀往返', () => {
  const snap = buildWorkspaceSnapshot({ idea: 'x', shots: [{ id: 'shot-1', shot_no: 1, narration: 'a', visual: '', durationSec: 5, selected: true }], dialogues: {}, confirmed: {}, inherit: {}, seeds: {}, skillPrompts: {}, shotScenes: {}, scenes: [], shotMedia: {},
    cast: [{ id: 'cast-1', name: '小雨', head: '', sheet: '', enabled: true, voice: 'zh-TW-HsiaoChenNeural', voiceLocked: true }, { id: 'cast-2', name: '阿哲', head: '', sheet: '', enabled: true, voice: '沉穩男聲' }] })
  const back = parseWorkspace(JSON.parse(JSON.stringify(snap)), () => '知性女聲')
  assert.equal(back.cast[0].voiceLocked, true)
  assert.equal(back.cast[0].voice, 'zh-TW-HsiaoChenNeural')
  assert.equal(!!back.cast[1].voiceLocked, false)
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
  const server = await createServer({ configFile: false, root: rootDir, plugins: [react()], cacheDir: '.tmp/vite-voicesync-tests', server: { middlewareMode: true, hmr: false, ws: false, watch: null } })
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
const modelBody = (selectedTts) => ({ revision: 2, capabilities: ['llm', 'image', 'video', 'tts', 'upscale', 'music'].map((k) => ({
  capability: k, selected: k === 'tts' ? selectedTts : null,
  options: k === 'tts' ? [{ id: 'qwen3_tts', name: 'Qwen3-TTS（本機 8190）', available: true, note: '' }, { id: 'indextts2', name: 'IndexTTS-2', available: true, note: '' }, { id: 'edge_tts', name: 'Edge-TTS（微軟免費）', available: true, note: '' }]
    : [{ id: `${k}-a`, name: `${k} A`, available: true, note: '' }],
})) })
const EDGE_BACKEND = { engine: 'edge-tts', voices: [{ id: 'zh-TW-HsiaoChenNeural', label: '曉臻・台灣女聲（Edge）' }, { id: 'zh-TW-YunJheNeural', label: '雲哲・台灣男聲（Edge）' }] }
const castSelects = () => [...document.querySelectorAll('[data-testid="cast-card"] .dc-cast-voice select')]

test('頁面：模型頁選 Edge-TTS → 呼叫 tts-voices?engine=edge_tts，角色聲線下拉換成後端清單、舊聲線自動切第一項', async () => {
  const asked = []
  let selected = ['qwen3_tts']
  const h = await harness(status(async (url, init) => {
    if (url.includes('/model-selection')) { selected = ['edge_tts']; return Response.json(modelBody(selected)) }
    if (url.includes('/model-options')) return Response.json(modelBody(selected))
    if (url.includes('/lora-settings/')) return Response.json({ settings: null })
    if (url.includes('/tts-voices')) { asked.push(url); return new URL(url, 'http://x').searchParams.get('engine') === 'edge_tts' ? Response.json(EDGE_BACKEND) : new Response('{}', { status: 404 }) }
    return new Response('{}', { status: 404 })
  }))
  try {
    await mountPage(h)
    await wait(150)
    assert.ok(castSelects().length >= 1)
    assert.ok([...castSelects()[0].options].some((o) => o.value === '知性女聲'), 'Qwen3 後端 404 時用內建清單')
    await click(h.dom, document.querySelector('[data-testid="lock-voice"]'))
    assert.equal(castSelects()[0].disabled, true, '先鎖定 Qwen3 聲線')
    await click(h.dom, document.querySelector('[data-testid="view-models"]'))
    await wait(100)
    await setValue(h.dom, document.querySelector('select[data-capability="tts"]'), 'edge_tts', 'change')
    await click(h.dom, document.querySelector('[data-testid="save-model-tts"]'))  // W4363：模組需明確儲存
    await wait(150)
    await click(h.dom, document.querySelector('[data-testid="view-drama"]'))
    await wait(200)
    assert.ok(asked.some((u) => /tts-voices\?engine=edge_tts/.test(u)), '帶 engine 參數')
    const sel = castSelects()[0]
    assert.deepEqual([...sel.options].map((o) => o.value), ['zh-TW-HsiaoChenNeural', 'zh-TW-YunJheNeural'], '有後端回應就 100% 用後端清單')
    assert.equal(sel.value, 'zh-TW-HsiaoChenNeural')
    assert.equal(sel.disabled, false, '舊聲線不在新清單：自動解除鎖定')
    assert.equal(document.querySelector('[data-testid="lock-voice"]').getAttribute('aria-pressed'), 'false')
    assert.match(document.querySelector('[data-testid="voice-note"]').textContent, /曉臻・[台臺]灣女聲（Edge）/)
  } finally { await h.cleanup() }
})

test('頁面：鎖定聲線 → 下拉 disabled、顯示已鎖定；台詞顯示「沿用角色 1 已鎖定：…」並以同 voice＋engine 送 dialogue-audio；鎖定寫進 workspace', async () => {
  const dlg = [], puts = []
  const h = await harness(status(async (url, init) => {
    if (url.includes('/model-options')) return Response.json(modelBody(['edge_tts']))
    if (url.includes('/tts-voices')) return Response.json(EDGE_BACKEND)
    if (url.includes('/dialogue-audio/35')) { dlg.push(JSON.parse(init.body)); return Response.json({ url: '/static/generated/director/p35/d.wav' }) }
    if (url.includes('/workspace/35')) { if (init?.method === 'PUT') puts.push(JSON.parse(init.body)); return new Response('{}', { status: 404 }) }
    return new Response('{}', { status: 404 })
  }))
  try {
    await mountPage(h)
    await wait(200)
    const card = document.querySelector('[data-testid="cast-card"]')
    await setValue(h.dom, card.querySelector('.dc-cast-voice select'), 'zh-TW-YunJheNeural', 'change')
    const lock = card.querySelector('[data-testid="lock-voice"]')
    assert.match(lock.textContent, /鎖定聲線/)
    assert.equal(lock.getAttribute('aria-pressed'), 'false')
    await click(h.dom, lock)
    assert.match(lock.textContent, /已鎖定/)
    assert.equal(lock.getAttribute('aria-pressed'), 'true')
    assert.equal(card.querySelector('.dc-cast-voice select').disabled, true, '鎖定後下拉鎖住')
    await click(h.dom, document.querySelector('[data-testid="add-line"]'))
    const line = document.querySelector('[data-testid="dialogue-line"]')
    assert.match(line.querySelector('[data-testid="line-voice"]').textContent, /沿用角色 1 已鎖定：雲哲・台灣男聲（Edge）/)
    await setValue(h.dom, line.querySelector('[data-testid="line-text"]'), '好久不見')
    await click(h.dom, line.querySelector('[data-testid="line-commit"]'))
    await wait(150)
    assert.equal(dlg.length, 1)
    assert.equal(dlg[0].voice, 'zh-TW-YunJheNeural')
    assert.equal(dlg[0].tts_engine, 'edge_tts')
    await wait(700)
    const last = puts.at(-1)?.workspace ?? puts.at(-1)
    assert.ok(last, '有自動存檔')
    assert.equal(last.cast[0].voiceLocked, true)
    assert.equal(last.cast[0].voice, 'zh-TW-YunJheNeural')
    await click(h.dom, lock)
    assert.equal(card.querySelector('.dc-cast-voice select').disabled, false, '再按解除鎖定')
  } finally { await h.cleanup() }
})

test('頁面：自動拆鏡完成後自動貼合角色鎖臉圖（跳過空鏡），提示列告知', async () => {
  const gen = { shots: [{ narration: '近景：小雨抬頭看門口', dialogues: [] }, { narration: '空鏡：雨夜街景，無人', dialogues: [] }, { narration: '中景：阿哲推門', dialogues: [] }] }
  const h = await harness(status(async (url) => {
    if (url.includes('/generate-script')) return Response.json(gen)
    return new Response('{}', { status: 404 })
  }))
  try {
    await mountPage(h)
    await wait(150)
    await setValue(h.dom, document.querySelector('#dc-script'), '雨夜便利店的相遇')
    await click(h.dom, document.querySelector('[data-testid="auto-shot"]'))
    await wait(200)
    const cards = [...document.querySelectorAll('[data-testid="shot-card"]')]
    assert.equal(cards.length, 3)
    const badges = cards.map((c) => c.querySelectorAll('[data-testid="auto-badge"]').length)
    assert.ok(badges[0] >= 1, '鏡 1 自動貼上角色圖')
    assert.equal(badges[1], 0, '空鏡不貼')
    assert.ok(badges[2] >= 1)
    assert.match(document.body.textContent, /已自動貼合角色圖 2 鏡/)
  } finally { await h.cleanup() }
})

test('頁面：還原已鎖定的 Edge 聲線時，模型設定晚到也不會被預設引擎清單沖掉或解鎖', async () => {
  const { buildWorkspaceSnapshot: snap } = await import('../src/lib/directorV11.ts')
  const saved = { workspace: snap({ idea: 'x', shots: [{ id: 'shot-1', shot_no: 1, narration: '近景：小雨', visual: '', durationSec: 5, selected: true }], dialogues: {}, confirmed: {}, inherit: {}, seeds: {}, skillPrompts: {}, shotScenes: {}, scenes: [], shotMedia: {},
    cast: [{ id: 'cast-1', name: '小雨', head: '', sheet: '', enabled: true, voice: 'zh-TW-YunJheNeural', voiceLocked: true }] }) }
  const h = await harness(status(async (url) => {
    if (url.includes('/model-options')) { await new Promise((r) => setTimeout(r, 250)); return Response.json(modelBody(['edge_tts'])) }
    if (url.includes('/tts-voices')) return new URL(url, 'http://x').searchParams.get('engine') === 'edge_tts' ? Response.json(EDGE_BACKEND) : Response.json({ engine: 'indextts2', voices: [{ id: '知性女聲', label: '知性女聲' }] })
    if (url.includes('/workspace/35')) return Response.json(saved)
    return new Response('{}', { status: 404 })
  }))
  try {
    await mountPage(h)
    await wait(500)
    const sel = castSelects()[0]
    assert.equal(sel.value, 'zh-TW-YunJheNeural', '聲線保留')
    assert.equal(sel.disabled, true, '仍鎖定')
    assert.equal(document.querySelector('[data-testid="voice-note"]'), null, '沒有誤報換聲線')
  } finally { await h.cleanup() }
})

test('parseTtsAvailable：available:false→false；缺欄位或 true→true（舊後端相容）', () => {
  assert.equal(parseTtsAvailable({ engine: 'qwen3-tts', voices: [{ id: 'a' }], available: false }), false)
  assert.equal(parseTtsAvailable({ engine: 'qwen3-tts', voices: [{ id: 'a' }], available: true }), true)
  assert.equal(parseTtsAvailable({ engine: 'qwen3-tts', voices: [{ id: 'a' }] }), true, '舊後端無 available 欄位：不誤判離線')
  assert.equal(parseTtsAvailable(null), true)
})

test('頁面：TTS 未啟動（available:false）→ 聲線下拉顯示「TTS 未啟動」並停用，試聽與鎖定停用', async () => {
  const h = await harness(status(async (url) => {
    if (url.includes('/model-options')) return Response.json(modelBody(['qwen3_tts']))
    if (url.includes('/tts-voices')) return Response.json({ engine: 'qwen3-tts', voices: [{ id: 'Vivian', label: '知性女聲（Vivian）' }], available: false })
    return new Response('{}', { status: 404 })
  }))
  try {
    await mountPage(h)
    await wait(200)
    const card = document.querySelector('[data-testid="cast-card"]')
    assert.ok(card, '有角色卡')
    const sel = card.querySelector('.dc-cast-voice select')
    assert.equal(sel.disabled, true, 'TTS 未啟動時下拉停用')
    assert.equal([...sel.options].map((o) => o.textContent).join('|'), 'TTS 未啟動', '下拉只顯示「TTS 未啟動」')
    assert.match(document.querySelector('[data-testid="tts-offline-note"]').textContent, /TTS 未啟動/, '誠實提示')
    const lock = card.querySelector('[data-testid="lock-voice"]')
    assert.equal(lock.disabled, true, '鎖定停用')
    const preview = card.querySelector('[data-testid="preview-voice"]')
    assert.ok(!preview || preview.disabled === true, '試聽停用')
  } finally { await h.cleanup() }
})
