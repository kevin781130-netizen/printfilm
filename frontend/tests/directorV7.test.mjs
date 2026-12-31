// W4161 導演台 V7：唯一自動拆鏡、純聲線與台詞情緒分家、鏡位＋情緒真送 dialogue-audio／plan／render。
import assert from 'node:assert/strict'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { JSDOM } from 'jsdom'
import { answerGpuConfirm } from './helpers/gpuConfirm.mjs'
import { CAST_VOICES, EMOTIONS, castVoice, asEmotion, withoutV7Fields } from '../src/lib/directorV7.ts'
import { parseGeneratedScript } from '../src/lib/directorV6.ts'
import { formatH3ShotPrompt } from '../src/lib/directorV5.ts'
import { buildPlanRequest, withoutNewFields } from '../src/lib/directorWorkflow.ts'

test('純聲線清單：五種、無旁白字樣；角色 1/2/3 預設 知性女聲／沉穩男聲／溫柔女聲', () => {
  assert.deepEqual(CAST_VOICES.map((v) => v.label), ['知性女聲', '沉穩男聲', '溫柔女聲', '北京男聲', '四川男聲'])
  assert.ok(CAST_VOICES.every((v) => !/旁白/.test(v.label)))
  assert.deepEqual([1, 2, 3].map((s) => castVoice(undefined, s)), ['知性女聲', '沉穩男聲', '溫柔女聲'])
  assert.equal(castVoice('narrator_calm', 1), '知性女聲', '舊的冷靜旁白不再被採用')
  assert.equal(castVoice('四川男聲', 1), '四川男聲')
})

test('情緒清單：平靜／開心／生氣／悲傷／緊張低語／驚訝，預設平靜', () => {
  assert.deepEqual(EMOTIONS.map((e) => e.label), ['平靜', '開心', '生氣', '悲傷', '緊張低語', '驚訝'])
  assert.equal(asEmotion(undefined), '平靜')
  assert.equal(asEmotion('亂寫'), '平靜')
  assert.equal(asEmotion('開心'), '開心')
})

test('formatH3ShotPrompt: 台詞帶情緒與微表情', () => {
  const p = formatH3ShotPrompt({ shotNo: 1, narration: 'x', media: [{ kind: 'audio', dialogueSlot: 1 }], cast: [], dialogues: [{ roleSlot: 1, text: '太好了', emotion: '開心' }] })
  assert.match(p, /character 1 to <Audio 1> only\. Delivery: cheerful/)
  assert.match(formatH3ShotPrompt({ shotNo: 1, narration: 'x', media: [{ kind: 'audio', dialogueSlot: 1 }], cast: [], dialogues: [{ roleSlot: 1, text: '嗯' }] }), /Delivery: calm/)
})

test('parseGeneratedScript: 後端回中文鏡位標籤（近景／仰／推）也能對上；情緒缺省平靜；帶秒數', () => {
  const s = parseGeneratedScript({ shots: [{ narration: '雨夜', shot_size: '近景', camera_angle: '仰拍', camera_move: '推鏡', duration_s: 7, dialogues: [{ role_slot: 2, text: '嗨', emotion: '驚訝' }, { role_slot: 1, text: '好' }] }] })
  assert.equal(s[0].shotSize, 'medium_close')
  assert.equal(s[0].cameraAngle, 'low')
  assert.equal(s[0].cameraMovement, 'push_in')
  assert.equal(s[0].durationSec, 7)
  assert.deepEqual(s[0].dialogues.map((d) => d.emotion), ['驚訝', '平靜'])
})

const shot = (n, extra = {}) => ({ id: `shot-${n}`, shot_no: n, narration: `第${n}鏡`, visual: '', durationSec: 5, selected: true, ...extra })
const base = { mode: 'short_drama', refCap: 6, selectedModels: ['m'], allowedModels: ['m'], characterRefs: [], extraRefs: [], projectId: 35 }

test('buildPlanRequest: 每鏡帶 shot_size／camera_angle／camera_move／emotions', () => {
  const req = buildPlanRequest({ ...base, shots: [shot(1, { shotSize: 'close_up', cameraAngle: 'high', cameraMovement: 'pan' })], dialoguesFor: () => [{ roleSlot: 2, text: '走', emotion: '生氣' }, { roleSlot: 1, text: '', emotion: '開心' }] })
  const s = req.shots[0]
  // W4166：後端 ShotIn 鏡位收中文、emotions 為 list[str]
  assert.equal(s.shot_size, '特寫')
  assert.equal(s.camera_angle, '俯角')
  assert.equal(s.camera_move, '搖鏡')
  assert.deepEqual(s.emotions, ['生氣'])
})

test('422 降級：withoutV7Fields 只拿掉鏡位與情緒、保留 loras/seed；withoutNewFields 全拿掉', () => {
  const req = buildPlanRequest({ ...base, shots: [shot(1, { shotSize: 'wide' })], seeds: { 'shot-1': 3 }, loras: [{ name: 'v', weight: 1 }], dialoguesFor: () => [{ roleSlot: 1, text: 'a', emotion: '悲傷' }] })
  const a = withoutV7Fields(req).shots[0]
  assert.equal('shot_size' in a || 'emotions' in a || 'camera_move' in a, false)
  assert.equal(a.seed, 3)
  assert.ok(a.loras)
  const b = withoutNewFields(req).shots[0]
  assert.equal('shot_size' in b || 'loras' in b, false)
  assert.equal(req.shots[0].shot_size, '全景', '不改原物件')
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
  const server = await createServer({ configFile: false, root: rootDir, plugins: [react()], cacheDir: '.tmp/vite-v7-tests', server: { middlewareMode: true, hmr: false, ws: false, watch: null } })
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

test('V7 短劇頁：唯一自動拆鏡，無 H3 運算鈕、無示範鈕、無重複拆鏡鈕', async () => {
  const h = await harness(status())
  try {
    await mountPage(h)
    for (const id of ['h3-format', 'h3-format-all', 'h3-prompt', 'load-demo', 'auto-split', 'strata-idea']) assert.equal(document.querySelector(`[data-testid="${id}"]`) === null, true, id)
    assert.ok(!document.body.textContent.includes('深夜便利店》示範'))
    assert.ok(!document.body.textContent.includes('依 H3 格式運算'))
    const buttons = [...document.querySelectorAll('button')].filter((b) => /拆鏡/.test(b.textContent))
    assert.equal(buttons.length, 1)
    assert.equal(buttons[0].getAttribute('data-testid'), 'auto-shot')
    assert.ok(!document.body.textContent.includes('冷靜旁白'))
    assert.ok(!document.body.textContent.includes('沿用旁白'))
  } finally { await h.cleanup() }
})

test('V7 自動拆鏡：送 idea（腳本框內容）＋字串角色名＋mode，填入台詞情緒與鏡位；失敗保留手動編輯', async () => {
  const calls = []
  const h = await harness(status((url, init) => {
    calls.push([url, init?.body])
    if (url.includes('/generate-script')) return Response.json({ shots: [
      { narration: '近景：雨夜抬頭', shot_size: '近景', camera_angle: '平視', camera_move: '推', duration_s: 6, dialogues: [{ role_slot: 1, text: '歡迎', emotion: '開心' }] },
      { narration: '全景：推門', shot_size: 'wide', camera_angle: 'low', camera_move: 'track', dialogues: [] },
    ] })
    return new Response('{}', { status: 404 })
  }))
  try {
    await mountPage(h)
    await setValue(h.dom, document.querySelector('#dc-script'), '雨夜便利店重逢')
    await click(h.dom, document.querySelector('[data-testid="auto-shot"]'))
    await wait(150)
    const body = JSON.parse(calls.find(([u]) => u.includes('generate-script'))[1])
    assert.equal(body.idea, '雨夜便利店重逢')
    assert.ok(body.characters.every((c) => typeof c === 'string'))
    assert.equal(body.mode, 'short_drama')
    assert.equal('project_id' in body, false, '後端 extra=forbid')
    const cards = [...document.querySelectorAll('[data-testid="shot-card"]')]
    assert.equal(cards.length, 2)
    assert.equal(cards[0].querySelector('.dc-card-text').value, '近景：雨夜抬頭', '腳本框只放劇情文字')
    assert.equal(cards[0].querySelector('[data-testid="line-emotion"]').value, '開心')
    assert.equal(cards[0].querySelector('.dc-caps select').value, 'medium_close')
  } finally { await h.cleanup() }
  const h2 = await harness(status())
  try {
    await mountPage(h2)
    await setValue(h2.dom, document.querySelector('#dc-script'), '近景：手動一\n全景：手動二')
    await click(h2.dom, document.querySelector('[data-testid="auto-shot"]'))
    await wait(150)
    assert.match(document.querySelector('[data-testid="auto-shot-note"]').textContent, /本地文字模型/)
    assert.equal(document.querySelectorAll('[data-testid="shot-card"]').length, 2, '保留手動腳本拆出的鏡頭')
  } finally { await h2.cleanup() }
})

test('V7 台詞：角色＋情緒＋台詞＋確定；dialogue-audio 帶頂部鎖定聲線與 emotion，422 時去掉 emotion 重試', async () => {
  const calls = []
  const h = await harness(status((url, init) => {
    if (url.includes('/dialogue-audio/35')) {
      const b = JSON.parse(init.body)
      calls.push(b)
      return 'emotion' in b ? unprocessable() : Response.json({ url: '/static/generated/director/p35/d.wav' })
    }
    return new Response('{}', { status: 404 })
  }))
  try {
    await mountPage(h)
    const card = document.querySelector('[data-testid="shot-card"]')
    await click(h.dom, card.querySelector('[data-testid="add-line"]'))
    const line = card.querySelector('[data-testid="dialogue-line"]')
    const kids = [...line.children].map((e) => e.getAttribute('data-testid') || e.getAttribute('aria-label'))
    assert.deepEqual(kids.slice(0, 4), ['說話角色', 'line-emotion', 'line-text', 'line-commit'])
    assert.equal(line.querySelector('[data-testid="line-emotion"]').value, '平靜')
    await setValue(h.dom, line.querySelector('[data-testid="line-emotion"]'), '緊張低語', 'change')
    await setValue(h.dom, line.querySelector('[data-testid="line-text"]'), '噓')
    await click(h.dom, line.querySelector('[data-testid="line-commit"]'))
    await wait()
    // W4179：預設 TTS 引擎也會帶上 → 降級鏈為 完整 → 去 tts_engine → 去 emotion。
    assert.equal(calls.length, 3)
    assert.deepEqual([calls[0].voice, calls[0].emotion, calls[0].role_slot, calls[0].tts_engine], ['知性女聲', '緊張低語', 1, 'indextts2'])
    assert.deepEqual(['tts_engine' in calls[1], calls[1].emotion], [false, '緊張低語'])
    assert.equal('emotion' in calls[2], false)
    assert.match(card.querySelector('[data-testid="media-row-1-audio"]').textContent, /音訊1·角色1/)
  } finally { await h.cleanup() }
})

test('V7 角色卡：純聲線下拉（預設知性女聲）＋試聽', async () => {
  const h = await harness(status())
  try {
    await mountPage(h)
    const card = document.querySelector('[data-testid="cast-card"]')
    const sel = card.querySelector('.dc-cast-voice select')
    assert.deepEqual([...sel.options].map((o) => o.textContent), ['知性女聲', '沉穩男聲', '溫柔女聲', '北京男聲', '四川男聲'])
    assert.equal(sel.value, '知性女聲')
    assert.ok(card.querySelector('[data-testid="preview-voice"]'))
  } finally { await h.cleanup() }
})

test('V7 重生成：render 先帶鏡位＋情緒，422 降級拿掉鏡位情緒保留 seed；改鏡位只換腳本開頭前綴（W4166）', async () => {
  const bodies = []
  const h = await harness(status((url, init) => {
    if (url.includes('/render')) { const b = JSON.parse(init.body); bodies.push(b); return 'shot_size' in b.shots[0] ? unprocessable() : Response.json({ results: [] }) }
    return new Response('{}', { status: 404 })
  }))
  try {
    answerGpuConfirm(h.dom, () => true)
    await mountPage(h)
    const card = document.querySelector('[data-testid="shot-card"]')
    const before = card.querySelector('.dc-card-text').value
    await setValue(h.dom, card.querySelector('.dc-caps select'), 'close_up', 'change')
    const after = card.querySelector('.dc-card-text').value
    assert.ok(after.startsWith('特寫'), after)
    assert.equal(after.replace(/^[^：]*：/, ''), before, '正文不動')
    await click(h.dom, card.querySelector('[data-testid="seed-toggle"]'))
    await setValue(h.dom, card.querySelector('[data-testid="seed-value"]'), '99')
    await click(h.dom, card.querySelector('[data-testid="regen-shot"]'))
    await wait()
    assert.equal(bodies.length, 2)
    assert.equal(bodies[0].shots[0].shot_size, '特寫')
    assert.match(bodies[0].shots[0].prompt, /Camera: close-up/)
    assert.equal('shot_size' in bodies[1].shots[0], false)
    assert.equal(bodies[1].shots[0].seed, 99)
    assert.match(bodies[1].shots[0].prompt, /Camera: close-up/)
  } finally { await h.cleanup() }
})

test('V7 模型頁：本地文字模型卡不寫死 Strata', async () => {
  const h = await harness(status())
  try {
    await mountPage(h, 'models')
    const card = document.querySelector('[data-testid="strata-settings"]')
    assert.match(card.querySelector('h2').textContent, /本地文字模型（Strata \/ LM Studio \/ OpenAI 相容）/)
    assert.match(card.textContent, /本機 API 位址/)
    assert.equal(card.querySelector('[data-testid="strata-url"]').value, 'http://127.0.0.1:1234/v1')
  } finally { await h.cleanup() }
})
