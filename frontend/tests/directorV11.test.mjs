// W4179 導演台 V11：GET/PUT /workspace/{pid} 完整還原與自動儲存；TTS 引擎帶入試聽與台詞合成。
import assert from 'node:assert/strict'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { JSDOM } from 'jsdom'
import { buildWorkspaceSnapshot, parseWorkspace, withStatusVideos } from '../src/lib/directorV11.ts'

const voice = (s) => ['知性女聲', '沉穩男聲', '溫柔女聲'][s - 1]
const state = () => ({
  idea: '雨夜便利店重逢',
  shots: [{ id: 'shot-1', shot_no: 1, narration: '近景：小雨抬頭', visual: '', durationSec: 6, selected: true, shotSize: 'medium_close', cameraAngle: 'eye_level', cameraMovement: 'push_in' },
    { id: 'shot-2', shot_no: 2, narration: '阿哲推門', visual: '', durationSec: 5, selected: false }],
  dialogues: { 'shot-1': [{ roleSlot: 1, text: '歡迎光臨', emotion: '開心', voice: '知性女聲', busy: true, note: 'x' }], gone: [{ roleSlot: 1, text: 'x' }] },
  confirmed: { 'shot-1': true }, inherit: { 'shot-2': true }, seeds: { 'shot-1': 20261230 }, skillPrompts: { 'shot-1': '冷色霓虹' },
  shotScenes: { 'shot-1': { slot: 1, reverse: true } },
  cast: [{ id: 'cast-1', name: '小雨', head: '/static/h.png', sheet: 'blob:x', enabled: true, voice: '溫柔女聲' }],
  scenes: [{ slot: 1, name: '便利店', lighting: '雨夜霓虹', main: '/static/s1.png', reverse: 'blob:y' }, { slot: 2, name: '', lighting: '自然日景', main: '', reverse: '' }, { slot: 3, name: '', lighting: '自然日景', main: '', reverse: '' }],
  shotMedia: { 'shot-1': [{ id: 'a1', kind: 'audio', url: '/static/d1.wav', origin: 'manual', label: '角色1台詞', dialogueSlot: 1 }, { id: 'b', kind: 'audio', url: 'blob:z', origin: 'manual', label: '' }, { id: 's', kind: 'image', url: '/static/s1.png', origin: 'scene_auto', label: '場景 1' }] },
  noSubtitles: false, musicUrl: 'blob:m', musicName: 'bgm.mp3',
})

test('buildWorkspaceSnapshot：BRIEF 欄位齊全、只存 /static、不存 busy/note 與已刪鏡頭', () => {
  const w = buildWorkspaceSnapshot(state())
  assert.deepEqual(w.shots[0], { id: 'shot-1', shot_no: 1, narration: '近景：小雨抬頭', duration_s: 6, shot_size: 'medium_close', camera_angle: 'eye_level', camera_move: 'push_in', selected: true, confirmed: true, inherit_prev: false, seed: 20261230, seed_locked: true, scene_slot: 1, include_reverse: true, skill_prompt: '冷色霓虹' })
  assert.deepEqual([w.shots[1].seed_locked, w.shots[1].inherit_prev, w.shots[1].scene_slot], [false, true, 0])
  assert.deepEqual(w.dialogues, { 'shot-1': [{ roleSlot: 1, text: '歡迎光臨', emotion: '開心', voice: '知性女聲' }] })
  assert.equal(w.cast[0].sheet, '')
  assert.equal(w.scenes[0].reverse, '')
  assert.deepEqual(w.shotMedia['shot-1'].map((i) => [i.url, i.source]), [['/static/d1.wav', 'manual'], ['/static/s1.png', 'scene_auto']])
  assert.deepEqual([w.musicUrl, w.musicName, w.noSubtitles, w.idea], ['', '', false, '雨夜便利店重逢'])
})

test('parseWorkspace：快照往返還原全部欄位；接受 {workspace} 包裝', () => {
  const r = parseWorkspace({ workspace: buildWorkspaceSnapshot(state()) }, voice)
  assert.equal(r.idea, '雨夜便利店重逢')
  assert.deepEqual(r.shots.map((s) => [s.id, s.narration, s.durationSec, s.selected, s.shotSize, s.cameraMovement]), [['shot-1', '近景：小雨抬頭', 6, true, 'medium_close', 'push_in'], ['shot-2', '阿哲推門', 5, false, undefined, undefined]])
  assert.deepEqual(r.shots[0].manualFields, ['shotSize', 'cameraAngle', 'cameraMovement'], '還原的鏡位不被預填覆蓋')
  assert.deepEqual(r.dialogues['shot-1'], [{ roleSlot: 1, text: '歡迎光臨', emotion: '開心', voice: '知性女聲' }])
  assert.deepEqual([r.confirmed, r.inherit, r.seeds, r.skillPrompts], [{ 'shot-1': true }, { 'shot-2': true }, { 'shot-1': 20261230 }, { 'shot-1': '冷色霓虹' }])
  assert.deepEqual(r.shotScenes, { 'shot-1': { slot: 1, reverse: true } })
  assert.deepEqual([r.cast[0].name, r.cast[0].head, r.cast[0].voice], ['小雨', '/static/h.png', '溫柔女聲'])
  assert.deepEqual([r.scenes[0].name, r.scenes[0].lighting, r.scenes[0].main], ['便利店', '雨夜霓虹', '/static/s1.png'])
  assert.deepEqual(r.shotMedia['shot-1'].map((i) => [i.origin, i.dialogueSlot]), [['manual', 1], ['scene_auto', undefined]])
  assert.equal(r.noSubtitles, false)
})

test('parseWorkspace：空工作台／壞資料回 null；以鏡號為鍵的台詞、source 欄位、缺聲線補預設', () => {
  for (const bad of [null, {}, { workspace: {} }, { workspace: { shots: [] } }, 'x']) assert.equal(parseWorkspace(bad, voice), null)
  const r = parseWorkspace({ shots: [{ shot_no: 3, narration: 'n' }], dialogues: { 3: [{ role_slot: 2, text: '嗨', emotion: '亂' }, { roleSlot: 9, text: 'x' }] }, shotMedia: { 3: [{ kind: 'image', url: '/static/a.png', source: 'character_auto' }, { kind: 'audio', url: 'blob:x' }] } }, voice)
  assert.deepEqual(r.dialogues['shot-3'], [{ roleSlot: 2, text: '嗨', emotion: '平靜', voice: '沉穩男聲' }])
  assert.deepEqual(r.shotMedia['shot-3'].map((i) => [i.url, i.origin]), [['/static/a.png', 'character_auto']])
  assert.equal(r.cast, null)
})

test('withStatusVideos：還原後保留 status 最新成果影片', () => {
  const out = withStatusVideos([{ id: 'a', shot_no: 1 }, { id: 'b', shot_no: 2 }], [{ shot_no: 2, url: '/static/v2.mp4' }])
  assert.deepEqual(out.map((s) => s.videoUrl), [undefined, '/static/v2.mp4'])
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
  const server = await createServer({ configFile: false, root: rootDir, plugins: [react()], cacheDir: '.tmp/vite-v11-tests', server: { middlewareMode: true, hmr: false, ws: false, watch: null } })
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

const ws = () => ({ workspace: buildWorkspaceSnapshot({ ...state(),
  shots: [{ id: 'shot-1', shot_no: 1, narration: '近景：小雨抬頭看門口', visual: '', durationSec: 6, selected: true, shotSize: 'medium_close' },
    { id: 'shot-2', shot_no: 2, narration: '阿哲推門進來', visual: '', durationSec: 5, selected: true }],
  dialogues: { 'shot-1': [{ roleSlot: 1, text: '歡迎光臨', emotion: '開心' }, { roleSlot: 2, text: '老樣子', emotion: '緊張低語' }] },
  cast: [{ id: 'cast-1', name: '小雨', head: '/static/generated/director/p35/role1_head.png', sheet: '', enabled: true, voice: '溫柔女聲' }, { id: 'cast-2', name: '阿哲', head: '', sheet: '', enabled: true, voice: '四川男聲' }],
}) })
const modelBody = (selectedTts) => ({ revision: 2, capabilities: ['llm', 'image', 'video', 'tts', 'upscale', 'music'].map((k) => ({
  capability: k, selected: k === 'tts' ? selectedTts : null,
  options: k === 'tts' ? [{ id: 'qwen3_tts', name: 'Qwen3-TTS（本機 8190）', available: true, note: '' }, { id: 'indextts2', name: 'IndexTTS-2', available: true, note: '' }, { id: 'edge_tts', name: 'Edge-TTS（微軟免費）', available: true, note: '' }]
    : [{ id: `${k}-a`, name: `${k} A`, available: true, note: '' }],
})) })

test('V11 載入：GET /workspace 完整還原腳本、獨立台詞＋情緒、角色、場景、音訊 1、Seed；保留 status 影片', async () => {
  const puts = []
  const h = await harness(async (url, init) => {
    url = String(url)
    if (url.includes('/director-workflow/status/')) return Response.json({ ...statusBody, shots: [{ shot_no: 2, url: '/static/generated/director/p35/shot_2.mp4' }] })
    if (url.includes('/director-workflow/workspace/35')) { if (init?.method === 'PUT') { puts.push(JSON.parse(init.body)); return Response.json({ ok: true }) } return Response.json(ws()) }
    return new Response('{}', { status: 404 })
  })
  try {
    await mountPage(h)
    await wait(200)
    assert.equal(document.querySelector('#dc-script').value, '雨夜便利店重逢')
    const cards = [...document.querySelectorAll('[data-testid="shot-card"]')]
    assert.deepEqual(cards.map((c) => c.querySelector('.dc-card-text').value), ['近景：小雨抬頭看門口', '阿哲推門進來'])
    const lines = [...cards[0].querySelectorAll('[data-testid="dialogue-line"]')]
    assert.deepEqual(lines.map((l) => [l.querySelector('[data-testid="line-text"]').value, l.querySelector('[data-testid="line-emotion"]').value]), [['歡迎光臨', '開心'], ['老樣子', '緊張低語']])
    assert.equal(cards[0].querySelector('[data-testid="seed-value"]').value, '20261230')
    assert.match(cards[0].querySelector('[data-testid$="-audio"]').textContent, /音訊1·角色1/)
    assert.equal(cards[1].querySelector('video')?.getAttribute('src'), '/static/generated/director/p35/shot_2.mp4', '保留 status 影片')
    const cast = [...document.querySelectorAll('[data-testid="cast-card"]')].map((c) => c.textContent)
    assert.ok(cast[0].includes('小雨') && cast[1].includes('阿哲'))
    await click(h.dom, document.querySelector('[data-testid="tab-scenes"]'))
    assert.match(document.querySelector('[data-testid="scene-card"]').textContent, /便利店/)
    assert.match(document.querySelector('[data-testid="scene-card"]').textContent, /雨夜霓虹/)
    await wait(800)
    assert.equal(puts.length, 0, '只還原不重存')
  } finally { await h.cleanup() }
})

test('V11 自動儲存：改腳本 600ms 防抖後 PUT 整份快照，摘要列顯示已儲存', async () => {
  const puts = []
  const h = await harness(status(async (url, init) => {
    if (url.includes('/director-workflow/workspace/35')) { if (init?.method === 'PUT') { puts.push(JSON.parse(init.body)); return Response.json({ ok: true }) } return Response.json(ws()) }
    return new Response('{}', { status: 404 })
  }))
  try {
    await mountPage(h)
    await wait(200)
    const card = document.querySelector('[data-testid="shot-card"]')
    await setValue(h.dom, card.querySelector('.dc-card-text'), '特寫：小雨的眼神')
    await setValue(h.dom, card.querySelector('.dc-card-text'), '特寫：小雨的眼神閃爍')
    await wait(200)
    assert.equal(puts.length, 0, '防抖期間不送')
    await wait(700)
    assert.equal(puts.length, 1, '連續修改只送一次')
    const snap = puts[0].workspace ?? puts[0]
    assert.equal(snap.shots[0].narration, '特寫：小雨的眼神閃爍')
    assert.deepEqual(snap.dialogues['shot-1'].map((l) => l.text), ['歡迎光臨', '老樣子'])
    assert.equal(snap.cast[1].name, '阿哲')
    assert.match(document.querySelector('[data-testid="prep-summary"]').textContent, /已儲存/)
  } finally { await h.cleanup() }
})

test('V11 舊後端：GET /workspace 404 不崩潰、保留範例；PUT 失敗顯示儲存失敗', async () => {
  const h = await harness(status(async (url, init) => {
    if (url.includes('/director-workflow/workspace/')) return init?.method === 'PUT' ? new Response('x', { status: 500 }) : new Response('{}', { status: 404 })
    return new Response('{}', { status: 404 })
  }))
  try {
    await mountPage(h)
    await wait(150)
    assert.ok(document.querySelectorAll('[data-testid="shot-card"]').length >= 1)
    await setValue(h.dom, document.querySelector('.dc-card-text'), '改一下')
    await wait(800)
    assert.match(document.querySelector('[data-testid="prep-summary"]').textContent, /儲存失敗/)
  } finally { await h.cleanup() }
})

test('V11 TTS：選定的引擎帶進 dialogue-audio 與 tts-preview（422 降級去 tts_engine）', async () => {
  const dlg = []
  const prev = []
  const h = await harness(status(async (url, init) => {
    if (url.includes('/model-options')) return Response.json(modelBody(['edge_tts']))
    if (url.includes('/dialogue-audio/35')) { const b = JSON.parse(init.body); dlg.push(b); return 'tts_engine' in b && dlg.length === 1 ? new Response('{"detail":"x"}', { status: 422, headers: { 'Content-Type': 'application/json' } }) : Response.json({ url: '/static/generated/director/p35/d.wav' }) }
    if (url.includes('/tts-preview')) { prev.push(JSON.parse(init.body)); return new Response(new Uint8Array([1, 2, 3]), { headers: { 'Content-Type': 'audio/wav' } }) }
    return new Response('{}', { status: 404 })
  }))
  try {
    await mountPage(h)
    await wait(150)
    const card = document.querySelector('[data-testid="shot-card"]')
    await click(h.dom, card.querySelector('[data-testid="add-line"]'))
    const line = card.querySelector('[data-testid="dialogue-line"]')
    await setValue(h.dom, line.querySelector('[data-testid="line-text"]'), '你好')
    await click(h.dom, line.querySelector('[data-testid="line-commit"]'))
    await wait()
    assert.equal(dlg[0].tts_engine, 'edge_tts')
    assert.equal('tts_engine' in dlg[1], false, '422 後去掉 tts_engine 重試')
    assert.equal(dlg[1].emotion, '平靜', '只降級 tts_engine，情緒保留')
    await click(h.dom, document.querySelector('[data-testid="preview-voice"]'))
    await wait()
    assert.equal(prev[0]?.tts_engine, 'edge_tts')
  } finally { await h.cleanup() }
})

test('V11 模型頁：TTS 下拉列出後端全部引擎', async () => {
  const h = await harness(status(async (url) => url.includes('/model-options') ? Response.json(modelBody(['qwen3_tts'])) : new Response('{}', { status: 404 })))
  try {
    await mountPage(h, 'models')
    await wait(150)
    const sel = document.querySelector('select[data-capability="tts"]')
    assert.deepEqual([...sel.options].map((o) => o.textContent), ['Qwen3-TTS（本機 8190）', 'IndexTTS-2', 'Edge-TTS（微軟免費）'])
    assert.equal(sel.value, 'qwen3_tts')
  } finally { await h.cleanup() }
})
