// W4157 導演台 V6：三獨立頁、模型設定（Strata／LoRA）、Seed 鎖定、鏡位＋H3 提示詞＋LoRA＋Seed 真送 plan/render、Strata 一鍵生稿。
import assert from 'node:assert/strict'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { JSDOM } from 'jsdom'
import { answerGpuConfirm } from './helpers/gpuConfirm.mjs'
import { parseView, clampWeight, toggleLora, setLoraWeight, parseLoraList, parseGeneratedScript, applyGeneratedScript, loadSettings, DEFAULT_SETTINGS, loraPurpose, LORA_LABELS } from '../src/lib/directorV6.ts'
import { formatH3ShotPrompt } from '../src/lib/directorV5.ts'
import { buildPlanRequest, withoutNewFields } from '../src/lib/directorWorkflow.ts'

test('parseView: 只認 drama|mv|models，其他回 drama', () => {
  assert.equal(parseView('?view=mv'), 'mv')
  assert.equal(parseView('?view=models'), 'models')
  assert.equal(parseView('?view=x'), 'drama')
  assert.equal(parseView(''), 'drama')
})

test('LoRA：數值夾在 0～2；預設不掛；可多選、取消', () => {
  assert.equal(clampWeight(3), 2)
  assert.equal(clampWeight(-1), 0)
  assert.equal(clampWeight(Number.NaN), 1)
  assert.equal(clampWeight(0.73), 0.75)
  assert.deepEqual(DEFAULT_SETTINGS.videoLoras, [])
  assert.deepEqual(DEFAULT_SETTINGS.imageLoras, [])
  assert.equal(DEFAULT_SETTINGS.textBaseUrl, 'http://127.0.0.1:1234/v1')
  let l = toggleLora([], 'a')
  l = toggleLora(l, 'b')
  assert.deepEqual(l, [{ name: 'a', weight: 1 }, { name: 'b', weight: 1 }])
  l = setLoraWeight(l, 'b', 5)
  assert.equal(l[1].weight, 2)
  assert.deepEqual(toggleLora(l, 'a').map((x) => x.name), ['b'])
})

test('parseLoraList: 接受字串陣列或 {loras:[{name,kind}]}，依 kind 分影像／影片', () => {
  assert.deepEqual(parseLoraList(['x.safetensors']), { image: ['x.safetensors'], video: ['x.safetensors'] })
  assert.deepEqual(parseLoraList({ loras: [{ name: 'i', kind: 'image' }, { name: 'v', kind: 'video' }, { name: 'both' }] }), { image: ['i', 'both'], video: ['v', 'both'] })
  assert.deepEqual(parseLoraList(null), { image: [], video: [] })
})

test('loadSettings: 壞資料回預設並夾數值', () => {
  const store = { getItem: () => JSON.stringify({ textModel: 'm', videoLoras: [{ name: 'v', weight: 9 }, { bad: 1 }] }) }
  const s = loadSettings(store, 35)
  assert.equal(s.textModel, 'm')
  assert.equal(s.textBaseUrl, DEFAULT_SETTINGS.textBaseUrl)
  assert.deepEqual(s.videoLoras, [{ name: 'v', weight: 2 }])
  assert.deepEqual(loadSettings({ getItem: () => '{oops' }, 35), DEFAULT_SETTINGS)
})

test('formatH3ShotPrompt: 寫入鏡頭大小／機位／運鏡，不寫節拍', () => {
  const p = formatH3ShotPrompt({ shotNo: 1, narration: '抬頭', media: [], cast: [], dialogues: [], camera: { shotSize: 'medium_close', cameraAngle: 'low', cameraMovement: 'push_in' } })
  assert.match(p, /Camera: medium close-up, low angle, push in/)
  const withLegacyPrefix = formatH3ShotPrompt({
    shotNo: 1, narration: '中近景／平視角／固定鏡：Rain hits the umbrella.',
    media: [], cast: [], dialogues: [],
    camera: { shotSize: 'medium_close', cameraAngle: 'eye_level', cameraMovement: 'static' },
  })
  assert.match(withLegacyPrefix, /^\[Shot 1\] Rain hits the umbrella\.\nCamera: medium close-up, eye level, locked-off\.$/)

  assert.doesNotMatch(p, /節拍/)
})

const shot = (n, extra = {}) => ({ id: `shot-${n}`, shot_no: n, narration: `第${n}鏡`, visual: '', durationSec: 5, selected: true, ...extra })
const base = { mode: 'short_drama', refCap: 6, selectedModels: ['m'], allowedModels: ['m'], characterRefs: [], extraRefs: [], projectId: 35 }

test('buildPlanRequest: 送 H3 完整 prompt、鎖定的 seed、影片 loras；未鎖 seed 不送', () => {
  const req = buildPlanRequest({ ...base, shots: [shot(1), shot(2)], promptFor: (s) => `H3:${s.shot_no}`, seeds: { 'shot-2': 42 }, loras: [{ name: 'v', weight: 0.8 }] })
  assert.equal(req.shots[0].prompt, 'H3:1')
  assert.equal('seed' in req.shots[0], false)
  assert.equal(req.shots[1].seed, 42)
  assert.deepEqual(req.shots[1].loras, [{ name: 'v', weight: 0.8 }])
  const plain = buildPlanRequest({ ...base, shots: [shot(1)] })
  assert.equal('loras' in plain.shots[0], false)
  assert.equal(plain.shots[0].prompt, '第1鏡')
})

test('withoutNewFields: 舊後端 422 降級拿掉 loras／no_subtitles／audio_mode，保留 prompt 與 seed', () => {
  const req = buildPlanRequest({ ...base, shots: [shot(1)], promptFor: () => 'P', seeds: { 'shot-1': 7 }, loras: [{ name: 'v', weight: 1 }], noSubtitles: true, audioMode: 'bed' })
  const old = withoutNewFields(req)
  assert.equal('loras' in old.shots[0], false)
  assert.equal(old.shots[0].seed, 7)
  assert.equal(old.shots[0].prompt, 'P')
  assert.equal('no_subtitles' in old, false)
  assert.ok(req.shots[0].loras, '不改原物件')
})

const gen = { shots: [
  { visual: '近景：小雨抬頭', shot_size: 'medium_close', camera_angle: 'eye_level', camera_movement: 'push_in', dialogues: [{ role_slot: 1, text: '歡迎光臨' }] },
  { description: '全景：客人推門', shot_size: 'bogus', dialogues: [{ role_slot: 2, text: '一杯咖啡' }, { role_slot: 9, text: '壞' }, { role_slot: 1, text: '' }] },
] }

test('parseGeneratedScript: 正規化鏡位、角色只收 1～3、空台詞丟掉', () => {
  const s = parseGeneratedScript(gen)
  assert.equal(s.length, 2)
  assert.equal(s[0].narration, '近景：小雨抬頭')
  assert.equal(s[0].shotSize, 'medium_close')
  assert.equal(s[1].narration, '全景：客人推門')
  assert.equal(s[1].shotSize, undefined)
  assert.deepEqual(s[1].dialogues, [{ roleSlot: 2, text: '一杯咖啡', emotion: '平靜' }])
  assert.deepEqual(parseGeneratedScript({}), [])
})

test('applyGeneratedScript: 產生鏡頭卡＋台詞（角色對應）＋鏡位標為手動不被覆蓋；缺的鏡位自動預填', () => {
  const r = applyGeneratedScript(parseGeneratedScript(gen), (slot) => `voice-${slot}`)
  assert.equal(r.shots.length, 2)
  assert.equal(r.shots[0].shotSize, 'medium_close')
  assert.ok(r.shots[0].manualFields.includes('cameraMovement'))
  assert.ok(r.shots[1].shotSize, '預填')
  assert.deepEqual(r.dialogues[r.shots[1].id].map((d) => [d.roleSlot, d.text, d.voice]), [[2, '一杯咖啡', 'voice-2']])
  assert.match(r.script, /近景：小雨抬頭\n全景：客人推門/)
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
  const server = await createServer({ configFile: false, root: rootDir, plugins: [react()], cacheDir: '.tmp/vite-v6-tests', server: { middlewareMode: true, hmr: false, ws: false, watch: null } })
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

test('V6 三獨立頁：短劇頁沒有 MV 工作台與模型設定；MV 頁沒有台詞與生稿；模型頁只有設定', async () => {
  for (const [view, has, hasNot] of [
    ['drama', ['shot-stage', 'auto-shot-row', 'add-line'], ['mv-workbench', 'models-page']],
    ['mv', ['shot-stage', 'mv-workbench'], ['auto-shot-row', 'add-line', 'models-page']],
    ['models', ['models-page', 'strata-settings', 'lora-image', 'lora-video'], ['shot-stage', 'mv-workbench', 'global-bar', 'auto-shot-row']],
  ]) {
    const h = await harness(status())
    try {
      await mountPage(h, view)
      await wait()
      for (const id of has) assert.ok(document.querySelector(`[data-testid="${id}"]`), `${view} has ${id}`)
      for (const id of hasNot) assert.equal(document.querySelector(`[data-testid="${id}"]`), null, `${view} lacks ${id}`)
      const tab = document.querySelector(`[data-testid="view-${view}"]`)
      assert.equal(tab.getAttribute('aria-current'), 'page')
    } finally { await h.cleanup() }
  }
})

test('V6 頁籤切換同步 URL 並只渲染該工作區', async () => {
  const h = await harness(status())
  try {
    await mountPage(h, 'drama')
    await click(h.dom, document.querySelector('[data-testid="view-models"]'))
    assert.ok(document.querySelector('[data-testid="models-page"]'))
    assert.equal(document.querySelector('[data-testid="shot-stage"]'), null)
    assert.match(document.querySelector('[data-testid="view-models"]').getAttribute('href') ?? '', /view=models/)
  } finally { await h.cleanup() }
})

test('V6 模型頁：LoRA 清單來自 /loras，勾選後出現 0～2 滑桿；空清單顯示友善提示', async () => {
  const h = await harness(status((url) => url.includes('/director-workflow/loras') ? Response.json({ loras: [{ name: 'film_grain', kind: 'video' }] }) : new Response('{}', { status: 404 })))
  try {
    await mountPage(h, 'models')
    await wait()
    const video = document.querySelector('[data-testid="lora-video"]')
    const box = video.querySelector('input[type=checkbox]')
    assert.ok(box)
    await click(h.dom, box)
    const slider = video.querySelector('input[type=range]')
    assert.equal(slider.min, '0')
    assert.equal(slider.max, '2')
    assert.match(document.querySelector('[data-testid="lora-image"]').textContent, /尚無可用/)
    assert.equal(document.querySelector('[data-testid="strata-url"]').value, 'http://127.0.0.1:1234/v1')
  } finally { await h.cleanup() }
})

test('V6 Seed 鎖定：預設隨機，點一下鎖定數字可編輯，再點回隨機', async () => {
  const h = await harness(status())
  try {
    await mountPage(h)
    const card = document.querySelector('[data-testid="shot-card"]')
    const btn = card.querySelector('[data-testid="seed-toggle"]')
    assert.match(btn.textContent, /隨機 Seed/)
    assert.equal(card.querySelector('[data-testid="seed-value"]'), null)
    await click(h.dom, btn)
    const input = card.querySelector('[data-testid="seed-value"]')
    assert.ok(Number.isInteger(Number(input.value)))
    await setValue(h.dom, input, '1234')
    assert.equal(card.querySelector('[data-testid="seed-value"]').value, '1234')
    await click(h.dom, card.querySelector('[data-testid="seed-toggle"]'))
    assert.equal(card.querySelector('[data-testid="seed-value"]'), null)
  } finally { await h.cleanup() }
})

test('V6 單鏡重生成：送 H3 prompt（含鏡位）＋鎖定 seed＋影片 loras', async () => {
  const calls = []
  const h = await harness(status((url, init) => {
    calls.push([url, init?.body])
    if (url.includes('/director-workflow/render')) return Response.json({ results: [] })
    // W4361：影片 LoRA 以專案已儲存設定（後端回讀）派發，不再直接取 localStorage。
    if (url.includes('/director-workflow/lora-settings/35')) return Response.json({ settings: { imageLoras: [], videoLoras: [{ name: 'film_grain', weight: 0.6 }] } })
    return new Response('{}', { status: 404 })
  }))
  try {
    answerGpuConfirm(h.dom, () => true)
    await mountPage(h)
    const card = document.querySelector('[data-testid="shot-card"]')
    await click(h.dom, card.querySelector('[data-testid="seed-toggle"]'))
    await setValue(h.dom, card.querySelector('[data-testid="seed-value"]'), '777')
    await click(h.dom, card.querySelector('[data-testid="regen-shot"]'))
    await wait()
    const sent = calls.filter(([u]) => u.includes('/render'))
    assert.ok(sent.length >= 1)
    const body = JSON.parse(sent[0][1])
    const s = body.shots[0]
    assert.match(s.prompt, /\[Shot \d+\]/)
    assert.match(s.prompt, /Camera:/)
    assert.equal(s.seed, 777)
    assert.deepEqual(s.loras, [{ name: 'film_grain', weight: 0.6 }])
  } finally { await h.cleanup() }
})

test('V6 Strata 一鍵生稿：呼叫 generate-script 後填入鏡頭卡、台詞與鏡位；失敗清楚提示', async () => {
  const calls = []
  const h = await harness(status((url, init) => {
    calls.push([url, init?.body])
    if (url.includes('/director-workflow/generate-script')) return Response.json(gen)
    return new Response('{}', { status: 404 })
  }))
  try {
    await mountPage(h)
    await setValue(h.dom, document.querySelector('#dc-script'), '雨夜便利店的相遇')
    await click(h.dom, document.querySelector('[data-testid="auto-shot"]'))
    await wait(150)
    const body = JSON.parse(calls.find(([u]) => u.includes('generate-script'))[1])
    assert.equal(body.idea, '雨夜便利店的相遇')
    assert.equal(body.text_base_url, 'http://127.0.0.1:1234/v1')
    assert.ok(Number.isInteger(body.shot_count) && body.shot_count > 0)
    assert.ok(Array.isArray(body.characters))
    const cards = [...document.querySelectorAll('[data-testid="shot-card"]')]
    assert.equal(cards.length, 2)
    assert.equal(cards[0].querySelector('textarea').value, '近景：小雨抬頭')
    assert.equal(cards[1].querySelector('[data-testid="line-text"]').value, '一杯咖啡')
  } finally { await h.cleanup() }
  const h2 = await harness(status())
  try {
    await mountPage(h2)
    await setValue(h2.dom, document.querySelector('#dc-script'), 'x')
    await click(h2.dom, document.querySelector('[data-testid="auto-shot"]'))
    await wait(150)
    assert.match(document.querySelector('[data-testid="auto-shot-note"]').textContent, /本地文字模型/)
  } finally { await h2.cleanup() }
})

// W4267：六顆 LoRA 繁中用途文案（顯示用；檔名＝ID 不變）
test('loraPurpose maps the six known LoRA filenames to Traditional Chinese purposes', () => {
  assert.equal(loraPurpose('mvmt_h3_lora_v1_500.safetensors'), '讓人物動作更自然')
  assert.equal(loraPurpose('MMH3-Realism-V2-HyperFlow-ref2va.safetensors'), '加強畫面寫實感')
  assert.equal(loraPurpose('H3_Cinematic_V2.0.safetensors'), '加強電影感打光')
  assert.equal(loraPurpose('Motion_Repair_V2.safetensors'), '改善動作連貫性')
  assert.equal(loraPurpose('H3_Image_Fidelity_E10.safetensors'), '加強三視圖人物一致性')
  assert.equal(loraPurpose('superdetail_h3_v2.safetensors'), '加強皮膚與布料細節')
  // 無 .safetensors 結尾也匹配（名稱可能不帶附檔名）
  assert.equal(loraPurpose('mvmt_h3_lora_v1_500'), '讓人物動作更自然')
  // 未知 LoRA／空值 → 空字串（顯示層不加文案）
  assert.equal(loraPurpose('some_other_lora.safetensors'), '')
  assert.equal(loraPurpose(''), '')
  assert.equal(Object.keys(LORA_LABELS).length, 6)
})
