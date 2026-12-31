// W4155 導演台 V5 黃金三角：H3 逐鏡提示詞護欄、獨立台詞→音訊 1/2/3、繼承上鏡尾幀、極簡底部列。
import assert from 'node:assert/strict'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { JSDOM } from 'jsdom'
import { formatH3ShotPrompt, placeDialogueAudio, dialogueBadge, placeholderWav } from '../src/lib/directorV5.ts'

const img = (n, origin = 'manual') => ({ id: `i${n}`, kind: 'image', url: `/static/i${n}.png`, origin, label: `圖${n}` })
const dlg = (slot) => ({ id: `dlg-${slot}`, kind: 'audio', url: `/static/d${slot}.wav`, origin: 'manual', label: `台詞${slot}`, dialogueSlot: slot })
const aud = (n) => ({ id: `a${n}`, kind: 'audio', url: `/static/a${n}.wav`, origin: 'manual', label: `音${n}` })
const vid = (n) => ({ id: `v${n}`, kind: 'video', url: `/static/v${n}.mp4`, origin: 'manual', label: `影${n}` })
const cast = [
  { slot: 1, name: '角色 1', urls: ['/static/i1.png'], traits: '短髮綠背心' },
  { slot: 2, name: '角色 2', urls: ['/static/i2.png'], traits: '長髮白外套' },
]

test('placeDialogueAudio: 角色 1/2/3 依序排在音訊列前段，同角色重算會覆蓋不堆疊', () => {
  let items = [aud(9)]
  items = placeDialogueAudio(items, dlg(2)).items
  items = placeDialogueAudio(items, dlg(1)).items
  assert.deepEqual(items.filter((i) => i.kind === 'audio').map((i) => i.id), ['dlg-1', 'dlg-2', 'a9'])
  const again = placeDialogueAudio(items, { ...dlg(1), id: 'dlg-1b', url: '/static/new.wav' })
  assert.ok(again.ok)
  assert.deepEqual(again.items.filter((i) => i.kind === 'audio').map((i) => i.id), ['dlg-1b', 'dlg-2', 'a9'])
  assert.equal(dialogueBadge(again.items, again.items.find((i) => i.id === 'dlg-2')), '音訊2·角色2')
})

test('placeDialogueAudio: 音訊已滿 3（非同角色）或總數 12 時拒絕並給理由', () => {
  const full = [aud(1), aud(2), aud(3)]
  const r = placeDialogueAudio(full, dlg(1))
  assert.equal(r.ok, false)
  assert.match(r.reason, /3/)
  assert.equal(r.items.length, 3)
  const replace = placeDialogueAudio([dlg(1), aud(2), aud(3)], { ...dlg(1), id: 'x', url: '/static/x.wav' })
  assert.equal(replace.ok, true, '覆蓋同角色不算新增')
})

test('formatH3ShotPrompt: 結構化逐鏡格式含 Picture 對應與防搶話（台詞綁定角色與外觀）', () => {
  const p = formatH3ShotPrompt({ shotNo: 2, narration: '店員抬頭微笑', media: [img(1, 'character_auto'), img(2, 'character_auto'), dlg(2)], cast, dialogues: [{ roleSlot: 2, text: '歡迎光臨' }] })
  assert.match(p, /\[Shot 2\]/)
  assert.match(p, /店員抬頭微笑/)
  assert.match(p, /<Picture 1>.*character 1/)
  assert.match(p, /<Picture 2>.*character 2/)
  assert.match(p, /character 2 in <Picture 2> to <Audio 1> only/)
  assert.doesNotMatch(p, /歡迎光臨|長髮白外套/)
  assert.match(p, /Keep all other mouths closed/)
  assert.doesNotMatch(p, /<Video/)
})

test('formatH3ShotPrompt: 有影片 1 白模時寫入防塑膠污染護欄；無則不寫', () => {
  const p = formatH3ShotPrompt({ shotNo: 1, narration: '跟拍', media: [img(1), vid(1)], cast, dialogues: [] })
  assert.match(p, /Use <Video 1> for blocking and camera movement only/)
  assert.match(p, /Ignore blockout materials/)
  assert.match(p, /use image references/)
  assert.match(p, /cinematic realism/)
  assert.doesNotMatch(formatH3ShotPrompt({ shotNo: 1, narration: '跟拍', media: [img(1)], cast, dialogues: [] }), /blockout materials/)
})

test('formatH3ShotPrompt: 繼承上鏡尾幀只在開啟時寫入首幀接續', () => {
  const base = { shotNo: 3, narration: '轉身', media: [], cast, dialogues: [] }
  assert.match(formatH3ShotPrompt({ ...base, inheritPrev: true }), /Match the previous final frame/)
  assert.doesNotMatch(formatH3ShotPrompt(base), /previous final frame/)
})

test('formatH3ShotPrompt: 台詞角色沒放圖時仍綁角色名，不亂指 Picture', () => {
  const p = formatH3ShotPrompt({ shotNo: 1, narration: 'x', media: [dlg(1)], cast, dialogues: [{ roleSlot: 1, text: '嗨' }] })
  assert.match(p, /character 1 to <Audio 1> only/)
  assert.doesNotMatch(p, /<Picture/)
})

test('W4195 formatH3ShotPrompt: 有場景定稿圖時併入防白底護欄；無場景圖不寫', () => {
  const scene = { id: 'sc1', kind: 'image', url: '/static/sc1.png', origin: 'scene_auto', label: '場景 1 雨夜街' }
  const withScene = formatH3ShotPrompt({ shotNo: 2, narration: '近景特寫', media: [img(1, 'character_auto'), scene], cast, dialogues: [] })
  assert.match(withScene, /No plain white or gray backdrop/)
  assert.match(withScene, /even in close-ups/)
  assert.match(withScene, /Keep the reference environment/)
  const noScene = formatH3ShotPrompt({ shotNo: 2, narration: '近景特寫', media: [img(1, 'character_auto')], cast, dialogues: [] })
  assert.doesNotMatch(noScene, /No plain white or gray backdrop/)
  // 場景圖存在時護欄只寫一次（不隨 main+reverse 重複堆疊）
  const twoScene = formatH3ShotPrompt({ shotNo: 2, narration: 'x', media: [scene, { ...scene, id: 'sc2', url: '/static/sc2.png' }], cast, dialogues: [] })
  assert.equal(twoScene.split('No plain white or gray backdrop').length - 1, 1)
})

test('placeholderWav: 產出合法 RIFF/WAVE 標頭', () => {
  const b = placeholderWav(0.2)
  assert.equal(String.fromCharCode(...b.slice(0, 4)), 'RIFF')
  assert.equal(String.fromCharCode(...b.slice(8, 12)), 'WAVE')
  assert.equal(new DataView(b.buffer).getUint32(4, true), b.length - 8)
})

// ───────── jsdom 實際渲染 ─────────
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
  const server = await createServer({ configFile: false, root: rootDir, plugins: [react()], cacheDir: '.tmp/vite-v5-tests', server: { middlewareMode: true, hmr: false, ws: false, watch: null } })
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

async function mountPage(h) {
  const { default: Page } = await h.server.ssrLoadModule('/src/features/director-console/DirectorConsolePage.tsx')
  const { I18nProvider } = await h.server.ssrLoadModule('/src/i18n/index.ts')
  const { MemoryRouter, Routes, Route } = await import('react-router-dom')
  await act(async () => h.root.render(createElement(MemoryRouter, { initialEntries: ['/drama/projects/35/director-console'] },
    createElement(I18nProvider, null, createElement(Routes, null, createElement(Route, { path: '/drama/projects/:projectId/director-console', element: createElement(Page) }))))))
  await act(async () => { await new Promise((r) => setTimeout(r, 120)) })
}

const statusBody = { generated: [1, 2], assembled_url: null, assembled_stale: false, character_refs: ['/static/g/head.png'] }
const status = (extra) => async (url, init) => {
  if (String(url).includes('/director-workflow/status/')) return Response.json(statusBody)
  return extra ? extra(String(url), init) : new Response('{}', { status: 404 })
}
const setValue = (dom, el, value, type = 'input') => act(async () => {
  const proto = el.tagName === 'TEXTAREA' ? dom.window.HTMLTextAreaElement.prototype : el.tagName === 'SELECT' ? dom.window.HTMLSelectElement.prototype : dom.window.HTMLInputElement.prototype
  Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, value)
  el.dispatchEvent(new dom.window.Event(type, { bubbles: true }))
})
const wait = (ms = 80) => act(async () => { await new Promise((r) => setTimeout(r, ms)) })

test('V5 頁面：台詞確定後呼叫 dialogue-audio 並自動塞進音訊 1，帶角色徽章', async () => {
  const calls = []
  const h = await harness(status((url, init) => {
    calls.push([url, init?.body])
    if (url.includes('/director-workflow/dialogue-audio/35')) return Response.json({ url: '/static/generated/director/p35/dlg1.wav' })
    return new Response('{}', { status: 404 })
  }))
  try {
    await mountPage(h)
    const card = document.querySelector('[data-testid="shot-card"]')
    await click(h.dom, card.querySelector('[data-testid="add-line"]'))
    await setValue(h.dom, card.querySelector('[data-testid="line-text"]'), '歡迎光臨')
    await click(h.dom, card.querySelector('[data-testid="line-commit"]'))
    await wait()
    const sent = calls.find(([u]) => u.includes('dialogue-audio'))
    assert.ok(sent, 'called backend')
    const body = JSON.parse(sent[1])
    assert.deepEqual([body.shot_no, body.role_slot, body.text], [1, 1, '歡迎光臨'])
    assert.equal(typeof body.voice, 'string')
    const audioRow = card.querySelector('[data-testid="media-row-1-audio"]')
    assert.match(audioRow.textContent, /音訊 1\/3/)
    assert.match(audioRow.textContent, /音訊1·角色1/)
  } finally { await h.cleanup() }
})

test('V5 頁面：選角色 2 送 role_slot=2，徽章標角色2', async () => {
  const calls = []
  const h = await harness(status((url, init) => {
    calls.push([url, init?.body])
    if (url.includes('/director-workflow/dialogue-audio/35')) return Response.json({ url: '/static/generated/director/p35/dlg2.wav' })
    return new Response('{}', { status: 404 })
  }))
  try {
    await mountPage(h)
    await click(h.dom, document.querySelector('[data-testid="add-cast"]'))
    const card = document.querySelector('[data-testid="shot-card"]')
    await click(h.dom, card.querySelector('[data-testid="add-line"]'))
    await setValue(h.dom, card.querySelector('[data-testid="dialogue-line"] select'), '2', 'change')
    await setValue(h.dom, card.querySelector('[data-testid="line-text"]'), '嗯')
    await click(h.dom, card.querySelector('[data-testid="line-commit"]'))
    await wait()
    const body = JSON.parse(calls.find(([u]) => u.includes('dialogue-audio'))[1])
    assert.equal(body.role_slot, 2)
    assert.match(card.querySelector('[data-testid="media-row-1-audio"]').textContent, /音訊1·角色2/)
  } finally { await h.cleanup() }
})

test('V5 頁面：dialogue-audio 失敗降級本地占位音檔，仍進音訊列', async () => {
  const h = await harness(status())
  try {
    await mountPage(h)
    const card = document.querySelector('[data-testid="shot-card"]')
    await click(h.dom, card.querySelector('[data-testid="add-line"]'))
    await setValue(h.dom, card.querySelector('[data-testid="line-text"]'), '你好')
    await click(h.dom, card.querySelector('[data-testid="line-commit"]'))
    await wait()
    assert.match(card.querySelector('[data-testid="media-row-1-audio"]').textContent, /音訊1·角色1/)
    assert.match(card.textContent, /本機占位/)
  } finally { await h.cleanup() }
})

test('V5 頁面：第 2 鏡起有繼承上鏡尾幀；影片列標白模預留', async () => {
  const h = await harness(status())
  try {
    await mountPage(h)
    const cards = [...document.querySelectorAll('[data-testid="shot-card"]')]
    assert.ok(cards.length >= 2)
    assert.equal(cards[0].querySelector('[data-testid="inherit-prev"]'), null, '第 1 鏡沒有')
    const inherit = cards[1].querySelector('[data-testid="inherit-prev"]')
    assert.ok(inherit)
    await click(h.dom, inherit)
    // W4161 V7：不再有手動「依 H3 格式運算」，提示詞在出片時自動組（見 directorV7 render 測試）。
    assert.equal(inherit.checked, true)
    assert.match(cards[0].querySelector('[data-testid="media-row-1-video"]').textContent, /影片 1 可放 Blender 白模走位/)
  } finally { await h.cleanup() }
})

test('V5 頁面：底部列只剩字幕、全片配樂、確認進度、組裝與預覽', async () => {
  const h = await harness(status())
  try {
    await mountPage(h)
    const bar = document.querySelector('[data-testid="global-bar"]')
    for (const label of ['配樂墊底', '音樂主導', '保留原聲', '靜音', '旁白音色', '乾跑']) assert.ok(!bar.textContent.includes(label), label)
    for (const id of ['no-subtitles', 'bgm-pick', 'confirm-progress', 'assemble', 'bar-toggle']) assert.ok(bar.querySelector(`[data-testid="${id}"]`), id)
    assert.equal(bar.querySelectorAll('select').length, 0)
    await click(h.dom, document.querySelector('[data-testid="advanced-toggle"]'))
    assert.ok(document.querySelector('[data-testid="advanced-panel"] [data-testid="plan-shots"]'), '乾跑在進階')
  } finally { await h.cleanup() }
})

test('W4160 台詞極簡：每條只有 角色＋台詞＋確定，無聲線下拉與試聽；沿用頂部角色卡鎖定聲線送出', async () => {
  const calls = []
  const h = await harness(status((url, init) => {
    calls.push([url, init?.body])
    if (url.includes('/director-workflow/dialogue-audio/35')) return Response.json({ url: '/static/generated/director/p35/dlg3.wav' })
    return new Response('{}', { status: 404 })
  }))
  try {
    await mountPage(h)
    const voiceSel = document.querySelector('[data-testid="cast-card"] select[aria-label$="聲線"]')
    assert.ok(voiceSel, '聲線在頂部角色卡選')
    const picked = [...voiceSel.options].map((o) => o.value).find((v) => v)
    await setValue(h.dom, voiceSel, picked, 'change')
    const card = document.querySelector('[data-testid="shot-card"]')
    await click(h.dom, card.querySelector('[data-testid="add-line"]'))
    const line = card.querySelector('[data-testid="dialogue-line"]')
    // W4161 V7：台詞列＝角色＋情緒＋台詞＋確定（情緒在台詞，聲線在角色卡）。
    assert.equal(line.querySelectorAll('select').length, 2, '說話角色＋情緒')
    assert.equal(line.querySelector('select[aria-label="聲線"]'), null)
    assert.equal(line.querySelector('button[aria-label="試聽"]'), null)
    await setValue(h.dom, line.querySelector('[data-testid="line-text"]'), '歡迎光臨')
    await click(h.dom, line.querySelector('[data-testid="line-commit"]'))
    await wait()
    const body = JSON.parse(calls.find(([u]) => u.includes('dialogue-audio'))[1])
    assert.equal(body.voice, picked, '用角色 1 在頂部鎖定的聲線')
    // 角色卡改聲線後，已存在的台詞確定時取用最新鎖定聲線
    const other = [...voiceSel.options].map((o) => o.value).filter((v) => v && v !== picked)[0]
    await setValue(h.dom, voiceSel, other, 'change')
    await click(h.dom, line.querySelector('[data-testid="line-commit"]'))
    await wait()
    const sends = calls.filter(([u]) => u.includes('dialogue-audio'))
    assert.equal(JSON.parse(sends[sends.length - 1][1]).voice, other)
  } finally { await h.cleanup() }
})
