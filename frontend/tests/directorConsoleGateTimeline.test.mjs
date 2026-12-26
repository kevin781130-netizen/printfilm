// FP180-FE4-FIX1 缺口2：LongstoryAndGatePanel 估算時間軸（元件級）。
// 注意初始化順序：react/react-dom/vite 必须於 JSDOM 全域安装「後」動態 import，
// 否则 React 早期初始化会令 textarea onChange 输入路径失效（2026-12-23 探针
// 实证：静态 import 时 Event/InputEvent 均不触发 onChange；click 路径不受影响）。
import assert from 'node:assert/strict'
import test from 'node:test'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { JSDOM } from 'jsdom'

const PANEL_SOURCE = fileURLToPath(new URL(
  '../src/features/printfilm-studio/canvas/LongstoryAndGatePanel.tsx', import.meta.url))

test('FIX1 gate: tts timeline shows no fabricated seconds; backend voices; no emotion input', async () => {
  const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost' })
  for (const name of ['window', 'document', 'localStorage']) {
    Object.defineProperty(globalThis, name, {
      configurable: true, writable: true, value: dom.window[name],
    })
  }
  Object.defineProperty(globalThis, 'IS_REACT_ACT_ENVIRONMENT', {
    configurable: true, writable: true, value: true,
  })
  globalThis.fetch = async () => new dom.window.Response(JSON.stringify({ state: 'idle', queued: 0 }))

  const { createServer } = await import('vite')
  const react = (await import('@vitejs/plugin-react')).default
  const { act, createElement } = await import('react')
  const { createRoot } = await import('react-dom/client')

  const server = await createServer({
    configFile: false,
    root: fileURLToPath(new URL('..', import.meta.url)),
    plugins: [react()],
    cacheDir: '.tmp/vite-director-console-gate-timeline-tests',
    server: { middlewareMode: true, hmr: false, ws: false, watch: null },
  })
  let root
  try {
    const { default: GatePanel } = await server.ssrLoadModule('/src/features/printfilm-studio/canvas/LongstoryAndGatePanel.tsx')
    const doc = dom.window.document
    root = createRoot(doc.querySelector('#root'))
    await act(async () => root.render(createElement(GatePanel, { projectId: 42 })))
    const tab = [...doc.querySelectorAll('[role="tab"]')]
      .find((b) => b.textContent.includes('配音／字幕'))
    assert.ok(tab, 'tts tab not found')
    await act(async () => tab.dispatchEvent(new dom.window.MouseEvent('click', { bubbles: true })))

    // 输入歌词（原生 setter 绕过 React value tracker＋input 事件）
    const textarea = doc.querySelector('textarea')
    assert.ok(textarea, 'lyrics textarea not found')
    const setter = Object.getOwnPropertyDescriptor(
      dom.window.HTMLTextAreaElement.prototype, 'value').set
    setter.call(textarea, '第一句歌詞\n第二句歌詞較長')
    await act(async () => textarea.dispatchEvent(new dom.window.Event('input', { bubbles: true })))

    // 缺口2：标签改「估算時間軸」；音訊實際長度未知時不顯示秒數（无憑空總時長）
    assert.match(doc.body.textContent, /估算時間軸/,
      'label must be 估算時間軸 (not ASR)')
    assert.ok(!doc.body.textContent.includes('尚無逐字'),
      'lyrics lines must render (input registered)')
    assert.match(doc.body.textContent, /秒數待試聽音訊載入後顯示/,
      'seconds-hidden mode must be disclosed while audio duration unknown')
    assert.ok(!/\d+(?:\.\d+)?s–\d+(?:\.\d+)?s/.test(doc.body.textContent),
      'no fabricated seconds before real audio duration (kills lines.length*4)')
    assert.ok(doc.body.textContent.includes('#1') && doc.body.textContent.includes('#2'),
      'both lyric lines listed')

    // 缺口1/3：音色选项＝後端三值；自訂情感输入已移除
    const tts = await server.ssrLoadModule('/src/features/printfilm-studio/canvas/ttsVoices.ts')
    const select = doc.querySelector('select')
    assert.deepEqual([...select.options].map((o) => o.value),
      [...tts.TTS_VOICE_IDS],
      'voice options must equal the single-source ttsVoices list (kills duplicated list)')
    assert.ok(!doc.body.textContent.includes('自訂情感'),
      'custom-emotion input must be gone (no backend param; TTS would read it)')
    // FU1 G2：面板資料來源即 ttsVoices 模組（單一來源）
    assert.match(readFileSync(PANEL_SOURCE, 'utf8'),
      /from ['"]\.\/ttsVoices['"]/,
      'gate panel must import the voice list from ttsVoices.ts')

    // 源級钉住：憑空總時長已自原始碼移除；秒數渲染以 audioDuration 守卫
    const src = readFileSync(PANEL_SOURCE, 'utf8')
    assert.ok(!src.includes('lines.length * 4'),
      'fabricated total duration must be gone from source')
    // FIX2：時長以 effectiveDuration（指紋綁定＋有限正數守衛）驅動
    assert.match(src, /buildAsrTimeline\(lines, effectiveDuration\)/,
      'timeline must use the fingerprint-bound effective audio duration')
    assert.match(src, /effectiveDuration !== null \? ` · \$\{cue\.start/,
      'seconds rendering must be guarded by the effective duration')
    assert.match(src, /Number\.isFinite\(seconds\) && seconds > 0/,
      'non-finite durations must be rejected (Q9 guard)')
  } finally {
    if (root) await act(async () => root.unmount())
    await server.close()
    dom.window.close()
  }
})

// ---- FIX2 共用 mount harness（動態 import 順序同首測：全域安装後才載入 React） ----
async function mountGate(fetchImpl) {
  const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost' })
  for (const name of ['window', 'document', 'localStorage']) {
    Object.defineProperty(globalThis, name, {
      configurable: true, writable: true, value: dom.window[name],
    })
  }
  Object.defineProperty(globalThis, 'IS_REACT_ACT_ENVIRONMENT', {
    configurable: true, writable: true, value: true,
  })
  globalThis.fetch = fetchImpl
  const { createServer } = await import('vite')
  const react = (await import('@vitejs/plugin-react')).default
  const { act, createElement } = await import('react')
  const { createRoot } = await import('react-dom/client')
  const server = await createServer({
    configFile: false,
    root: fileURLToPath(new URL('..', import.meta.url)),
    plugins: [react()],
    cacheDir: '.tmp/vite-director-console-gate-timeline-tests',
    server: { middlewareMode: true, hmr: false, ws: false, watch: null },
  })
  const { default: GatePanel } = await server.ssrLoadModule('/src/features/printfilm-studio/canvas/LongstoryAndGatePanel.tsx')
  const tts = await server.ssrLoadModule('/src/features/printfilm-studio/canvas/ttsVoices.ts')
  const doc = dom.window.document
  const root = createRoot(doc.querySelector('#root'))
  await act(async () => root.render(createElement(GatePanel, { projectId: 42 })))
  const tab = [...doc.querySelectorAll('[role="tab"]')]
    .find((b) => b.textContent.includes('配音／字幕'))
  assert.ok(tab, 'tts tab not found')
  await act(async () => tab.dispatchEvent(new dom.window.MouseEvent('click', { bubbles: true })))
  const setLyrics = async (text) => {
    const textarea = doc.querySelector('textarea')
    const setter = Object.getOwnPropertyDescriptor(
      dom.window.HTMLTextAreaElement.prototype, 'value').set
    setter.call(textarea, text)
    await act(async () => textarea.dispatchEvent(new dom.window.Event('input', { bubbles: true })))
  }
  const setVoice = async (value) => {
    const select = doc.querySelector('select')
    const setter = Object.getOwnPropertyDescriptor(
      dom.window.HTMLSelectElement.prototype, 'value').set
    setter.call(select, value)
    await act(async () => select.dispatchEvent(new dom.window.Event('change', { bubbles: true })))
  }
  const clickPreview = async () => {
    const btn = [...doc.querySelectorAll('button')]
      .find((b) => b.textContent.includes('試聽配音'))
    assert.ok(btn, 'preview button not found')
    await act(async () => btn.dispatchEvent(new dom.window.MouseEvent('click', { bubbles: true })))
  }
  const fireMetadata = async (duration) => {
    const audio = doc.querySelector('audio[aria-label="配音試聽音訊"]')
    assert.ok(audio, 'audio element not found')
    Object.defineProperty(audio, 'duration', { configurable: true, value: duration })
    await act(async () => audio.dispatchEvent(new dom.window.Event('loadedmetadata')))
  }
  const cleanup = async () => {
    await act(async () => root.unmount())
    await server.close()
    dom.window.close()
  }
  return { dom, doc, act, setLyrics, setVoice, clickPreview, fireMetadata, cleanup, root, GatePanel, tts, createElement }
}

const AUDIO_JSON = { kind: 'audio', urls: ['/static/mock/a.mp3'], status: 'completed', preview_url: null }
const SECONDS_ITEM_RE = /\d+\.\d+s–\d+\.\d+s/

test('FIX2 gate: duration bound to lyrics/voice fingerprint; stale hides audio and seconds; non-finite rejected (kills Q8/Q9)', async () => {
  const h = await mountGate(async () => Response.json(AUDIO_JSON))
  try {
    await h.setLyrics('短句\n另一句')
    await h.clickPreview()
    assert.ok(h.doc.querySelector('audio[aria-label="配音試聽音訊"]'),
      'audio appears after preview generation')
    assert.match(h.doc.body.textContent, /秒數待試聽音訊載入後顯示/,
      'no seconds before real metadata')
    await h.fireMetadata(10)
    assert.match(h.doc.body.textContent, /總長 10\.0s＝試聽音訊實際長度/)
    assert.match(h.doc.body.textContent, SECONDS_ITEM_RE, 'per-line seconds shown with real duration')
    // 歌词变动 → 过期：秒数隐藏＋音讯控制停用＋提示（P2/Q8 指紋綁定）
    await h.setLyrics('完全不同且長得多的歌詞內容啊啊啊啊')
    assert.equal(h.doc.querySelector('audio[aria-label="配音試聽音訊"]'), null,
      'stale preview must hide audio controls (P2)')
    assert.match(h.doc.body.textContent, /預覽已過期/)
    assert.ok(!SECONDS_ITEM_RE.test(h.doc.body.textContent),
      'seconds must be hidden while stale (kills Q8 fingerprint binding)')
    // 重新產生：新音訊但秒数仍隐藏（audioDuration 重置——kills Q8 no-reset）
    await h.clickPreview()
    assert.ok(h.doc.querySelector('audio[aria-label="配音試聽音訊"]'),
      'regenerated preview shows audio')
    assert.ok(!SECONDS_ITEM_RE.test(h.doc.body.textContent),
      'stale duration must not leak into the new preview (kills Q8)')
    assert.match(h.doc.body.textContent, /秒數待試聽音訊載入後顯示/)
    await h.fireMetadata(5)
    assert.match(h.doc.body.textContent, /總長 5\.0s/, 'fresh duration shown after metadata')
    // Q9：非有限時長不接受（NaN/Infinity 不渲染秒数、不洩漏字樣）
    await h.fireMetadata(Number.NaN)
    assert.ok(!SECONDS_ITEM_RE.test(h.doc.body.textContent),
      'NaN duration must not render seconds (kills Q9)')
    assert.ok(!h.doc.body.textContent.includes('NaN'), 'NaN must not leak into UI')
    await h.fireMetadata(Number.POSITIVE_INFINITY)
    assert.ok(!h.doc.body.textContent.includes('Infinity'),
      'Infinity must not leak into UI (kills Q9)')
    // 音色变动 → 又过期（fingerprint 含 voice）
    await h.fireMetadata(5)
    await h.setVoice('teacher_clear')
    assert.equal(h.doc.querySelector('audio[aria-label="配音試聽音訊"]'), null,
      'voice change must invalidate the preview')
    assert.match(h.doc.body.textContent, /預覽已過期/)
  } finally {
    await h.cleanup()
  }
})

test('FIX2 gate: in-flight result for old lyrics cannot become the fresh preview', async () => {
  let resolve1 = null
  const h = await mountGate(async () => new Promise((resolve) => {
    resolve1 = () => resolve(Response.json(AUDIO_JSON))
  }))
  try {
    await h.setLyrics('第一版歌詞')
    await h.clickPreview() // 請求 in flight
    await h.setLyrics('第二版歌詞') // 飞行中内容变动
    assert.ok(resolve1, 'request must be in flight')
    await h.act(async () => { resolve1() }) // 旧结果迟到
    assert.equal(h.doc.querySelector('audio[aria-label="配音試聽音訊"]'), null,
      'stale in-flight result must not become the fresh preview (P2)')
    assert.match(h.doc.body.textContent, /預覽已過期|秒數待試聽音訊載入後顯示/)
  } finally {
    await h.cleanup()
  }
})

test('FU2 G2: rendered gate options follow ttsVoices content (kills hardcoded three-value list)', async () => {
  const h = await mountGate(async () => Response.json(AUDIO_JSON))
  try {
    const renderedIds = () => [...h.doc.querySelectorAll('select option')].map((o) => o.value)
    assert.deepEqual(renderedIds(), [...h.tts.TTS_VOICES.map((o) => o.id)],
      'rendered options must equal the ttsVoices single source')
    // 動態改 ttsVoices 內容：面板選項必須跟著變（硬編碼三值清單會釘死）
    h.tts.TTS_VOICES.push({ id: 'qa_extra_voice', label: 'QA 額外音色' })
    await h.act(async () => h.root.render(h.createElement(h.GatePanel, { projectId: 42 })))
    assert.deepEqual(renderedIds(), [...h.tts.TTS_VOICES.map((o) => o.id)],
      'rendered options must track ttsVoices content (kills hardcoded three-value list)')
    assert.ok(renderedIds().includes('qa_extra_voice'))
  } finally {
    h.tts.TTS_VOICES.pop()
    await h.cleanup()
  }
})