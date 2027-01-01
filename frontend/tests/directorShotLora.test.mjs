// W4301 每鏡獨立 LoRA：預設綁定全域、每鏡可自訂覆蓋、全分鏡運算／單鏡重算都用每鏡 LoRA、重整後還原。
import assert from 'node:assert/strict'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { JSDOM } from 'jsdom'
import {
  cleanLoraPicks, effectiveShotLoras, followGlobalLora, pruneLoraOverrides, setCustomLoras, shotLoraMode, startCustomLoras,
} from '../src/lib/directorShotLora.ts'
import { buildPlanRequest } from '../src/lib/directorWorkflow.ts'
import { buildSingleShotRender } from '../src/lib/directorV4.ts'
import { buildBatchRenderBody } from '../src/lib/directorV12.ts'
import { buildWorkspaceSnapshot, parseWorkspace } from '../src/lib/directorV11.ts'

const G = [{ name: 'global_style.safetensors', weight: 0.8 }]
const A = [{ name: 'shot_face.safetensors', weight: 1.2 }, { name: 'rain.safetensors', weight: 0.5 }]

test('effectiveShotLoras：沒覆蓋＝全域；有覆蓋（含空陣列＝這鏡不掛）＝自訂', () => {
  assert.deepEqual(effectiveShotLoras('s1', {}, G), G)
  assert.deepEqual(effectiveShotLoras('s1', { s1: A }, G), A)
  assert.deepEqual(effectiveShotLoras('s1', { s1: [] }, G), [], '自訂為空＝明確不掛，不回落全域')
  assert.deepEqual(effectiveShotLoras('s2', { s1: A }, G), G, '別鏡的覆蓋不影響這鏡')
  assert.equal(shotLoraMode('s1', { s1: [] }), 'custom')
  assert.equal(shotLoraMode('s2', { s1: [] }), 'global')
})

test('startCustomLoras 以全域為起點複製；followGlobalLora 移除覆蓋；原物件不被改動', () => {
  const base = { s9: A }
  const started = startCustomLoras(base, 's1', G)
  assert.deepEqual(started.s1, G)
  assert.notEqual(started.s1, G, '是複本')
  assert.deepEqual(base, { s9: A })
  const back = followGlobalLora(started, 's1')
  assert.equal('s1' in back, false)
  assert.deepEqual(back.s9, A)
  assert.deepEqual(setCustomLoras({}, 's1', [{ name: 'a', weight: 5 }, { name: 'a', weight: 1 }, { name: ' ', weight: 1 }, { name: 'b', weight: -1 }]).s1,
    [{ name: 'a', weight: 2 }, { name: 'b', weight: 0 }], '權重夾 0–2、去重、去空名')
})

test('cleanLoraPicks／pruneLoraOverrides：髒資料不進狀態、已刪鏡頭的覆蓋被清掉', () => {
  assert.deepEqual(cleanLoraPicks('x'), [])
  assert.deepEqual(cleanLoraPicks([null, { name: 3 }, { name: 'ok', weight: 'abc' }, { name: 'ok2', weight: 1.5 }]), [{ name: 'ok', weight: 1 }, { name: 'ok2', weight: 1.5 }])
  assert.deepEqual(pruneLoraOverrides({ s1: A, gone: G }, ['s1', 's2']), { s1: A })
})

const shots = [
  { id: 's1', shot_no: 1, narration: '近景：小雨抬頭', visual: '', durationSec: 5, selected: true },
  { id: 's2', shot_no: 2, narration: '阿哲推門', visual: '', durationSec: 5, selected: true },
  { id: 's3', shot_no: 3, narration: '兩人對視', visual: '', durationSec: 5, selected: true },
]
const planInput = (extra = {}) => ({ shots, mode: 'short_drama', refCap: 9, selectedModels: ['minimax-h3-ref2va'], allowedModels: ['minimax-h3-ref2va'], characterRefs: [], extraRefs: [], loras: G, ...extra })
const lorasOf = (req) => req.shots.map((s) => s.loras)

test('buildPlanRequest：沒給 lorasFor 完全維持舊行為（每鏡都是全域）', () => {
  assert.deepEqual(lorasOf(buildPlanRequest(planInput())), [G, G, G])
})

test('buildPlanRequest：lorasFor 讓每鏡用自己的 LoRA，未自訂的回落全域，自訂空＝不送 loras', () => {
  const overrides = { s1: A, s2: [] }
  const req = buildPlanRequest(planInput({ lorasFor: (sh) => effectiveShotLoras(sh.id, overrides, G) }))
  assert.deepEqual(lorasOf(req), [A, undefined, G])
  assert.equal('loras' in req.shots[1], false, '自訂空陣列不送欄位，後端不會掛任何 LoRA')
})

test('全分鏡運算（批次）與單鏡重算都帶每鏡自己的 LoRA', () => {
  const overrides = { s2: A }
  const req = buildPlanRequest(planInput({ lorasFor: (sh) => effectiveShotLoras(sh.id, overrides, G) }))
  const batch = buildBatchRenderBody(req)
  assert.deepEqual(batch.shots.map((s) => s.loras), [G, A, G])
  assert.equal(batch.confirm_gpu, true)
  const single = buildSingleShotRender(req, 2)
  assert.equal(single.shots.length, 1)
  assert.deepEqual(single.shots[0].loras, A)
  const redo = buildSingleShotRender(buildPlanRequest(planInput({ shots: [{ ...shots[0], selected: true }], lorasFor: () => A })), 1)
  assert.deepEqual(redo.shots[0].loras, A, '微調後單獨重算只送這一鏡且用新 LoRA')
})

test('改全域時，未自訂的鏡跟著變；自訂的鏡不動', () => {
  const overrides = { s1: A }
  const g2 = [{ name: 'new_global.safetensors', weight: 1 }]
  const req = buildPlanRequest(planInput({ loras: g2, lorasFor: (sh) => effectiveShotLoras(sh.id, overrides, g2) }))
  assert.deepEqual(lorasOf(req), [A, g2, g2])
})

const wsState = (loraOverrides) => ({
  idea: 'x', shots: shots.map((s) => ({ ...s })), dialogues: {}, confirmed: {}, inherit: {}, seeds: {}, skillPrompts: {}, shotScenes: {},
  cast: [], scenes: [], shotMedia: {}, noSubtitles: true, musicUrl: '', musicName: '', aspectRatio: '9:16', resolution: '480p', loraOverrides,
})

test('workspace：自訂 LoRA 寫入快照並可還原；沒自訂的鏡不帶 loras 欄位；自訂空陣列也保留', () => {
  const snap = buildWorkspaceSnapshot(wsState({ s1: A, s2: [], gone: G }))
  assert.deepEqual(snap.shots[0].loras, A)
  assert.deepEqual(snap.shots[1].loras, [])
  assert.equal('loras' in snap.shots[2], false)
  const restored = parseWorkspace({ workspace: JSON.parse(JSON.stringify(snap)) }, () => 'v')
  assert.deepEqual(restored.loraOverrides, { s1: A, s2: [] })
  const none = parseWorkspace({ workspace: JSON.parse(JSON.stringify(buildWorkspaceSnapshot(wsState({})))) }, () => 'v')
  assert.deepEqual(none.loraOverrides, {})
})

test('workspace：缺欄位（舊檔）與髒資料不拋錯', () => {
  const old = buildWorkspaceSnapshot(wsState(undefined))
  assert.equal('loras' in old.shots[0], false)
  const dirty = JSON.parse(JSON.stringify(old))
  dirty.shots[0].loras = [{ name: 'ok', weight: 9 }, { name: '' }, 'x']
  dirty.shots[1].loras = 'nope'
  const r = parseWorkspace({ workspace: dirty }, () => 'v')
  assert.deepEqual(r.loraOverrides, { s1: [{ name: 'ok', weight: 2 }] })
})

let act, createElement
const rootDir = fileURLToPath(new URL('..', import.meta.url))

async function harness() {
  const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost' })
  const previous = new Map()
  const install = (name, value) => {
    previous.set(name, Object.getOwnPropertyDescriptor(globalThis, name))
    Object.defineProperty(globalThis, name, { configurable: true, writable: true, value })
  }
  dom.window.matchMedia = (query) => ({ matches: false, media: query, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {} })
  for (const name of ['window', 'document', 'localStorage']) install(name, dom.window[name])
  install('IS_REACT_ACT_ENVIRONMENT', true)
  install('fetch', async () => new Response('{}', { status: 404 }))
  ;({ act, createElement } = await import('react'))
  const { createRoot } = await import('react-dom/client')
  const { createServer } = await import('vite')
  const react = (await import('@vitejs/plugin-react')).default
  const server = await createServer({ configFile: false, root: rootDir, plugins: [react()], cacheDir: '.tmp/vite-shot-lora-tests', server: { middlewareMode: true, hmr: false, ws: false, watch: null } })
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

test('ShotStage：預設標示「跟隨全域」；點「改為自訂」才可調；調整只影響該鏡；可恢復跟隨', async () => {
  const h = await harness()
  try {
    const { default: ShotStage } = await h.server.ssrLoadModule('/src/features/director-console/ShotStage.tsx')
    const noop = () => {}
    const calls = []
    let overrides = {}
    const render = () => h.root.render(createElement(ShotStage, {
      pick: async () => null, mode: 'short_drama', shots: shots.slice(0, 2), media: {}, beats: { status: 'not_built', revision: 0, beats: [] },
      onGrammar: noop, onDuration: noop, onNarration: noop, onToggle: noop, onRemove: noop, onAdd: noop, onMedia: noop, castCount: 1, defaultVoice: () => 'v',
      dialogues: {}, onDialogues: noop, onCommitLine: noop, inherit: {}, seeds: {}, onSeedToggle: noop, onSeed: noop, onInherit: noop, confirmed: {}, onConfirm: noop,
      onRegen: noop, regenId: null, regenNote: null,
      loraNames: ['global_style.safetensors', 'shot_face.safetensors'], globalLoras: G, loraOverrides: overrides,
      onLoraOverride: (id, next) => { calls.push([id, next]); overrides = next === null ? followGlobalLora(overrides, id) : setCustomLoras(overrides, id, next) },
    }))
    await act(async () => render())
    const boxes = () => [...document.querySelectorAll('[data-testid="shot-lora"]')]
    assert.equal(boxes().length, 2)
    assert.deepEqual(boxes().map((b) => b.getAttribute('data-mode')), ['global', 'global'])
    assert.match(boxes()[0].querySelector('[data-testid="shot-lora-badge"]').textContent, /跟隨全域/)
    assert.equal(boxes()[0].querySelector('input[type="checkbox"]:not(:disabled)'), null, '跟隨時不可編輯')
    await click(h.dom, boxes()[0].querySelector('[data-testid="shot-lora-custom"]'))
    assert.deepEqual(calls[0], ['s1', G], '改為自訂以全域為起點')
    await act(async () => render())
    assert.equal(boxes()[0].getAttribute('data-mode'), 'custom')
    assert.equal(boxes()[1].getAttribute('data-mode'), 'global')
    assert.match(boxes()[0].querySelector('[data-testid="shot-lora-badge"]').textContent, /自訂/)
    const face = [...boxes()[0].querySelectorAll('input[type="checkbox"]')].find((c) => c.getAttribute('aria-label')?.includes('shot_face'))
    assert.ok(face && !face.disabled)
    await click(h.dom, face)
    assert.deepEqual(calls[1][1].map((l) => l.name).sort(), ['global_style.safetensors', 'shot_face.safetensors'])
    await click(h.dom, boxes()[0].querySelector('[data-testid="shot-lora-follow"]'))
    assert.deepEqual(calls[2], ['s1', null])
    await act(async () => render())
    assert.equal(boxes()[0].getAttribute('data-mode'), 'global')
  } finally { await h.cleanup() }
})

test('DirectorConsolePage 接線：planRequestFor 不再直接丟全域 videoLoras，而是每鏡 lorasFor', async () => {
  const { readFile } = await import('node:fs/promises')
  const src = await readFile(new URL('../src/features/director-console/DirectorConsolePage.tsx', import.meta.url), 'utf8')
  assert.match(src, /lorasFor:\s*\(sh\)\s*=>\s*effectiveShotLoras\(sh\.id,\s*loraOverrides,\s*confirmedLoras\?\.videoLoras\s*\?\?\s*\[\]\)/)
  assert.doesNotMatch(src, /seeds,\s*loras:\s*settings\.videoLoras/)
  assert.match(src, /loraOverrides/)
})
