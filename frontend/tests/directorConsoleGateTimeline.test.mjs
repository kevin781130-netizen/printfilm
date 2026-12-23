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
    const select = doc.querySelector('select')
    assert.deepEqual([...select.options].map((o) => o.value),
      ['narrator_calm', 'warm_storyteller', 'teacher_clear'],
      'voice options must be the backend VOICES')
    assert.ok(!doc.body.textContent.includes('自訂情感'),
      'custom-emotion input must be gone (no backend param; TTS would read it)')

    // 源級钉住：憑空總時長已自原始碼移除；秒數渲染以 audioDuration 守卫
    const src = readFileSync(PANEL_SOURCE, 'utf8')
    assert.ok(!src.includes('lines.length * 4'),
      'fabricated total duration must be gone from source')
    assert.match(src, /buildAsrTimeline\(lines, audioDuration\)/,
      'timeline must use the real audio duration')
    assert.match(src, /audioDuration !== null \? ` · \$\{cue\.start/,
      'seconds rendering must be guarded by known audio duration')
  } finally {
    if (root) await act(async () => root.unmount())
    await server.close()
    dom.window.close()
  }
})