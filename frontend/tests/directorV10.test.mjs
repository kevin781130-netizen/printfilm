// W4176 導演台 V10：場景 1–3 定稿（Scene Bible）—雙頁籤、無人空景生成、分鏡綁場景自動置於圖片列尾端、SKILL 防黏背景融合護欄。
import assert from 'node:assert/strict'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { JSDOM } from 'jsdom'
import { answerGpuConfirm } from './helpers/gpuConfirm.mjs'
import { emptyScenes, scenesFromStatus, applyGeneratedScene, buildSceneGenBody, placeSceneMedia, sceneSlotsOf, SCENE_GUARD, sceneDirection, LIGHTING_EN, LIGHTINGS } from '../src/lib/directorV10.ts'
import { formatH3ShotPrompt } from '../src/lib/directorV5.ts'
import { mediaToPlanRefs } from '../src/lib/shotMedia.ts'
import { parseDirectorStatus } from '../src/lib/directorWorkflow.ts'

const img = (n, origin = 'manual') => ({ id: `i${n}`, kind: 'image', url: `/static/i${n}.png`, origin, label: `圖${n}` })
const scenes = () => {
  const s = emptyScenes()
  s[0] = { ...s[0], name: '便利店', lighting: '雨夜霓虹', main: '/static/scene1_main.png', reverse: '/static/scene1_reverse.png' }
  s[1] = { ...s[1], main: '/static/scene2_main.png' }
  return s
}

test('emptyScenes／scenesFromStatus：3 槽、依 scene_slot＋angle 回填既有檔、保留名稱光影', () => {
  const s = emptyScenes()
  assert.deepEqual(s.map((x) => x.slot), [1, 2, 3])
  const named = [{ ...s[0], name: '便利店', lighting: '雨夜霓虹' }, s[1], s[2]]
  const out = scenesFromStatus(named, [{ scene_slot: 1, angle: 'main', url: '/static/p/scene1_main.png' }, { scene_slot: 3, angle: 'reverse', url: '/static/p/scene3_reverse.png' }, { scene_slot: 9, angle: 'main', url: '/static/x.png' }, { scene_slot: 2, angle: 'main', url: 'http://evil' }])
  assert.deepEqual([out[0].main, out[0].name, out[0].lighting], ['/static/p/scene1_main.png', '便利店', '雨夜霓虹'])
  assert.equal(out[1].main, '')
  assert.equal(out[2].reverse, '/static/p/scene3_reverse.png')
})

test('parseDirectorStatus 帶出 scene_refs', () => {
  const st = parseDirectorStatus({ generated: [], assembled_url: null, assembled_stale: false, scene_refs: [{ scene_slot: 1, angle: 'main', url: '/static/p/scene1_main.png' }] })
  assert.deepEqual(st.scene_refs, [{ scene_slot: 1, angle: 'main', url: '/static/p/scene1_main.png' }])
})

test('applyGeneratedScene：依 angle 填主景／反打角＋名稱光影；格式不對回 null', () => {
  const out = applyGeneratedScene(emptyScenes(), { scene_slot: 2, name: '天台', angle: 'reverse', lighting: '黃昏暖光', mode: 't2i', url: '/static/p/scene2_reverse.png' })
  assert.deepEqual([out[1].reverse, out[1].main, out[1].name, out[1].lighting], ['/static/p/scene2_reverse.png', '', '天台', '黃昏暖光'])
  assert.equal(applyGeneratedScene(emptyScenes(), { scene_slot: 2, angle: 'main', url: 'blob:x' }), null)
  assert.equal(applyGeneratedScene(emptyScenes(), { scene_slot: 5, angle: 'main', url: '/static/a.png' }), null)
})

test('buildSceneGenBody：文生圖不帶 ref；圖生圖只帶 /static 參考', () => {
  const base = { slot: 1, name: ' 便利店 ', desc: ' 24h 店內 ', lighting: '雨夜霓虹', angle: 'main' }
  assert.deepEqual(buildSceneGenBody(base), { scene_slot: 1, name: '便利店', description: '24h 店內', lighting: '雨夜霓虹', angle: 'main', confirm_gpu: true })
  assert.equal(buildSceneGenBody({ ...base, refUrl: '/static/r.png' }).ref_image_url, '/static/r.png')
  assert.equal('ref_image_url' in buildSceneGenBody({ ...base, refUrl: 'blob:x' }), false)
})

test('placeSceneMedia：場景圖放圖片列尾端、不蓋角色與手動圖；換場景替換、無場景移除；含反打角才送 2 張', () => {
  const items = [img(1, 'character_auto'), img(2), { id: 'a', kind: 'audio', url: '/static/a.wav', origin: 'manual', label: '' }]
  const r1 = placeSceneMedia(items, scenes(), { slot: 1, reverse: false })
  const imgs = r1.items.filter((i) => i.kind === 'image')
  assert.deepEqual(imgs.map((i) => i.url), ['/static/i1.png', '/static/i2.png', '/static/scene1_main.png'])
  assert.equal(imgs[2].origin, 'scene_auto')
  assert.equal(r1.items.length, 4)
  const r2 = placeSceneMedia(r1.items, scenes(), { slot: 1, reverse: true })
  assert.deepEqual(r2.items.filter((i) => i.origin === 'scene_auto').map((i) => i.url), ['/static/scene1_main.png', '/static/scene1_reverse.png'])
  const r3 = placeSceneMedia(r2.items, scenes(), { slot: 2, reverse: true })
  assert.deepEqual(r3.items.filter((i) => i.origin === 'scene_auto').map((i) => i.url), ['/static/scene2_main.png'], '場景 2 沒反打角')
  const r4 = placeSceneMedia(r3.items, scenes(), { slot: 0, reverse: false })
  assert.equal(r4.items.some((i) => i.origin === 'scene_auto'), false)
  assert.deepEqual(r4.items.map((i) => i.id), items.map((i) => i.id), '回到原樣')
  const r5 = placeSceneMedia(items, scenes(), { slot: 3, reverse: false })
  assert.equal(r5.items.some((i) => i.origin === 'scene_auto'), false, '未定稿場景不放')
})

test('placeSceneMedia：守 9 圖／總 12 上限，放不下就回報 dropped 不擠掉既有素材', () => {
  const nine = Array.from({ length: 9 }, (_, i) => img(i + 1))
  const r = placeSceneMedia(nine, scenes(), { slot: 1, reverse: true })
  assert.equal(r.items.length, 9)
  assert.equal(r.dropped, 2)
  const eight = Array.from({ length: 8 }, (_, i) => img(i + 1))
  const audios = Array.from({ length: 3 }, (_, i) => ({ id: `a${i}`, kind: 'audio', url: `/static/a${i}.wav`, origin: 'manual', label: '' }))
  const r2 = placeSceneMedia([...eight, ...audios], scenes(), { slot: 1, reverse: true })
  assert.equal(r2.items.filter((i) => i.origin === 'scene_auto').length, 1, '總數 12 只剩 1 格')
  assert.equal(r2.dropped, 1)
})

test('場景圖走 refs 且排在手動圖之後；H3 提示詞標註場景定稿空景＋融合護欄', () => {
  const items = placeSceneMedia([img(1, 'character_auto'), img(2)], scenes(), { slot: 1, reverse: false }).items
  assert.deepEqual(mediaToPlanRefs(items).refs, ['/static/i2.png', '/static/scene1_main.png'])
  assert.deepEqual(mediaToPlanRefs(items).characterRefs, ['/static/i1.png'])
  const p = formatH3ShotPrompt({ shotNo: 1, narration: '雨夜', media: items, cast: [{ slot: 1, name: '角色 1', urls: ['/static/i1.png'] }], dialogues: [] })
  assert.match(p, /<Picture 3>: locked environment reference/)
  assert.ok(p.includes(`<Picture 3> ${SCENE_GUARD}`), p)
  assert.match(SCENE_GUARD, /Match the environment and lighting, including rim light, contact shadows, and shallow depth of field/)
  assert.doesNotMatch(formatH3ShotPrompt({ shotNo: 1, narration: 'x', media: [img(2)], cast: [], dialogues: [] }), /融入環境/)
})

test('sceneSlotsOf：生稿 scene_slot 1..3 對到鏡頭 id，其他忽略', () => {
  assert.deepEqual(sceneSlotsOf({ shots: [{ scene_slot: 2 }, { scene_slot: null }, { scene_slot: 7 }, { scene_slot: 1 }] }, [{ id: 'a' }, { id: 'b' }, { id: 'c' }, { id: 'd' }]), { a: 2, d: 1 })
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
  const server = await createServer({ configFile: false, root: rootDir, plugins: [react()], cacheDir: '.tmp/vite-v10-tests', server: { middlewareMode: true, hmr: false, ws: false, watch: null } })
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

const sceneStatus = (extra) => async (url, init) => {
  if (url.includes('/director-workflow/status/')) return Response.json({ ...statusBody, scene_refs: [{ scene_slot: 1, angle: 'main', url: '/static/generated/director/p35/scene1_main.png' }] })
  return extra ? extra(String(url), init) : new Response('{}', { status: 404 })
}

test('V10 前置區雙頁籤：角色 1–3｜場景 1–3；場景頁 3 張卡、從 status 回填場景 1、生成面板預設收合', async () => {
  const h = await harness(sceneStatus())
  try {
    await mountPage(h)
    const tabs = [...document.querySelectorAll('[role="tab"]')].map((t) => t.textContent)
    assert.deepEqual(tabs, ['角色 1–3', '場景 1–3'])
    assert.ok(document.querySelector('[data-testid="cast-row"]'), '預設角色頁')
    assert.equal(document.querySelector('[data-testid="scene-card"]'), null)
    await click(h.dom, document.querySelector('[data-testid="tab-scenes"]'))
    assert.equal(document.querySelector('[data-testid="cast-row"]'), null)
    const cards = [...document.querySelectorAll('[data-testid="scene-card"]')]
    assert.equal(cards.length, 3)
    assert.equal(cards[0].querySelector('img')?.getAttribute('src'), '/static/generated/director/p35/scene1_main.png')
    assert.ok(cards[0].querySelector('[data-testid="scene-add-reverse"]'), '反打角預設是小按鈕')
    const gen = document.querySelector('[data-testid="scenegen"]')
    assert.ok(gen && gen.tagName === 'DETAILS' && !gen.open)
  } finally { await h.cleanup() }
})

test('V10 生成無人空景：GPU 確認後送 generate-scene（文生圖），回填場景 2 主景', async () => {
  const calls = []
  const h = await harness(sceneStatus((url, init) => {
    if (url.includes('/generate-scene/35')) { const b = JSON.parse(init.body); calls.push(b); return Response.json({ scene_slot: b.scene_slot, name: b.name, angle: b.angle, lighting: b.lighting, mode: 't2i', url: `/static/generated/director/p35/scene${b.scene_slot}_${b.angle}.png` }) }
    return new Response('{}', { status: 404 })
  }))
  try {
    let n = 0
    answerGpuConfirm(h.dom, () => (n += 1) > 1)
    await mountPage(h)
    await click(h.dom, document.querySelector('[data-testid="tab-scenes"]'))
    const g = document.querySelector('[data-testid="scenegen"]')
    await setValue(h.dom, g.querySelector('[data-testid="scenegen-slot"]'), '2', 'change')
    await setValue(h.dom, g.querySelector('[data-testid="scenegen-name"]'), '天台')
    await setValue(h.dom, g.querySelector('[data-testid="scenegen-desc"]'), '城市頂樓水塔旁')
    await setValue(h.dom, g.querySelector('[data-testid="scenegen-lighting"]'), '黃昏暖光', 'change')
    assert.match(g.querySelector('[data-testid="scenegen-mode"]').textContent, /文生圖/)
    const go = g.querySelector('[data-testid="scenegen-go"]')
    assert.match(go.textContent, /生成無人空景（使用 GPU）/)
    await click(h.dom, go)
    await wait()
    assert.equal(calls.length, 0, '取消確認不送')
    await click(h.dom, go)
    await wait()
    assert.deepEqual(calls, [{ scene_slot: 2, name: '天台', description: '城市頂樓水塔旁', lighting: '黃昏暖光', angle: 'main', confirm_gpu: true }])
    const card = document.querySelectorAll('[data-testid="scene-card"]')[1]
    assert.equal(card.querySelector('img')?.getAttribute('src'), '/static/generated/director/p35/scene2_main.png')
    assert.match(card.textContent, /天台/)
    assert.match(card.textContent, /黃昏暖光/)
  } finally { await h.cleanup() }
})

test('V10 分鏡選場景 1：場景圖自動放圖片列尾端（場景徽章）、SKILL 提示詞帶融合護欄；切無場景移除；render 帶 refs', async () => {
  const renders = []
  const h = await harness(sceneStatus((url, init) => {
    if (url.includes('/render')) { renders.push(JSON.parse(init.body)); return Response.json({ results: [] }) }
    return new Response('{}', { status: 404 })
  }))
  try {
    answerGpuConfirm(h.dom, () => true)
    await mountPage(h)
    await click(h.dom, document.querySelector('[data-testid="fit-all"]'))
    // 空鏡不貼角色圖：取已貼上角色鎖臉的那一鏡
    const card = [...document.querySelectorAll('[data-testid="shot-card"]')].find((c) => c.querySelector('[data-testid="auto-badge"]'))
    const sel = card.querySelector('[data-testid="shot-scene"]')
    assert.deepEqual([...sel.options].map((o) => o.textContent.replace(/（.*）/, '')), ['無場景', '場景 1', '場景 2', '場景 3'])
    await setValue(h.dom, sel, '1', 'change')
    await wait(50)
    const tiles = [...card.querySelectorAll('[data-testid$="-image"] li img')].map((i) => i.getAttribute('src'))
    assert.equal(tiles.at(-1), '/static/generated/director/p35/scene1_main.png', '尾端')
    assert.equal(tiles[0], '/static/g/head.png', '角色鎖臉在前')
    assert.ok(card.querySelector('[data-testid="scene-badge"]'))
    assert.match(card.querySelector('[data-testid="skill-prompt"]').textContent, /locked environment reference.*\n?[\s\S]*Match the environment and lighting/)
    await click(h.dom, card.querySelector('[data-testid="regen-shot"]'))
    await wait()
    assert.equal(renders[0].shots[0].refs.at(-1), '/static/generated/director/p35/scene1_main.png')
    // W4377：範例鏡「賽車駛過舊街」沒有人物也沒台詞＝無人鏡，送出時不帶角色鎖臉圖（素材列仍顯示）。
    assert.deepEqual(renders[0].shots[0].character_refs, [])
    await setValue(h.dom, sel, '0', 'change')
    await wait(50)
    assert.equal(card.querySelector('[data-testid="scene-badge"]'), null)
    assert.ok(card.querySelector('[data-testid="auto-badge"]'), '角色圖不受影響')
  } finally { await h.cleanup() }
})

test('V10 自動拆鏡回 scene_slot：自動預填該鏡場景並放入場景圖', async () => {
  const h = await harness(sceneStatus((url) => {
    if (url.includes('/generate-script')) return Response.json({ shots: [{ narration: '店內', scene_slot: 1, dialogues: [] }, { narration: '街口', scene_slot: null, dialogues: [] }] })
    return new Response('{}', { status: 404 })
  }))
  try {
    await mountPage(h)
    await setValue(h.dom, document.querySelector('#dc-script'), '重逢')
    await click(h.dom, document.querySelector('[data-testid="auto-shot"]'))
    await wait(200)
    const cards = [...document.querySelectorAll('[data-testid="shot-card"]')]
    assert.equal(cards[0].querySelector('[data-testid="shot-scene"]').value, '1')
    assert.equal(cards[1].querySelector('[data-testid="shot-scene"]').value, '0')
    assert.ok(cards[0].querySelector('[data-testid="scene-badge"]'))
  } finally { await h.cleanup() }
})

// ---- W4453：3 個場景槽的選取與帶入提示詞（光影不依賴場景圖是否已定稿）----
test('sceneDirection：5 種光影都有英文句；無場景／不存在的槽／未知光影回 null；中文場景名不進提示詞', () => {
  assert.deepEqual(Object.keys(LIGHTING_EN).sort(), [...LIGHTINGS].sort())
  const all = emptyScenes()
  for (const [i, l] of LIGHTINGS.entries()) {
    const sc = [...all]; sc[0] = { ...sc[0], lighting: l, name: '便利店' }
    const line = sceneDirection(sc, { slot: 1, reverse: false })
    assert.equal(line, `Scene 1 lighting: ${LIGHTING_EN[l]}.`, l)
    assert.doesNotMatch(line, /[\u3000-\u9fff]/)
    void i
  }
  assert.equal(sceneDirection(all, { slot: 0, reverse: false }), null)
  assert.equal(sceneDirection(all, undefined), null)
  assert.equal(sceneDirection(all, { slot: 4, reverse: false }), null)
  const odd = emptyScenes(); odd[1] = { ...odd[1], lighting: '不存在的光影' }
  assert.equal(sceneDirection(odd, { slot: 2, reverse: false }), null)
  const named = emptyScenes(); named[2] = { ...named[2], lighting: '自然日景', name: 'Bus stop' }
  assert.equal(sceneDirection(named, { slot: 3, reverse: false }), 'Scene 3 lighting: natural daylight. Location: Bus stop.')
})

test('場景槽 1–3 各自綁鏡：每鏡帶入自己的場景圖（尾端）＋自己的光影句；場景未定稿也帶光影；提示詞無中文', () => {
  const sc = emptyScenes()
  sc[0] = { ...sc[0], name: '車內', lighting: '雨夜霓虹', main: '/static/s1.png' }
  sc[1] = { ...sc[1], name: '公車站', lighting: '冷調夜景', main: '/static/s2.png' }
  sc[2] = { ...sc[2], name: '黎明', lighting: '自然日景', main: '' } // 未定稿：沒有圖
  const cast = [{ slot: 1, name: '甲', urls: ['/static/h1.png'] }]
  const chars = [{ id: 'c1', kind: 'image', url: '/static/h1.png', origin: 'character_auto', label: '角色圖 1' }]
  const out = {}
  for (const slot of [1, 2, 3]) {
    const pick = { slot, reverse: false }
    const placed = placeSceneMedia(chars, sc, pick).items
    const prompt = formatH3ShotPrompt({ shotNo: slot, narration: 'A quiet street.', media: placed, cast, dialogues: [], sceneDirection: sceneDirection(sc, pick) })
    out[slot] = { urls: placed.filter((i) => i.kind === 'image').map((i) => i.url), prompt }
  }
  assert.deepEqual(out[1].urls, ['/static/h1.png', '/static/s1.png'])
  assert.deepEqual(out[2].urls, ['/static/h1.png', '/static/s2.png'])
  assert.deepEqual(out[3].urls, ['/static/h1.png'], '槽 3 未定稿＝不送圖')
  assert.match(out[1].prompt, /Scene 1 lighting: rainy night with neon lights\./)
  assert.match(out[2].prompt, /Scene 2 lighting: cool-toned night\./)
  assert.match(out[3].prompt, /Scene 3 lighting: natural daylight\./)
  for (const slot of [1, 2, 3]) {
    assert.equal((out[slot].prompt.match(/lighting:/g) ?? []).length, 1)
    assert.doesNotMatch(out[slot].prompt, /[\u3000-\u9fff]/)
    assert.ok(out[slot].prompt.indexOf('Scene') > out[slot].prompt.indexOf('[Shot'))
  }
  const none = formatH3ShotPrompt({ shotNo: 9, narration: 'x', media: chars, cast, dialogues: [], sceneDirection: sceneDirection(sc, { slot: 0, reverse: false }) })
  assert.doesNotMatch(none, /lighting:/)
})
