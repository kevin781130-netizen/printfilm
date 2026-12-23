import assert from 'node:assert/strict'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { JSDOM } from 'jsdom'
import { createServer } from 'vite'
import react from '@vitejs/plugin-react'
import { act, createElement } from 'react'
import { createRoot } from 'react-dom/client'
import { MemoryRouter, Route, Routes } from 'react-router-dom'

const SHOTS = [
  { id: 's1', shot_no: 1, durationSec: 5, narration: '第一鏡旁白', selected: true },
  { id: 's2', shot_no: 2, durationSec: 3, narration: '第二鏡旁白', selected: true },
  { id: 's3', shot_no: 3, durationSec: 4, narration: '未選鏡', selected: false },
]

async function loadModules() {
  const server = await createServer({
    configFile: false,
    root: fileURLToPath(new URL('..', import.meta.url)),
    plugins: [react()],
    cacheDir: '.tmp/vite-director-console-preview-tests',
    server: { middlewareMode: true, hmr: false, ws: false, watch: null },
  })
  const lipsync = await server.ssrLoadModule('/src/features/director-console/LipsyncFinalPreviewPanel.tsx')
  const gate = await server.ssrLoadModule('/src/features/printfilm-studio/canvas/LongstoryAndGatePanel.tsx')
  return { server, lipsync, gate }
}

test('buildAsrCues accumulates shot durations and asrCueAt respects boundaries', async () => {
  const { server, lipsync } = await loadModules()
  try {
    const cues = lipsync.buildAsrCues(SHOTS)
    assert.deepEqual(cues.map((cue) => [cue.start, cue.end]), [[0, 5], [5, 8], [8, 12]])
    assert.equal(cues[0].text, '第一鏡旁白')
    assert.equal(lipsync.asrCueAt(cues, 0), 0)
    assert.equal(lipsync.asrCueAt(cues, 5), 1)
    assert.equal(lipsync.asrCueAt(cues, 11.9), 2)
    assert.equal(lipsync.asrCueAt(cues, 12), -1)
    assert.equal(lipsync.asrCueAt(cues, -1), -1)
  } finally {
    await server.close()
  }
})

test('export requires selected shots, positive durations, locked face, audio preview and project', async () => {
  const { server, lipsync } = await loadModules()
  try {
    const ready = { locked: true, audioReady: true, hasProject: true }
    assert.equal(lipsync.canExport(SHOTS, ready), true)
    assert.deepEqual(lipsync.exportBlockers(SHOTS, ready), [])
    assert.equal(lipsync.canExport(SHOTS, { ...ready, locked: false }), false)
    assert.equal(lipsync.canExport(SHOTS, { ...ready, audioReady: false }), false)
    assert.equal(lipsync.canExport(SHOTS, { ...ready, hasProject: false }), false)
    assert.equal(lipsync.canExport(SHOTS.map((shot) => ({ ...shot, selected: false })), ready), false)
    assert.equal(lipsync.canExport([{ ...SHOTS[0], durationSec: 0 }], ready), false)
    assert.ok(lipsync.exportBlockers(SHOTS, { ...ready, locked: false }).some((reason) => reason.includes('鎖定')))
  } finally {
    await server.close()
  }
})

test('buildAsrTimeline splits total time by text length and stays contiguous', async () => {
  const { server, gate } = await loadModules()
  try {
    const cues = gate.buildAsrTimeline([{ index: 1, text: '短' }, { index: 2, text: '長長長長' }], 10)
    assert.equal(cues.length, 2)
    assert.equal(cues[0].start, 0)
    assert.equal(cues[1].start, cues[0].end)
    assert.equal(cues[1].end, 10)
    assert.ok(cues[1].end - cues[1].start > cues[0].end - cues[0].start)
    assert.deepEqual(gate.buildAsrTimeline([], 10), [])
    assert.deepEqual(gate.buildAsrTimeline([{ index: 1, text: 'x' }], 0), [])
  } finally {
    await server.close()
  }
})

test('previewAudioPayload targets the audio tool with voice and custom emotion', async () => {
  const { server, gate } = await loadModules()
  try {
    assert.deepEqual(gate.previewAudioPayload('preset-male', '你好'), { toolId: 'audio', prompt: '你好', voice: 'preset-male' })
    const withEmotion = gate.previewAudioPayload('custom-emotion', '你好', '溫柔')
    assert.equal(withEmotion.toolId, 'audio')
    assert.match(withEmotion.prompt, /情感：溫柔/)
  } finally {
    await server.close()
  }
})

test('preview panel enables export only after audio preview generation', async () => {
  const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost' })
  const previous = new Map()
  const install = (name, value) => {
    previous.set(name, Object.getOwnPropertyDescriptor(globalThis, name))
    Object.defineProperty(globalThis, name, { configurable: true, writable: true, value })
  }
  for (const name of ['window', 'document', 'localStorage']) install(name, dom.window[name])
  install('IS_REACT_ACT_ENVIRONMENT', true)
  install('fetch', async (url) => {
    if (String(url).includes('/assemble-episode')) {
      return Response.json({ pin_id: 1, plan_digest: 'digest', rendered: true, output_mp4: 'out.mp4' })
    }
    return Response.json({ kind: 'audio', urls: ['/static/mock/audio.mp3'], status: 'completed', preview_url: null })
  })
  let server
  let root
  try {
    server = await createServer({
      configFile: false,
      root: fileURLToPath(new URL('..', import.meta.url)),
      plugins: [react()],
      cacheDir: '.tmp/vite-director-console-preview-tests',
      server: { middlewareMode: true, hmr: false, ws: false, watch: null },
    })
    const { default: Panel } = await server.ssrLoadModule('/src/features/director-console/LipsyncFinalPreviewPanel.tsx')
    root = createRoot(document.querySelector('#root'))
    await act(async () => root.render(createElement(
      MemoryRouter,
      { initialEntries: ['/drama/projects/42/director-console'] },
      createElement(Routes, null,
        createElement(Route, { path: '/drama/projects/:id/director-console', element: createElement(Panel, { shots: SHOTS, locked: true, voice: 'preset-female', onVoiceChange: () => {} }) }),
      ),
    )))
    const exportButton = [...document.querySelectorAll('button')].find((button) => button.textContent.includes('匯出成片'))
    assert.ok(exportButton)
    assert.equal(exportButton.disabled, true, 'export stays disabled before audio preview')
    const playButton = document.querySelector('[aria-label="播放預覽"]')
    assert.ok(playButton)
    await act(async () => playButton.dispatchEvent(new dom.window.MouseEvent('click', { bubbles: true })))
    assert.ok(document.querySelector('audio[controls]'), 'audio preview element appears after generation')
    assert.equal(exportButton.disabled, false, 'export enabled after audio preview')
    await act(async () => exportButton.dispatchEvent(new dom.window.MouseEvent('click', { bubbles: true })))
    assert.match(document.body.textContent, /已渲染成片/)
  } finally {
    if (root) await act(async () => root.unmount())
    await server?.close()
    dom.window.close()
    for (const [name, descriptor] of previous) {
      if (descriptor) Object.defineProperty(globalThis, name, descriptor)
      else delete globalThis[name]
    }
  }
})
