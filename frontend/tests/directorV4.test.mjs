// W4151 導演台 V4：三排直選素材列、9/3/3/12 鎖、語音試聽與降級、單鏡重生成請求體、逐鏡確認進度。
import assert from 'node:assert/strict'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { JSDOM } from 'jsdom'
import { answerGpuConfirm } from './helpers/gpuConfirm.mjs'
import { buildSingleShotRender, confirmProgress, mediaRows, quotaLine } from '../src/lib/directorV4.ts'
import { createVoicePreview } from '../src/lib/voicePreview.ts'

const item = (kind, n, origin = 'manual') => ({ id: `${kind}${n}`, kind, url: `/static/${kind}${n}`, origin, label: `${kind}${n}` })
const fill = (kind, n) => Array.from({ length: n }, (_, i) => item(kind, i + 1))

test('mediaRows: 三排固定順序 圖片/音訊/影片 與各自上限', () => {
  const rows = mediaRows([item('video', 1), item('image', 1), item('audio', 1), item('image', 2)])
  assert.deepEqual(rows.map((r) => [r.kind, r.label, r.count, r.limit]), [['image', '圖片', 2, 9], ['audio', '音訊', 1, 3], ['video', '影片', 1, 3]])
  assert.deepEqual(rows[0].items.map((i) => i.id), ['image1', 'image2'])
  assert.ok(rows.every((r) => r.canAdd))
})

test('mediaRows: 單排滿 9/3/3 只鎖該排；總數 12 全鎖', () => {
  for (const [kind, n] of [['image', 9], ['audio', 3], ['video', 3]]) {
    const rows = mediaRows(fill(kind, n))
    for (const r of rows) assert.equal(r.canAdd, r.kind !== kind, `${kind} full -> ${r.kind}`)
  }
  const all = mediaRows([...fill('image', 6), ...fill('audio', 3), ...fill('video', 3)])
  assert.ok(all.every((r) => !r.canAdd))
  assert.match(all[0].reason, /12/)
})

test('quotaLine: 已用 total/12 · 尚可加 12-total 格', () => {
  assert.equal(quotaLine([]), '已用 0/12 · 尚可加 12 格')
  assert.equal(quotaLine(fill('image', 5)), '已用 5/12 · 尚可加 7 格')
  assert.equal(quotaLine([...fill('image', 9), ...fill('audio', 3)]), '已用 12/12 · 尚可加 0 格')
})

const req = {
  project_id: 35, mode: 'short_drama', ref_cap: 6, models: ['m'], allowed_models: ['m'], no_subtitles: true, audio_mode: 'bgm',
  shots: [{ shot_no: 1, prompt: 'a', duration_s: 5, refs: [], character_refs: [] }, { shot_no: 2, prompt: 'b', duration_s: 6, refs: [], character_refs: [] }],
}

test('buildSingleShotRender: 只送該鏡、confirm_gpu=true、去掉 render 不收的 audio_mode', () => {
  const body = buildSingleShotRender(req, 2)
  assert.deepEqual(body.shots.map((s) => s.shot_no), [2])
  assert.equal(body.confirm_gpu, true)
  assert.equal('audio_mode' in body, false)
  assert.equal(body.project_id, 35)
  assert.equal(body.no_subtitles, true)
  assert.equal(req.shots.length, 2, '不改原物件')
  assert.equal(buildSingleShotRender(req, 9), null)
  assert.equal(buildSingleShotRender(null, 1), null)
})

test('confirmProgress: 只算進成片的鏡；全部確認才 complete', () => {
  const shots = [{ id: 'a', selected: true }, { id: 'b', selected: true }, { id: 'c', selected: false }]
  assert.deepEqual(confirmProgress(shots, { a: true, c: true }), { done: 1, total: 2, complete: false, label: '已確認 1/2 鏡' })
  assert.equal(confirmProgress(shots, { a: true, b: true }).complete, true)
  assert.equal(confirmProgress([], {}).complete, false)
})

function fakeDeps({ ok = true } = {}) {
  const log = []
  const audios = []
  return {
    log, audios,
    deps: {
      fetchAudio: async (text, voice) => { log.push(['fetch', text, voice]); if (!ok) throw Object.assign(new Error('nf'), { status: 404 }); return new Blob(['x'], { type: 'audio/mpeg' }) },
      makeAudio: (blob) => { const a = { blob, played: false, paused: false, onended: null, play: async () => { a.played = true }, pause: () => { a.paused = true } }; audios.push(a); return a },
      toUrl: () => 'blob:tts', revoke: (u) => log.push(['revoke', u]),
      speech: { speak: (u) => log.push(['speak', u.text, u.lang]), cancel: () => log.push(['cancel']) },
      makeUtterance: (text) => ({ text, lang: '', onend: null }),
    },
  }
}

test('voicePreview: 後端 tts-preview 成功 → Audio 播放並回報 playing；再按同鍵停止', async () => {
  const f = fakeDeps()
  const states = []
  const vp = createVoicePreview(f.deps, (s) => states.push(s))
  await vp.toggle('cast-1', '你好', 'warm_storyteller')
  assert.deepEqual(f.log[0], ['fetch', '你好', 'warm_storyteller'])
  assert.equal(f.audios[0].played, true)
  assert.deepEqual(states.at(-1), { key: 'cast-1', via: 'backend' })
  await vp.toggle('cast-1', '你好', 'warm_storyteller')
  assert.equal(f.audios[0].paused, true)
  assert.equal(states.at(-1), null)
  assert.ok(f.log.some((l) => l[0] === 'revoke'))
})

test('voicePreview: 後端 404 → 降級 speechSynthesis 朗讀（zh-TW），結束時清狀態', async () => {
  const f = fakeDeps({ ok: false })
  const states = []
  const vp = createVoicePreview(f.deps, (s) => states.push(s))
  await vp.toggle('shot-1', '台詞一', 'narrator_calm')
  const spoke = f.log.find((l) => l[0] === 'speak')
  assert.deepEqual(spoke, ['speak', '台詞一', 'zh-TW'])
  assert.deepEqual(states.at(-1), { key: 'shot-1', via: 'speech' })
  assert.equal(f.audios.length, 0)
})

test('voicePreview: 切換到另一鍵會先停掉前一個', async () => {
  const f = fakeDeps()
  const vp = createVoicePreview(f.deps, () => {})
  await vp.toggle('a', '一', 'v')
  await vp.toggle('b', '二', 'v')
  assert.equal(f.audios[0].paused, true)
  assert.equal(f.audios[1].played, true)
})

test('voicePreview: 空白台詞不呼叫後端', async () => {
  const f = fakeDeps()
  const vp = createVoicePreview(f.deps, () => {})
  await vp.toggle('a', '   ', 'v')
  assert.equal(f.log.length, 0)
})

// ───────── jsdom 實際渲染 ─────────
let act, createElement, useState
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
  ;({ act, createElement, useState } = await import('react'))
  const { createRoot } = await import('react-dom/client')
  const { createServer } = await import('vite')
  const react = (await import('@vitejs/plugin-react')).default
  const server = await createServer({ configFile: false, root: rootDir, plugins: [react()], cacheDir: '.tmp/vite-v4-tests', server: { middlewareMode: true, hmr: false, ws: false, watch: null } })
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

async function mountStrip(h, initial) {
  const { default: Strip } = await h.server.ssrLoadModule('/src/features/director-console/ShotMediaStrip.tsx')
  const Wrap = () => { const [items, setItems] = useState(initial); return createElement(Strip, { shotNo: 1, items, onChange: setItems, pick: async () => 'blob:local-preview' }) }
  await act(async () => h.root.render(createElement(Wrap)))
}
const row = (k) => document.querySelector(`[data-testid="media-row-1-${k}"]`)
const plusInput = (k) => row(k).querySelector('input[type=file]')

test('V4 素材列：三排各自顯示 n/上限，+ 是直接的本機選檔 input，點了不跳浮層', async () => {
  const h = await harness()
  try {
    await mountStrip(h, [item('image', 1, 'character_auto'), item('image', 2), item('audio', 1), item('video', 1)])
    assert.match(row('image').textContent, /圖片 2\/9/)
    assert.match(row('audio').textContent, /音訊 1\/3/)
    assert.match(row('video').textContent, /影片 1\/3/)
    assert.equal(document.querySelector('[data-testid="media-quota-1"]').textContent, '已用 4/12 · 尚可加 8 格')
    assert.equal(plusInput('image').getAttribute('accept'), 'image/*')
    assert.equal(plusInput('audio').getAttribute('accept'), 'audio/*')
    assert.equal(plusInput('video').getAttribute('accept'), 'video/*')
    const tiles = [...row('image').querySelectorAll('li')]
    assert.ok(tiles.at(-1).contains(plusInput('image')), '+ 緊貼最後一張右邊')
    await click(h.dom, row('image').querySelector('[data-testid="media-add-1-image"]'))
    assert.equal(document.querySelector('[role=dialog]'), null, '沒有中介選單')
    assert.equal(document.querySelector('.dc-menu'), null)
    assert.equal(document.querySelectorAll('[data-testid="auto-badge"]').length, 1)
  } finally { await h.cleanup() }
})

test('V4 素材列：選檔直接加入對應排並顯示預覽', async () => {
  const h = await harness()
  try {
    await mountStrip(h, [])
    const input = plusInput('video')
    Object.defineProperty(input, 'files', { value: [new h.dom.window.File(['v'], 'clip.mp4', { type: 'video/mp4' })] })
    await act(async () => input.dispatchEvent(new h.dom.window.Event('change', { bubbles: true })))
    assert.match(row('video').textContent, /影片 1\/3/)
    assert.equal(row('video').querySelector('video').getAttribute('src'), 'blob:local-preview#t=0.1')
  } finally { await h.cleanup() }
})

test('V4 素材列：單排滿額只鎖該排 +；合計 12 三排全鎖，移除一項解鎖', async () => {
  for (const [kind, n] of [['image', 9], ['audio', 3], ['video', 3]]) {
    const h = await harness()
    try {
      await mountStrip(h, fill(kind, n))
      for (const k of ['image', 'audio', 'video']) assert.equal(plusInput(k).disabled, k === kind, `${kind} full: ${k}`)
    } finally { await h.cleanup() }
  }
  const h = await harness()
  try {
    await mountStrip(h, [...fill('image', 6), ...fill('audio', 3), ...fill('video', 3)])
    for (const k of ['image', 'audio', 'video']) assert.equal(plusInput(k).disabled, true)
    assert.equal(document.querySelector('[data-testid="media-quota-1"]').textContent, '已用 12/12 · 尚可加 0 格')
    await click(h.dom, document.querySelector('button[aria-label="移除 image1"]'))
    assert.equal(plusInput('image').disabled, false)
    assert.equal(plusInput('audio').disabled, true)
  } finally { await h.cleanup() }
})

const statusBody = { generated: [1], assembled_url: null, assembled_stale: false, character_refs: ['/static/g/head.png'] }

async function mountPage(h) {
  const { default: Page } = await h.server.ssrLoadModule('/src/features/director-console/DirectorConsolePage.tsx')
  const { I18nProvider } = await h.server.ssrLoadModule('/src/i18n/index.ts')
  const { MemoryRouter, Routes, Route } = await import('react-router-dom')
  await act(async () => h.root.render(createElement(MemoryRouter, { initialEntries: ['/drama/projects/35/director-console'] },
    createElement(I18nProvider, null, createElement(Routes, null, createElement(Route, { path: '/drama/projects/:projectId/director-console', element: createElement(Page) }))))))
  await act(async () => { await new Promise((r) => setTimeout(r, 120)) })
}

test('V4 頁面：每鏡有試聽台詞、重生成此鏡、確認此鏡；確認後底部顯示進度', async () => {
  const calls = []
  const h = await harness(async (url, init) => {
    calls.push([String(url), init?.body])
    if (String(url).includes('/director-workflow/status/')) return Response.json(statusBody)
    return new Response('{}', { status: 404 })
  })
  try {
    await mountPage(h)
    const cards = [...document.querySelectorAll('[data-testid="shot-card"]')]
    assert.ok(cards.length >= 1)
    for (const c of cards) {
      assert.ok(c.querySelector('[data-testid="add-line"]'), 'V5：試聽移到獨立台詞區')
      assert.ok(c.querySelector('[data-testid="regen-shot"]'), '重生成此鏡')
      assert.ok(c.querySelector('[data-testid="confirm-shot"]'), '確認此鏡')
    }
    const total = cards.filter((c) => c.querySelector('input[type=checkbox]').checked).length
    assert.match(document.querySelector('[data-testid="confirm-progress"]').textContent, new RegExp(`已確認 0/${total} 鏡`))
    await click(h.dom, cards[0].querySelector('[data-testid="confirm-shot"]'))
    assert.ok(cards[0].querySelector('[data-testid="confirmed-badge"]'))
    assert.match(document.querySelector('[data-testid="confirm-progress"]').textContent, new RegExp(`已確認 1/${total} 鏡`))
    await click(h.dom, cards[0].querySelector('[data-testid="confirm-shot"]'))
    assert.equal(cards[0].querySelector('[data-testid="confirmed-badge"]'), null, '可取消確認')
  } finally { await h.cleanup() }
})

test('V4 頁面：重生成此鏡取消 GPU 確認就不送請求', async () => {
  const calls = []
  const h = await harness(async (url) => {
    calls.push(String(url))
    if (String(url).includes('/director-workflow/status/')) return Response.json(statusBody)
    return new Response('{}', { status: 404 })
  })
  try {
    let asked = 0
    answerGpuConfirm(h.dom, () => { asked += 1; return false })
    await mountPage(h)
    await click(h.dom, document.querySelector('[data-testid="regen-shot"]'))
    assert.equal(asked, 1)
    assert.equal(calls.some((u) => u.includes('/director-workflow/render')), false)
  } finally { await h.cleanup() }
})

test('V4 頁面：確認 GPU 後重生成只送該單鏡＋confirm_gpu，並重抓狀態', async () => {
  const calls = []
  const h = await harness(async (url, init) => {
    calls.push([String(url), init?.body])
    if (String(url).includes('/director-workflow/status/')) return Response.json(statusBody)
    if (String(url).includes('/director-workflow/render')) return Response.json({ results: [] })
    return new Response('{}', { status: 404 })
  })
  try {
    let asked = 0
    answerGpuConfirm(h.dom, () => { asked += 1; return true })
    await mountPage(h)
    const card = document.querySelector('[data-testid="shot-card"]')
    await click(h.dom, card.querySelector('[data-testid="confirm-shot"]'))
    await click(h.dom, card.querySelector('[data-testid="regen-shot"]'))
    await act(async () => { await new Promise((r) => setTimeout(r, 80)) })
    assert.equal(asked, 1, '先問一次 GPU')
    const render = calls.filter(([u]) => u.includes('/director-workflow/render'))
    assert.equal(render.length, 1)
    const body = JSON.parse(render[0][1])
    assert.equal(body.confirm_gpu, true)
    assert.equal(body.shots.length, 1)
    assert.equal(body.shots[0].shot_no, Number(card.querySelector('strong').textContent.replace('#', '')))
    assert.equal('audio_mode' in body, false)
    assert.equal(card.querySelector('[data-testid="confirmed-badge"]'), null, '重生成後需重新確認')
    assert.ok(calls.filter(([u]) => u.includes('/status/')).length >= 2, '重抓狀態')
  } finally { await h.cleanup() }
})

test('V4 頁面：角色旁有試聽按鈕', async () => {
  const h = await harness(async (url) => String(url).includes('/director-workflow/status/') ? Response.json(statusBody) : new Response('{}', { status: 404 }))
  try {
    await mountPage(h)
    const card = document.querySelector('[data-testid="cast-card"]')
    assert.ok(card, 'cast card')
    assert.ok(card.querySelector('[data-testid="preview-voice"]'))
  } finally { await h.cleanup() }
})
