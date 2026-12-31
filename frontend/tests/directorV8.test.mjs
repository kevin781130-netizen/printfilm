// W4166 導演台 V8：自動拆鏡後台詞自動入音訊、audio/video_refs 真送、鏡位即時改寫腳本前綴、SKILL 生效提示詞折疊列。
import assert from 'node:assert/strict'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { JSDOM } from 'jsdom'
import { answerGpuConfirm } from './helpers/gpuConfirm.mjs'

import { syncCameraPrefixToScript, effectiveShotPrompt, emotionLabels } from '../src/lib/directorV8.ts'
import { buildPlanRequest } from '../src/lib/directorWorkflow.ts'

test('syncCameraPrefixToScript：加前綴、替換舊前綴、不疊字、不損正文、全清移除', () => {
  const cam = { shotSize: 'close_up', cameraAngle: 'low', cameraMovement: 'push_in' }
  assert.equal(syncCameraPrefixToScript('店員小雨站在櫃檯後', cam), '特寫、仰拍、推：店員小雨站在櫃檯後')
  const once = syncCameraPrefixToScript('店員小雨站在櫃檯後', cam)
  assert.equal(syncCameraPrefixToScript(once, cam), once, '冪等不疊字')
  assert.equal(syncCameraPrefixToScript(once, { shotSize: 'wide' }), '全景：店員小雨站在櫃檯後')
  assert.equal(syncCameraPrefixToScript('近景：雨夜抬頭', { shotSize: 'medium', cameraAngle: 'eye_level' }), '中景、平視：雨夜抬頭', '生稿舊前綴被替換')
  assert.equal(syncCameraPrefixToScript(once, {}), '店員小雨站在櫃檯後')
  assert.equal(syncCameraPrefixToScript('小雨說：別走', { shotSize: 'wide' }), '全景：小雨說：別走', '正文裡的冒號不是前綴')
  assert.equal(syncCameraPrefixToScript('', { shotSize: 'wide' }), '全景：')
})

test('effectiveShotPrompt：整合 skill_prompt＋無字幕護欄，不重複', () => {
  const p = effectiveShotPrompt('[Shot 1] 雨夜\n鏡位：特寫', { skillPrompt: '冷色霓虹、手持呼吸感', noSubtitles: true })
  assert.match(p, /^\[Shot 1\] 雨夜\nSKILL: 冷色霓虹、手持呼吸感\n鏡位：特寫/)
  assert.match(p, /no subtitles/i)
  assert.doesNotMatch(effectiveShotPrompt('[Shot 1] a', { noSubtitles: false }), /no subtitles/i)
  assert.equal(effectiveShotPrompt('[Shot 1] a', {}), '[Shot 1] a')
})

test('emotionLabels：後端 emotions 為字串清單（去重、略過空台詞）', () => {
  assert.deepEqual(emotionLabels([{ roleSlot: 1, text: 'a', emotion: '生氣' }, { roleSlot: 2, text: '', emotion: '開心' }, { roleSlot: 2, text: 'b', emotion: '生氣' }]), ['生氣'])
})

const shot = (n, extra = {}) => ({ id: `shot-${n}`, shot_no: n, narration: `第${n}鏡`, visual: '', durationSec: 5, selected: true, ...extra })
const base = { mode: 'short_drama', refCap: 6, selectedModels: ['m'], allowedModels: ['m'], characterRefs: [], extraRefs: [], projectId: 35 }

test('buildPlanRequest：audio_refs／video_refs 取該鏡 /static 音訊與影片（依音訊序），blob 占位不送；emotions 為字串', () => {
  const media = { 'shot-1': [
    { id: 'a2', kind: 'audio', url: '/static/d2.wav', origin: 'manual', label: '', dialogueSlot: 2 },
    { id: 'a1', kind: 'audio', url: '/static/d1.wav', origin: 'manual', label: '', dialogueSlot: 1 },
    { id: 'ab', kind: 'audio', url: 'blob:x', origin: 'manual', label: '' },
    { id: 'v1', kind: 'video', url: '/static/white.mp4', origin: 'manual', label: '' },
  ] }
  const req = buildPlanRequest({ ...base, shots: [shot(1, { shotSize: 'close_up' }), shot(2)], shotMedia: media, dialoguesFor: () => [{ roleSlot: 1, text: 'x', emotion: '悲傷' }] })
  assert.deepEqual(req.shots[0].audio_refs, ['/static/d2.wav', '/static/d1.wav'])
  assert.deepEqual(req.shots[0].video_refs, ['/static/white.mp4'])
  assert.equal('audio_refs' in req.shots[1], false)
  assert.deepEqual(req.shots[0].emotions, ['悲傷'])
  assert.equal(req.shots[0].shot_size, '特寫', '送中文鏡位，後端保底併入 prompt 時不會出現 close_up')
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
  const server = await createServer({ configFile: false, root: rootDir, plugins: [react()], cacheDir: '.tmp/vite-v8-tests', server: { middlewareMode: true, hmr: false, ws: false, watch: null } })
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

const gen = { shots: [
  { narration: '店員小雨站在櫃檯後', shot_size: '近景', dialogues: [{ role_slot: 1, text: '歡迎光臨', emotion: '開心' }, { role_slot: 2, text: '還記得我嗎', emotion: '緊張低語' }] },
  { narration: '全景：推門', shot_size: 'wide', dialogues: [] },
] }

test('V8 自動拆鏡後自動逐句合成台詞塞進音訊 1/2，render 帶 audio_refs', async () => {
  const dlg = []
  const renders = []
  const h = await harness(status((url, init) => {
    if (url.includes('/generate-script')) return Response.json(gen)
    if (url.includes('/dialogue-audio/35')) { const b = JSON.parse(init.body); dlg.push(b); return Response.json({ url: `/static/generated/director/p35/s${b.shot_no}_r${b.role_slot}.wav` }) }
    if (url.includes('/render')) { renders.push(JSON.parse(init.body)); return Response.json({ results: [] }) }
    return new Response('{}', { status: 404 })
  }))
  try {
    answerGpuConfirm(h.dom, () => true)
    await mountPage(h)
    await setValue(h.dom, document.querySelector('#dc-script'), '便利店重逢')
    await click(h.dom, document.querySelector('[data-testid="auto-shot"]'))
    await wait(300)
    assert.deepEqual(dlg.map((b) => [b.shot_no, b.role_slot, b.emotion, b.voice]), [[1, 1, '開心', '知性女聲'], [1, 2, '緊張低語', '沉穩男聲']])
    const card = document.querySelector('[data-testid="shot-card"]')
    assert.match(card.querySelector('[data-testid="media-row-1-audio"]').textContent, /音訊1·角色1/)
    assert.match(card.querySelector('[data-testid="media-row-1-audio"]').textContent, /音訊2·角色2/)
    assert.match(document.querySelector('[data-testid="auto-shot-note"]').textContent, /台詞已入音訊 2\/2/)
    await click(h.dom, card.querySelector('[data-testid="regen-shot"]'))
    await wait()
    assert.deepEqual(renders[0].shots[0].audio_refs, ['/static/generated/director/p35/s1_r1.wav', '/static/generated/director/p35/s1_r2.wav'])
    assert.match(renders[0].shots[0].prompt, /to <Audio 1> only/)
  } finally { await h.cleanup() }
})

test('V8 自動合成失敗：安全降級本機占位不崩潰，不送 blob 進 audio_refs', async () => {
  const h = await harness(status((url) => {
    if (url.includes('/generate-script')) return Response.json(gen)
    if (url.includes('/dialogue-audio/')) return new Response('boom', { status: 500 })
    return new Response('{}', { status: 404 })
  }))
  try {
    await mountPage(h)
    await setValue(h.dom, document.querySelector('#dc-script'), '便利店重逢')
    await click(h.dom, document.querySelector('[data-testid="auto-shot"]'))
    await wait(300)
    const card = document.querySelector('[data-testid="shot-card"]')
    assert.match(card.querySelector('[data-testid="media-row-1-audio"]').textContent, /音訊1·角色1/)
    assert.match(document.querySelector('[data-testid="auto-shot-note"]').textContent, /占位/)
  } finally { await h.cleanup() }
})

test('V8 改鏡位下拉：腳本開頭即時改、不疊字；SKILL 折疊列預設收合並即時連動', async () => {
  const h = await harness(status((url) => {
    if (url.includes('/director-workflow/skill')) return Response.json({ active_name: 'my_noir.md', content: '' })
    return new Response('{}', { status: 404 })
  }))
  try {
    await mountPage(h)
    const card = document.querySelector('[data-testid="shot-card"]')
    const text = () => card.querySelector('.dc-card-text').value
    const body = text()
    const [size, angle] = card.querySelectorAll('.dc-caps select')
    await setValue(h.dom, size, 'close_up', 'change')
    assert.ok(text().startsWith('特寫'), text())
    await setValue(h.dom, angle, 'low', 'change')
    await setValue(h.dom, size, 'wide', 'change')
    assert.ok(/^全景、仰拍(、[^：]+)?：/.test(text()), text())
    assert.equal(text().split('：').filter((s) => /特寫/.test(s)).length, 0, '不疊字')
    assert.ok(text().endsWith(body.replace(/^[^：]*：/, '')), '正文保留')
    const fold = card.querySelector('[data-testid="skill-fold"]')
    assert.ok(fold && fold.tagName === 'DETAILS' && !fold.open, '預設收合')
    assert.match(fold.querySelector('summary').textContent, /檢視生效 SKILL 提示詞（目前：my_noir\.md）/)
    const pre = () => fold.querySelector('[data-testid="skill-prompt"]').textContent
    assert.match(pre(), /Camera: wide shot, low angle/)
    assert.match(pre(), /no subtitles/i)
    await setValue(h.dom, size, 'medium', 'change')
    assert.match(pre(), /Camera: medium shot, low angle/, '即時連動')
    await click(h.dom, card.querySelector('[data-testid="add-line"]'))
    const line = card.querySelector('[data-testid="dialogue-line"]')
    await setValue(h.dom, line.querySelector('[data-testid="line-text"]'), '別走')
    await setValue(h.dom, line.querySelector('[data-testid="line-emotion"]'), '悲傷', 'change')
    assert.doesNotMatch(pre(), /悲傷|別走|Lip sync:/)
  } finally { await h.cleanup() }
})
