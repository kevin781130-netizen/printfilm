// W4173 導演台 V9.1：角色三視圖「文生圖／圖生圖鎖臉」雙模徽章，與放進影片 1（白模）時鏡位下拉自動「跟隨白模」。
import assert from 'node:assert/strict'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { JSDOM } from 'jsdom'
import {
  FOLLOW_BLOCKOUT, FOLLOW_HINT, applyCameraChoice, blockoutFollowedFields, buildCharGenBody, cameraForPrompt, cameraSelectValue, charGenMode, planShotCamera, syncNarrationForBlockout,
} from '../src/lib/directorV9.ts'
import { formatH3ShotPrompt } from '../src/lib/directorV5.ts'
import { buildPlanRequest } from '../src/lib/directorWorkflow.ts'

const vid = { id: 'v1', kind: 'video', url: '/static/w.mp4', origin: 'manual', label: '白模' }
const img = { id: 'i1', kind: 'image', url: '/static/a.png', origin: 'manual', label: '圖' }
const shot = (extra = {}) => ({ id: 's1', shot_no: 1, narration: '特寫、仰拍、推：小雨抬頭。', visual: '', durationSec: 5, selected: true, shotSize: 'close_up', cameraAngle: 'low', cameraMovement: 'push_in', ...extra })

test('charGenMode：沒放參考圖＝文生圖；放了＝圖生圖鎖臉（含說明）', () => {
  assert.deepEqual(charGenMode(''), { mode: 't2i', label: '文生圖模式' })
  assert.equal(charGenMode(undefined).mode, 't2i')
  const m = charGenMode('/static/ref.png')
  assert.equal(m.mode, 'i2i')
  assert.match(m.label, /圖生圖鎖臉模式（將以該人物鎖臉生三視圖＋頭肩）/)
})

test('buildCharGenBody：有參考圖才帶 ref_image_url，且只收 /static/', () => {
  const base = { slot: 2, name: ' 阿哲 ', desc: ' 黑髮 ' }
  const none = buildCharGenBody({ ...base, refUrl: '' })
  assert.deepEqual(none, { role_slot: 2, name: '阿哲', description: '黑髮', confirm_gpu: true })
  assert.equal('ref_image_url' in none, false)
  assert.equal(buildCharGenBody({ ...base, refUrl: '/static/r.png' }).ref_image_url, '/static/r.png')
  assert.equal('ref_image_url' in buildCharGenBody({ ...base, refUrl: 'blob:http://x/1' }), false, 'blob 後端讀不到，不送')
})

test('沒有影片：三下拉維持原值，沒有跟隨白模', () => {
  const s = shot()
  assert.deepEqual(blockoutFollowedFields(s, [img]), [])
  assert.equal(cameraSelectValue(s, [img], 'shotSize'), 'close_up')
  assert.deepEqual(cameraForPrompt(s, [img]), { shotSize: 'close_up', cameraAngle: 'low', cameraMovement: 'push_in' })
})

test('放入影片 1：三下拉自動為跟隨白模，真值不丟、prompt 不送中文鏡位', () => {
  const s = shot()
  assert.deepEqual(blockoutFollowedFields(s, [img, vid]), ['shotSize', 'cameraAngle', 'cameraMovement'])
  for (const f of ['shotSize', 'cameraAngle', 'cameraMovement']) assert.equal(cameraSelectValue(s, [vid], f), FOLLOW_BLOCKOUT)
  assert.deepEqual(cameraForPrompt(s, [vid]), {})
  assert.deepEqual(planShotCamera(s, [vid]), { ...s, shotSize: undefined, cameraAngle: undefined, cameraMovement: undefined })
  assert.equal(s.shotSize, 'close_up', '不改動原鏡頭資料')
  assert.match(FOLLOW_HINT, /已放入影片 1，鏡位自動跟隨白模防互打；需要微調仍可直接改選/)
})

test('放入影片時清掉腳本舊前綴；移除影片後恢復', () => {
  const s = shot()
  assert.equal(syncNarrationForBlockout(s, [vid]), '小雨抬頭。')
  assert.equal(syncNarrationForBlockout({ ...s, narration: '小雨抬頭。' }, [img]), '特寫、仰拍、推：小雨抬頭。')
})

test('手動改選：只讓該欄脫離跟隨，其餘仍跟隨；改回跟隨白模再併回', () => {
  const s = shot()
  const p = applyCameraChoice(s, [vid], 'shotSize', 'wide')
  assert.equal(p.shotSize, 'wide')
  const s2 = { ...s, ...p }
  assert.deepEqual(blockoutFollowedFields(s2, [vid]), ['cameraAngle', 'cameraMovement'])
  assert.equal(cameraSelectValue(s2, [vid], 'shotSize'), 'wide')
  assert.deepEqual(cameraForPrompt(s2, [vid]), { shotSize: 'wide' })
  assert.equal(syncNarrationForBlockout(s2, [vid]), '全景：小雨抬頭。'.replace('全景', '全景'))
  const back = applyCameraChoice(s2, [vid], 'shotSize', FOLLOW_BLOCKOUT)
  const s3 = { ...s2, ...back }
  assert.equal(blockoutFollowedFields(s3, [vid]).length, 3)
  assert.equal(s3.shotSize, 'wide', '真值保留，移除影片後仍可還原')
})

test('沒影片時的改選就是一般改值，不留跟隨痕跡', () => {
  const p = applyCameraChoice(shot(), [img], 'cameraAngle', 'high')
  assert.equal(p.cameraAngle, 'high')
  assert.equal(p.blockoutOverride, undefined)
})

test('H3 提示詞：跟隨白模時強調嚴格跟隨 <Video 1>，且不含中文鏡位行', () => {
  const input = { shotNo: 1, narration: '小雨抬頭。', media: [vid], cast: [], dialogues: [] }
  const follow = formatH3ShotPrompt({ ...input, camera: cameraForPrompt(shot(), [vid]), followBlockout: true })
  assert.match(follow, /Match framing, camera angle, and movement to <Video 1>. Ignore blockout materials/)
  assert.doesNotMatch(follow, /Camera:/)
  const plain = formatH3ShotPrompt({ ...input, camera: { shotSize: 'close_up' } })
  assert.match(plain, /Camera: close-up/)
  assert.doesNotMatch(plain, /嚴格跟隨/)
})

test('buildPlanRequest：跟隨白模的鏡不送 shot_size／camera_angle／camera_move', () => {
  const base = { mode: 'short_drama', refCap: 12, selectedModels: ['m'], allowedModels: ['m'], characterRefs: [], extraRefs: [] }
  const s = shot()
  const req = buildPlanRequest({ ...base, shots: [planShotCamera(s, [vid])] })
  for (const k of ['shot_size', 'camera_angle', 'camera_move']) assert.equal(k in req.shots[0], false, k)
  const req2 = buildPlanRequest({ ...base, shots: [planShotCamera(s, [img])] })
  assert.equal(req2.shots[0].shot_size, '特寫')
})

const rootDir = fileURLToPath(new URL('..', import.meta.url))
async function harness() {
  const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost' })
  const previous = new Map()
  const install = (name, value) => { previous.set(name, Object.getOwnPropertyDescriptor(globalThis, name)); Object.defineProperty(globalThis, name, { configurable: true, writable: true, value }) }
  for (const name of ['window', 'document', 'localStorage']) install(name, dom.window[name])
  install('IS_REACT_ACT_ENVIRONMENT', true)
  install('fetch', async () => new Response('{}', { status: 404 }))
  const { act, createElement } = await import('react')
  const { createRoot } = await import('react-dom/client')
  const { createServer } = await import('vite')
  const react = (await import('@vitejs/plugin-react')).default
  const server = await createServer({ configFile: false, root: rootDir, plugins: [react()], cacheDir: '.tmp/vite-v91-tests', server: { middlewareMode: true, hmr: false, ws: false, watch: null } })
  const root = createRoot(document.querySelector('#root'))
  const cleanup = async () => { await act(async () => root.unmount()); await server.close(); dom.window.close(); for (const [n, d] of previous) { if (d) Object.defineProperty(globalThis, n, d); else delete globalThis[n] } }
  return { dom, server, root, act, createElement, cleanup }
}

test('CharGen：預設顯示文生圖模式；放參考圖後徽章自動變圖生圖鎖臉，× 清除回文生圖', async () => {
  const h = await harness()
  try {
    const { default: CharGen } = await h.server.ssrLoadModule('/src/features/director-console/CharGen.tsx')
    const pick = async () => '/static/generated/director/p1/uploads/ref.png'
    await h.act(async () => h.root.render(h.createElement(CharGen, { projectId: 1, onDone() {}, pick })))
    const badge = () => document.querySelector('[data-testid="chargen-mode"]')
    assert.equal(badge().textContent, '文生圖模式')
    assert.equal(document.querySelector('[data-testid="chargen-ref-clear"]'), null)
    const input = document.querySelector('[data-testid="chargen-ref-add"] input[type="file"]')
    Object.defineProperty(input, 'files', { configurable: true, value: [new h.dom.window.File(['x'], 'ref.png', { type: 'image/png' })] })
    await h.act(async () => { input.dispatchEvent(new h.dom.window.Event('change', { bubbles: true })) })
    await h.act(async () => { await new Promise((r) => setTimeout(r, 30)) })
    assert.match(badge().textContent, /圖生圖鎖臉模式（將以該人物鎖臉生三視圖＋頭肩）/)
    assert.ok(document.querySelector('[data-testid="chargen-ref-thumb"]'))
    await h.act(async () => { document.querySelector('[data-testid="chargen-ref-clear"]').dispatchEvent(new h.dom.window.MouseEvent('click', { bubbles: true })) })
    assert.equal(badge().textContent, '文生圖模式')
  } finally { await h.cleanup() }
})

test('ShotStage：有影片時三下拉選「跟隨白模」並顯示提示；沒影片時沒有該選項也沒提示', async () => {
  const h = await harness()
  try {
    const { default: ShotStage } = await h.server.ssrLoadModule('/src/features/director-console/ShotStage.tsx')
    const noop = () => {}
    const props = (media) => ({ pick: async () => null, mode: 'short_drama', shots: [shot()], media: { s1: media }, beats: { status: 'not_built', revision: 0, beats: [] }, onGrammar: noop, onDuration: noop, onNarration: noop, onToggle: noop, onRemove: noop, onAdd: noop, onMedia: noop, castCount: 1, defaultVoice: () => 'v', dialogues: {}, onDialogues: noop, onCommitLine: noop, inherit: {}, seeds: {}, onSeedToggle: noop, onSeed: noop, onInherit: noop, confirmed: {}, onConfirm: noop, onRegen: noop, regenId: null, regenNote: null })
    await h.act(async () => h.root.render(h.createElement(ShotStage, props([vid]))))
    const selects = [...document.querySelectorAll('.dc-caps select')]
    assert.equal(selects.length, 3)
    for (const s of selects) { assert.equal(s.value, 'follow_blockout'); assert.ok([...s.options].some((o) => o.textContent === '跟隨白模')) }
    assert.match(document.querySelector('[data-testid="blockout-hint"]').textContent, /已放入影片 1，鏡位自動跟隨白模防互打/)
    await h.act(async () => h.root.render(h.createElement(ShotStage, props([img]))))
    const after = [...document.querySelectorAll('.dc-caps select')]
    assert.deepEqual(after.map((s) => s.value), ['close_up', 'low', 'push_in'])
    assert.ok(after.every((s) => ![...s.options].some((o) => o.value === 'follow_blockout')))
    assert.equal(document.querySelector('[data-testid="blockout-hint"]'), null)

    const output = { ...shot(), videoUrl: '/static/preview.mp4' }
    const show = (overrides) => h.act(async () => h.root.render(h.createElement(ShotStage, {
      ...props([]), shots: [output], ...overrides,
    })))
    await show({ regenId: output.id, shots: [shot()] })
    assert.equal(document.querySelector('.dc-shot-video'), null, '生成中無現有結果時不顯示播放器')
    await show({})
    const video = () => document.querySelector('.dc-shot-video')
    assert.equal(video().muted, true, '短劇空鏡預設靜音')
    assert.equal(video().controls, true)
    await show({ dialogues: { s1: [{ id: 'd1', roleSlot: 1, text: 'x' }] } })
    assert.equal(video().muted, true, '有台詞的短劇亦預設靜音')
    video().muted = false
    await show({ regenId: output.id })
    assert.equal(video().muted, false, '重算期間保留既有播放器選擇')
    await show({ shots: [{ ...output, videoUrl: '/static/refreshed.mp4' }] })
    assert.equal(video().muted, true, '新成果預設靜音')
    await show({ mode: 'mv', musicVideo: true })
    assert.equal(video().muted, false, 'MV 保留原音')

  } finally { await h.cleanup() }
})
