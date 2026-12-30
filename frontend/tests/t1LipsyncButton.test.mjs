// W4201 返修：對嘴精修按鈕改依「該鏡實際有成片 videoUrl 且有音訊」顯示；走頁內 GpuConfirm 呼叫新端點。
import assert from 'node:assert/strict'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { JSDOM } from 'jsdom'

const rootDir = fileURLToPath(new URL('..', import.meta.url))
let act, createElement

async function harness() {
  const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost' })
  const previous = new Map()
  const install = (name, value) => {
    previous.set(name, Object.getOwnPropertyDescriptor(globalThis, name))
    Object.defineProperty(globalThis, name, { configurable: true, writable: true, value })
  }
  dom.window.matchMedia = (q) => ({ matches: false, media: q, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {} })
  for (const name of ['window', 'document', 'localStorage']) install(name, dom.window[name])
  install('IS_REACT_ACT_ENVIRONMENT', true)
  install('fetch', async () => new Response('{}', { status: 404 }))
  ;({ act, createElement } = await import('react'))
  const { createRoot } = await import('react-dom/client')
  const { createServer } = await import('vite')
  const react = (await import('@vitejs/plugin-react')).default
  const server = await createServer({ configFile: false, root: rootDir, plugins: [react()], cacheDir: '.tmp/vite-t1r-tests', server: { middlewareMode: true, hmr: false, ws: false, watch: null } })
  const root = createRoot(document.querySelector('#root'))
  const cleanup = async () => {
    await act(async () => root.unmount())
    await server.close()
    dom.window.close()
    for (const [name, d] of previous) { if (d) Object.defineProperty(globalThis, name, d); else delete globalThis[name] }
  }
  return { dom, server, root, cleanup }
}

const shot = (id, no, videoUrl) => ({ id, shot_no: no, narration: `鏡${no}`, visual: '', durationSec: 5, selected: true, videoUrl })
const beats = { status: 'not_built', revision: 0, beats: [] }
const audItem = { id: 'a1', kind: 'audio', url: '/static/a.wav', origin: 'manual', label: '音', dialogueSlot: 1 }
const vidItem = { id: 'v1', kind: 'video', url: '/static/v.mp4', origin: 'manual', label: '影' }

async function renderStage(h, { media, videoUrl, onLipsync }) {
  const { default: ShotStage } = await h.server.ssrLoadModule('/src/features/director-console/ShotStage.tsx')
  const noop = () => {}
  const props = {
    pick: () => Promise.resolve('/static/x.png'), mode: 'short_drama',
    shots: [shot('s1', 1, videoUrl)], media: { s1: media }, beats,
    onGrammar: noop, onDuration: noop, onNarration: noop, onToggle: noop, onRemove: noop,
    onAdd: noop, onMedia: noop, castCount: 1, defaultVoice: () => 'v',
    dialogues: { s1: [] }, onDialogues: noop, onCommitLine: noop,
    inherit: {}, onInherit: noop, seeds: {}, onSeedToggle: noop, onSeed: noop,
    confirmed: {}, onConfirm: noop, onRegen: noop, regenId: null, regenNote: null,
  }
  if (onLipsync) props.onLipsync = onLipsync
  await act(async () => h.root.render(createElement(ShotStage, props)))
  await act(async () => { await new Promise((r) => setTimeout(r, 30)) })
}

test('W4201 對嘴精修：有成片 videoUrl 且有音訊→顯示按鈕；呼叫 onLipsync', async () => {
  const h = await harness()
  try {
    const called = []
    await renderStage(h, { media: [audItem], videoUrl: '/static/shot.mp4', onLipsync: (id) => called.push(id) })
    const btn = document.querySelector('[data-testid="lipsync-refine"]')
    assert.ok(btn, '按鈕出現')
    assert.match(btn.textContent, /對嘴精修/)
    await act(async () => btn.dispatchEvent(new h.dom.window.MouseEvent('click', { bubbles: true })))
    assert.deepEqual(called, ['s1'])
  } finally { await h.cleanup() }
})

test('W4201 對嘴精修：有 videoUrl 但無音訊→不顯示；有音訊但無 videoUrl→不顯示', async () => {
  const h1 = await harness()
  try {
    await renderStage(h1, { media: [vidItem], videoUrl: '/static/shot.mp4', onLipsync: () => {} })
    assert.equal(document.querySelector('[data-testid="lipsync-refine"]'), null, '無音訊不顯示（即使有影片素材）')
  } finally { await h1.cleanup() }
  const h2 = await harness()
  try {
    await renderStage(h2, { media: [audItem], videoUrl: null, onLipsync: () => {} })
    assert.equal(document.querySelector('[data-testid="lipsync-refine"]'), null, '無成片 videoUrl 不顯示（即使有音訊）')
  } finally { await h2.cleanup() }
})

test('W4201 對嘴精修：未傳 onLipsync 時即使有成片＋音訊也不顯示（誠實不假裝）', async () => {
  const h = await harness()
  try {
    await renderStage(h, { media: [audItem], videoUrl: '/static/shot.mp4', onLipsync: undefined })
    assert.equal(document.querySelector('[data-testid="lipsync-refine"]'), null)
  } finally { await h.cleanup() }
})
