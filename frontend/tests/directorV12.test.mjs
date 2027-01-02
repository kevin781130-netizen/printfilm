// W4184 導演台 V12：極簡吸收 5 項後端能力（MV 節拍偵測、背景批次出片、演員庫、母帶交接包、白模帶入影片 1）＋外部影片 API 預留卡（僅本機）。
import assert from 'node:assert/strict'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { JSDOM } from 'jsdom'
import { answerGpuConfirm } from './helpers/gpuConfirm.mjs'
import {
  parseMvAnalysis, mvNote, buildBatchRenderBody, parseBatchJob, isBatchFinal, batchNote, applyBatchResults,
  parseActors, actorBodyFromCast, applyActorToCast, exportErrorText, parseExportMaster,
  parseBlockingClips, placeBlockingClip, loadExtApi, saveExtApi, EXT_API_KEY, BATCH_POLL_MS,
} from '../src/lib/directorV12.ts'

test('MV 節拍：回應 → BPM＋四段起點；提示「已偵測 120 BPM · 4 段」；壞資料回 null', () => {
  const r = parseMvAnalysis({ duration_s: 180, bpm: 119.6, bpm_source: 'librosa', intro_s: 0, verse_s: 12.5, chorus_s: 48, outro_s: 160 })
  assert.deepEqual(r, { bpm: 120, sections: { 前奏: 0, 主歌: 12.5, 副歌: 48, 尾奏: 160 } })
  assert.equal(mvNote(r), '已偵測 120 BPM · 4 段')
  assert.equal(mvNote(parseMvAnalysis({ bpm: 90, intro_s: 0, verse_s: null, chorus_s: 30 })), '已偵測 90 BPM · 2 段')
  for (const bad of [null, {}, { bpm: 'x' }, { bpm: 5 }]) assert.equal(parseMvAnalysis(bad), null)
})

test('背景批次：請求本體＝plan 去 audio_mode＋confirm_gpu；狀態解析、終止判定、進度文字、逐鏡回填', () => {
  const body = buildBatchRenderBody({ mode: 'short_drama', ref_cap: 6, models: ['m'], allowed_models: ['m'], shots: [{ shot_no: 1 }], project_id: 35, audio_mode: 'bed', no_subtitles: true })
  assert.equal('audio_mode' in body, false)
  assert.equal(body.confirm_gpu, true)
  assert.equal(buildBatchRenderBody(null), null)
  const job = parseBatchJob({ job_id: 'j1', status: 'running', total: 3, completed: 1, current_shot: 2, results: [{ shot_no: 1, url: '/static/s1.mp4' }, { shot_no: 9, url: 'http://x' }], error: null })
  assert.deepEqual(job.results, [{ shot_no: 1, url: '/static/s1.mp4' }])
  assert.equal(batchNote(job), '批次出片 1/3 鏡…')
  assert.equal(isBatchFinal(job), false)
  assert.equal(isBatchFinal({ ...job, status: 'done' }), true)
  assert.equal(isBatchFinal({ ...job, status: 'failed' }), true)
  assert.equal(batchNote({ ...job, status: 'done', completed: 3 }), '批次出片完成 3/3 鏡')
  assert.match(batchNote({ ...job, status: 'failed', error: 'Shot 2 failed' }), /批次出片失敗.*1\/3/)
  assert.equal(parseBatchJob({ status: 'weird' }), null)
  const shots = applyBatchResults([{ id: 'a', shot_no: 1 }, { id: 'b', shot_no: 2 }], job.results)
  assert.deepEqual(shots.map((s) => s.videoUrl), ['/static/s1.mp4', undefined])
  assert.equal(BATCH_POLL_MS, 2000)
})

test('演員庫：只收完整 /static 演員；角色卡要有名稱＋頭肩＋三視圖才可存；帶入指定槽並同步聲線', () => {
  assert.deepEqual(parseActors([{ id: 'a', name: '小雨', voice: '溫柔女聲', head_url: '/static/h.png', sheet_url: '/static/s.png' }, { id: 'b', name: 'x', head_url: 'blob:1', sheet_url: '/static/s.png' }, null]).map((a) => a.id), ['a'])
  assert.deepEqual(parseActors({}), [])
  const c = { id: 'cast-1', name: '小雨', head: '/static/h.png', sheet: '/static/s.png', enabled: true, voice: '溫柔女聲' }
  assert.deepEqual(actorBodyFromCast(c, '知性女聲'), { name: '小雨', voice: '溫柔女聲', head_url: '/static/h.png', sheet_url: '/static/s.png' })
  assert.equal(actorBodyFromCast({ ...c, sheet: '' }, 'v'), null)
  assert.equal(actorBodyFromCast({ ...c, head: 'blob:x' }, 'v'), null)
  assert.equal(actorBodyFromCast({ ...c, voice: undefined }, '知性女聲').voice, '知性女聲')
  const out = applyActorToCast([c], { id: 'z', name: '阿哲', voice: '沉穩男聲', head_url: '/static/z_h.png', sheet_url: '/static/z_s.png' }, 3)
  assert.deepEqual(out.map((x) => x.id), ['cast-1', 'cast-2', 'cast-3'])
  assert.deepEqual([out[2].name, out[2].head, out[2].sheet, out[2].voice, out[2].enabled], ['阿哲', '/static/z_h.png', '/static/z_s.png', '沉穩男聲', true])
  assert.deepEqual(out[0], c)
})

test('母帶交接包：成功取兩個 /static 連結；409 原因轉中文、其他錯誤保留後端訊息', () => {
  assert.deepEqual(parseExportMaster({ master_video_url: '/static/p/master.mp4', handoff_url: '/static/p/cutpilot_handoff.json', shot_count: 3 }), { master: '/static/p/master.mp4', handoff: '/static/p/cutpilot_handoff.json', shots: 3 })
  assert.equal(parseExportMaster({ master_video_url: 'x' }), null)
  const e = (status, message) => Object.assign(new Error(message), { status })
  assert.match(exportErrorText(e(409, 'Assembled video is required before exporting')), /尚無成片.*組裝成片/)
  assert.match(exportErrorText(e(409, 'The workspace requests subtitles; assemble a clean master first')), /字幕/)
  assert.match(exportErrorText(e(409, 'Assemble the current shots before exporting')), /重新組裝/)
  assert.match(exportErrorText(e(409, 'Something new')), /Something new/)
  assert.match(exportErrorText(e(503, 'ffprobe missing')), /ffprobe missing/)
})

test('白模：只收 /static 影片；放進影片 1（最前）、不重複、守總數 12；滿 3 支時取代原影片 1', () => {
  assert.deepEqual(parseBlockingClips([{ name: 'shot1', url: '/static/b/shot1.mp4' }, { name: 'bad', url: 'file:///c' }, 'x']), [{ name: 'shot1', url: '/static/b/shot1.mp4' }])
  const clip = { name: 'shot1', url: '/static/b/shot1.mp4' }
  const v = (n) => ({ id: `v${n}`, kind: 'video', url: `/static/v${n}.mp4`, origin: 'manual', label: `v${n}` })
  const r = placeBlockingClip([v(1)], clip)
  assert.equal(r.ok, true)
  assert.deepEqual(r.items.filter((i) => i.kind === 'video').map((i) => i.url), ['/static/b/shot1.mp4', '/static/v1.mp4'])
  assert.deepEqual(placeBlockingClip(r.items, clip).items.filter((i) => i.kind === 'video').length, 2, '不重複')
  const full = placeBlockingClip([v(1), v(2), v(3)], clip)
  assert.deepEqual(full.items.filter((i) => i.kind === 'video').map((i) => i.url), ['/static/b/shot1.mp4', '/static/v2.mp4', '/static/v3.mp4'])
  const img = (n) => ({ id: `i${n}`, kind: 'image', url: `/static/i${n}.png`, origin: 'manual', label: '' })
  const twelve = [...Array.from({ length: 9 }, (_, i) => img(i)), ...Array.from({ length: 3 }, (_, i) => ({ id: `a${i}`, kind: 'audio', url: `/static/a${i}.wav`, origin: 'manual', label: '' }))]
  assert.equal(placeBlockingClip(twelve, clip).ok, false)
})

test('外部影片 API：只存本機 localStorage、預設停用、壞資料回預設', () => {
  const mem = new Map()
  const st = { getItem: (k) => mem.get(k) ?? null, setItem: (k, v) => mem.set(k, v) }
  assert.deepEqual(loadExtApi(st), { enabled: false, provider: '', baseUrl: '', apiKey: '' })
  saveExtApi(st, { enabled: true, provider: 'Seedance', baseUrl: 'https://x', apiKey: 'sk-1' })
  assert.deepEqual(JSON.parse(mem.get(EXT_API_KEY)), { enabled: true, provider: 'Seedance', baseUrl: 'https://x', apiKey: 'sk-1' })
  assert.equal(loadExtApi(st).apiKey, 'sk-1')
  mem.set(EXT_API_KEY, '{bad')
  assert.equal(loadExtApi(st).enabled, false)
  assert.deepEqual(loadExtApi(null), { enabled: false, provider: '', baseUrl: '', apiKey: '' })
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
  const server = await createServer({ configFile: false, root: rootDir, plugins: [react()], cacheDir: '.tmp/vite-v12-tests', server: { middlewareMode: true, hmr: false, ws: false, watch: null } })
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

const json = (o, s = 200) => new Response(JSON.stringify(o), { status: s, headers: { 'Content-Type': 'application/json' } })
const castStatus = { ...statusBody, character_refs: ['/static/g/head.png', '/static/g/sheet.png'] }
const api = (handler) => async (url, init) => {
  url = String(url)
  if (url.includes('/director-workflow/status/')) return json(castStatus)
  return (await handler(url, init)) ?? new Response('{}', { status: 404 })
}

test('V12 MV：有 /static 主音軌才出現「自動偵測節拍」，回填 BPM 與四段起點並顯示提示', async () => {
  const calls = []
  const h = await harness(api((url, init) => { if (url.includes('/mv-analyze')) { calls.push(JSON.parse(init.body)); return json({ duration_s: 200, bpm: 128, bpm_source: 'x', intro_s: 0, verse_s: 15, chorus_s: 60.5, outro_s: 180 }) } }))
  try {
    const { MusicWorkbench } = await h.server.ssrLoadModule('/src/features/director-console/DirectorV3Panels.tsx')
    await act(async () => h.root.render(createElement(MusicWorkbench, { url: 'blob:x', onUrl() {}, pick: async () => '' })))
    assert.equal(document.querySelector('[data-testid="mv-analyze"]'), null, 'blob 不能分析')
    await act(async () => h.root.render(createElement(MusicWorkbench, { url: '/static/p35/song.mp3', onUrl() {}, pick: async () => '' })))
    await click(h.dom, document.querySelector('[data-testid="mv-analyze"]'))
    await wait()
    assert.deepEqual(calls, [{ audio_url: '/static/p35/song.mp3', bpm_hint: 120 }])
    assert.equal(document.querySelector('.dc-mv-controls input[type="number"]').value, '128')
    assert.deepEqual(['前奏', '主歌', '副歌', '尾奏'].map((s) => document.querySelector(`[aria-label="${s}起點"]`).value), ['0', '15', '60.5', '180'])
    assert.equal(document.querySelector('[data-testid="mv-analyze-note"]').textContent, '已偵測 128 BPM · 4 段')
  } finally { await h.cleanup() }
})

test('V12 演員庫：角色卡存進演員庫；展開帶入到角色 2（含聲線）；× 刪除', async () => {
  const posts = []
  const dels = []
  let lib = [{ id: 'a1', name: '阿哲', voice: '四川男聲', head_url: '/static/lib/a_h.png', sheet_url: '/static/lib/a_s.png' }]
  const h = await harness(api((url, init) => {
    if (url.endsWith('/actor-library') && init?.method === 'POST') { const b = JSON.parse(init.body); posts.push(b); const a = { id: 'n1', ...b }; lib = [...lib, a]; return json(a, 201) }
    if (url.endsWith('/actor-library')) return json(lib)
    if (url.includes('/actor-library/') && init?.method === 'DELETE') { dels.push(url.split('/').pop()); lib = lib.filter((a) => a.id !== url.split('/').pop()); return new Response(null, { status: 204 }) }
  }))
  try {
    await mountPage(h)
    await wait(100)
    const card = document.querySelector('[data-testid="cast-card"]')
    await click(h.dom, card.querySelector('[data-testid="save-actor"]'))
    await wait()
    assert.deepEqual(posts, [{ name: '角色 1', voice: '知性女聲', head_url: '/static/g/head.png', sheet_url: '/static/g/sheet.png' }])
    assert.match(card.textContent, /已存進演員庫/)
    const box = document.querySelector('[data-testid="actor-lib"]')
    assert.ok(box.tagName === 'DETAILS' && !box.open)
    await click(h.dom, box.querySelector('summary'))
    await wait()
    const rows = [...box.querySelectorAll('[data-testid="actor-row"]')]
    assert.deepEqual(rows.map((r) => r.querySelector('strong').textContent), ['阿哲', '角色 1'])
    await setValue(h.dom, rows[0].querySelector('[data-testid="actor-slot"]'), '2', 'change')
    await click(h.dom, rows[0].querySelector('[data-testid="actor-use"]'))
    const cards = [...document.querySelectorAll('[data-testid="cast-card"]')]
    assert.equal(cards.length, 2)
    assert.deepEqual([...cards[1].querySelectorAll('img')].map((i) => i.getAttribute('src')), ['/static/lib/a_h.png', '/static/lib/a_s.png'])
    assert.equal(cards[1].querySelector('.dc-cast-voice select').value, '四川男聲')
    assert.match(cards[1].textContent, /阿哲/)
    await click(h.dom, rows[0].querySelector('[data-testid="actor-del"]'))
    await wait()
    assert.deepEqual(dels, ['a1'])
    assert.deepEqual([...box.querySelectorAll('[data-testid="actor-row"] strong')].map((s) => s.textContent), ['角色 1'])
  } finally { await h.cleanup() }
})

test('V12 白模：影片列「帶入白模」→ 無產物顯示提示；有產物點選放進影片 1 並讓鏡位跟隨白模', async () => {
  let clips = []
  const h = await harness(api((url) => { if (url.includes('/blocking-clips/35')) return json(clips) }))
  try {
    await mountPage(h)
    const card = document.querySelector('[data-testid="shot-card"]')
    const btn = card.querySelector('[data-testid="blocking-pick"]')
    assert.ok(card.querySelector('[data-testid$="-video"]').contains(btn), '在影片列')
    await click(h.dom, btn)
    await wait()
    assert.match(card.querySelector('[data-testid="blocking-note"]').textContent, /尚無 Blender 白模產物/)
    clips = [{ name: 'shot_01_blocking', url: '/static/generated/blocking/p35/shot_01.mp4' }]
    await click(h.dom, btn)
    await wait()
    await click(h.dom, card.querySelector('[data-testid="blocking-clip"]'))
    await wait(50)
    const vids = [...card.querySelectorAll('[data-testid$="-video"] li video, [data-testid$="-video"] li [data-url]')]
    assert.ok(card.querySelector('[data-testid$="-video"]').innerHTML.includes('/static/generated/blocking/p35/shot_01.mp4'), '影片 1 已放入')
    void vids
    assert.equal(card.querySelector('.dc-caps select').value, 'follow_blockout', '鏡位自動跟隨白模')
    assert.equal(card.querySelector('[data-testid="blocking-clip"]'), null, '點選後清單收起')
  } finally { await h.cleanup() }
})

test('V12 背景批次出片：GPU 確認 → batch-render（confirm_gpu）→ 每 2 秒輪詢、逐鏡回填、完成即停止', async () => {
  const posts = []
  const single = []
  const saved = [{ name: "film_grain", weight: 0.6 }]
  let polls = 0
  const h = await harness(api((url, init) => {
    if (url.includes('/lora-settings/35')) return json({ settings: { videoLoras: saved } })
    if (url.endsWith('/director-workflow/render')) { single.push(JSON.parse(init.body)); return json({ results: [] }) }
    if (url.includes('/batch-render/35')) { posts.push(JSON.parse(init.body)); return json({ job_id: 'j1', status: 'queued', total: 2, completed: 0, current_shot: null, results: [], error: null }, 202) }
    if (url.includes('/batch-status/j1')) {
      polls += 1
      return polls === 1
        ? json({ job_id: 'j1', status: 'running', total: 2, completed: 1, current_shot: 2, results: [{ shot_no: 1, url: '/static/p35/b1.mp4' }], error: null })
        : json({ job_id: 'j1', status: 'done', total: 2, completed: 2, current_shot: null, results: [{ shot_no: 1, url: '/static/p35/b1.mp4' }, { shot_no: 2, url: '/static/p35/b2.mp4' }], error: null })
    }
  }))
  try {
    let asked = 0
    answerGpuConfirm(h.dom, () => { asked += 1; return asked > 1 })
    await mountPage(h)
    const cards = [...document.querySelectorAll('[data-testid="shot-card"]')]
    assert.ok(cards.length >= 2)
    const second = cards[1]
    await click(h.dom, second.querySelector('[data-testid="shot-lora-custom"]'))
    await click(h.dom, second.querySelector('input[aria-label="鏡 2 film_grain"]'))
    const go = document.querySelector('[data-testid="batch-render"]')
    const bar = document.querySelector('[data-testid="global-bar"]')
    assert.ok([...bar.querySelectorAll('button')].indexOf(go) < [...bar.querySelectorAll('button')].indexOf(bar.querySelector('[data-testid="assemble"]')), '在組裝成片左側')
    await click(h.dom, go)
    await wait()
    assert.equal(posts.length, 0, '取消確認不送')
    await click(h.dom, go)
    await wait()
    assert.equal(posts[0].confirm_gpu, true)
    assert.equal('audio_mode' in posts[0], false)
    assert.deepEqual(posts[0].shots.map((shot) => shot.loras), posts[0].shots.map((shot) => shot.shot_no === 2 ? undefined : saved))
    await wait(2200)
    assert.equal(document.querySelector('[data-testid="batch-note"]').textContent, '批次出片 1/2 鏡…')
    assert.equal(document.querySelector('[data-testid="shot-card"] video')?.getAttribute('src'), '/static/p35/b1.mp4', '逐鏡回填')
    await wait(2200)
    assert.equal(document.querySelector('[data-testid="batch-note"]').textContent, '批次出片完成 2/2 鏡')
    await wait(2300)
    assert.equal(polls, 2, '完成後停止輪詢')
    await click(h.dom, second.querySelector('[data-testid="regen-shot"]'))
    await wait()
    assert.deepEqual(single[0].shots.map((shot) => [shot.shot_no, shot.loras]), [[2, undefined]])
    await click(h.dom, second.querySelector('[data-testid="shot-lora-follow"]'))
    await click(h.dom, second.querySelector('[data-testid="regen-shot"]'))
    await wait()
    assert.deepEqual(single[1].shots.map((shot) => [shot.shot_no, shot.loras]), [[2, saved]])
  } finally { await h.cleanup() }
})

test('V12 母帶交接包：成品卡「下載成品」旁；409 顯示中文原因；成功顯示母帶與 cutpilot_handoff.json 連結', async () => {
  let fail = true
  const h = await harness(async (url, init) => {
    url = String(url)
    if (url.includes('/director-workflow/status/')) return json({ ...statusBody, assembled_url: '/static/p35/final.mp4' })
    if (url.includes('/export-master/35')) return fail ? json({ detail: 'The workspace requests subtitles; assemble a clean master first' }, 409) : json({ master_video_url: '/static/p35/master.mp4', handoff_url: '/static/p35/cutpilot_handoff.json', shot_count: 2 })
    return new Response('{}', { status: 404 })
  })
  try {
    await mountPage(h)
    const aside = document.querySelector('aside.dc-episode')
    const btn = aside.querySelector('[data-testid="export-master"]')
    assert.ok(btn, '在成品卡')
    await click(h.dom, btn)
    await wait()
    assert.match(aside.querySelector('[data-testid="export-note"]').textContent, /字幕/)
    fail = false
    await click(h.dom, btn)
    await wait()
    const links = [...aside.querySelectorAll('[data-testid="export-links"] a')].map((a) => [a.textContent, a.getAttribute('href')])
    assert.deepEqual(links, [['母帶 MP4', '/static/p35/master.mp4'], ['cutpilot_handoff.json', '/static/p35/cutpilot_handoff.json']])
  } finally { await h.cleanup() }
})

test('V12 模型頁：外部影片 API 預留卡預設收合、標明僅本機保存、預設停用，只寫 localStorage 不送後端', async () => {
  const sent = []
  const h = await harness(api((url, init) => { if (init?.body) sent.push(String(init.body)) }))
  try {
    await mountPage(h, 'models')
    const card = document.querySelector('[data-testid="ext-api"]')
    assert.ok(card && card.tagName === 'DETAILS' && !card.open)
    assert.match(card.querySelector('summary').textContent, /外部影片 API 預留（選填・本機(?:保存|儲存)）/)
    assert.match(card.textContent, /僅本機(?:保存|儲存)，預設停用/)
    assert.equal(card.querySelector('[data-testid="ext-api-enabled"]').checked, false)
    await setValue(h.dom, card.querySelector('[data-testid="ext-api-provider"]'), 'Seedance')
    await setValue(h.dom, card.querySelector('[data-testid="ext-api-base"]'), 'https://ark.example/v1')
    await setValue(h.dom, card.querySelector('[data-testid="ext-api-key"]'), 'sk-secret-123')
    assert.equal(card.querySelector('[data-testid="ext-api-key"]').type, 'password')
    await click(h.dom, card.querySelector('[data-testid="ext-api-enabled"]'))
    await wait()
    assert.deepEqual(JSON.parse(localStorage.getItem(EXT_API_KEY)), { enabled: true, provider: 'Seedance', baseUrl: 'https://ark.example/v1', apiKey: 'sk-secret-123' })
    assert.ok(sent.every((b) => !b.includes('sk-secret-123')), 'API Key 不送後端')
  } finally { await h.cleanup() }
})


test('成品卡開啟輸出資料夾：送出專案 POST 並顯示成功與失敗提示', async () => {
  let fail = false
  const requests = []
  const h = await harness(async (url, init) => {
    url = String(url)
    if (url.includes('/director-workflow/status/')) return json({ ...statusBody, assembled_url: '/static/p35/final.mp4' })
    if (url.includes('/open-output-folder/')) {
      requests.push([new URL(url, 'http://localhost').pathname, init.method])
      return fail ? json({ detail: 'launch failed' }, 500) : json({ ok: true, path: 'D:/output/p35' })
    }
    return new Response('{}', { status: 404 })
  })
  try {
    await mountPage(h)
    const aside = document.querySelector('aside.dc-episode')
    const button = aside.querySelector('[data-testid="open-output-folder"]')
    assert.ok(button && button.parentNode.contains(aside.querySelector('[data-testid="export-master"]')))
    await click(h.dom, button)
    await wait()
    assert.equal(aside.querySelector('[data-testid="folder-note"]').textContent, '已開啟輸出資料夾')
    fail = true
    await click(h.dom, button)
    await wait()
    assert.match(aside.querySelector('[data-testid="folder-note"]').textContent, /無法開啟輸出資料夾/)
    assert.deepEqual(requests, [
      ['/api/director-workflow/open-output-folder/35', 'POST'],
      ['/api/director-workflow/open-output-folder/35', 'POST'],
    ])
  } finally { await h.cleanup() }
})

// ---- W4453：批次取消與生成服務不可用的降級 ----
test('批次取消：解析 cancelled／cancel_requested／error_code；終止判定與中文提示', () => {
  const base = { job_id: 'j9', total: 3, completed: 1, current_shot: null, results: [], error: null }
  const cancelled = parseBatchJob({ ...base, status: 'cancelled', cancel_requested: true, error_code: null })
  assert.equal(cancelled.status, 'cancelled')
  assert.equal(isBatchFinal(cancelled), true)
  assert.equal(batchNote(cancelled), '批次已取消（已完成 1/3 鏡，已出成品保留）')
  const cancelling = parseBatchJob({ ...base, status: 'running', cancel_requested: true })
  assert.equal(cancelling.cancelRequested, true)
  assert.equal(isBatchFinal(cancelling), false)
  assert.match(batchNote(cancelling), /取消中/)
  const down = parseBatchJob({ ...base, status: 'failed', error: 'Shot 2 failed', error_code: 'engine_unavailable' })
  assert.match(batchNote(down), /生成引擎無法連線.*已完成 1\/3/)
  assert.doesNotMatch(batchNote(down), /Shot 2 failed/)
  assert.match(batchNote(parseBatchJob({ ...base, status: 'failed', error: 'Shot 2 failed', error_code: 'render_failed' })), /Shot 2 failed/)
  assert.equal(parseBatchJob({ ...base, status: 'bogus' }), null)
})

async function startedBatch(h, extra = {}) {
  answerGpuConfirm(h.dom, () => true)
  await mountPage(h)
  await click(h.dom, document.querySelector('[data-testid="batch-render"]'))
  await wait()
}

test('批次取消 UI：進行中出現「取消批次」；點下去送 batch-cancel、顯示已取消、保留已回填的鏡頭、停止輪詢並可重新出片', async () => {
  const calls = []
  let polls = 0
  const running = { job_id: 'j2', status: 'running', total: 2, completed: 1, current_shot: 2, results: [{ shot_no: 1, url: '/static/p35/b1.mp4' }], error: null, error_code: null, cancel_requested: false }
  const h = await harness(api((url, init) => {
    if (url.includes('/batch-render/35')) { calls.push('start'); return json({ ...running, status: 'queued', completed: 0, results: [] }, 202) }
    if (url.includes('/batch-cancel/j2')) { calls.push('cancel'); return json({ ...running, cancel_requested: true }) }
    if (url.includes('/batch-status/j2')) { polls += 1; return json(calls.includes('cancel') ? { ...running, status: 'cancelled', current_shot: null, cancel_requested: true } : running) }
  }))
  try {
    await startedBatch(h)
    assert.ok(document.querySelector('[data-testid="batch-cancel"]'), '任務建立後即可取消（含排隊中）')
    await wait(2200)
    const cancel = document.querySelector('[data-testid="batch-cancel"]')
    assert.ok(cancel && !cancel.disabled, '進行中顯示取消按鈕')
    assert.equal(document.querySelector('[data-testid="batch-render"]').disabled, true)
    await click(h.dom, cancel)
    await wait(2300)
    assert.deepEqual(calls.filter((c) => c === 'cancel'), ['cancel'])
    assert.equal(document.querySelector('[data-testid="batch-note"]').textContent, '批次已取消（已完成 1/2 鏡，已出成品保留）')
    assert.equal(document.querySelector('[data-testid="shot-card"] video')?.getAttribute('src'), '/static/p35/b1.mp4', '已完成的鏡頭保留')
    assert.equal(document.querySelector('[data-testid="batch-cancel"]'), null, '收尾後取消鈕消失')
    assert.equal(document.querySelector('[data-testid="batch-render"]').disabled, false, '可重新出片')
    const seen = polls
    await wait(2300)
    assert.equal(polls, seen, '取消完成後停止輪詢')
  } finally { await h.cleanup() }
})

test('生成服務不可用：單次輪詢失敗會重試；連續失敗或任務消失時顯示中文狀態並解鎖，不卡死', async () => {
  let mode = 'flaky'
  let polls = 0
  const job = { job_id: 'j3', status: 'running', total: 2, completed: 0, current_shot: 1, results: [], error: null, error_code: null, cancel_requested: false }
  const h = await harness(api((url) => {
    if (url.includes('/batch-render/35')) return json({ ...job, status: 'queued' }, 202)
    if (url.includes('/batch-status/j3')) {
      polls += 1
      if (mode === 'flaky') return polls === 1 ? json({ detail: 'x' }, 503) : json({ ...job, status: 'done', completed: 2, results: [] })
      if (mode === 'gone') return json({ detail: 'Batch job not found' }, 404)
      return json({ detail: 'down' }, 503)
    }
  }))
  try {
    await startedBatch(h)
    await wait(2200)
    assert.equal(document.querySelector('[data-testid="batch-render"]').disabled, true, '一次失敗不放棄，仍在輪詢')
    await wait(2300)
    assert.equal(document.querySelector('[data-testid="batch-note"]').textContent, '批次出片完成 2/2 鏡', '重試後恢復')
  } finally { await h.cleanup() }
  mode = 'gone'; polls = 0
  const h2 = await harness(api((url) => {
    if (url.includes('/batch-render/35')) return json({ ...job, status: 'queued' }, 202)
    if (url.includes('/batch-status/j3')) return json({ detail: 'Batch job not found' }, 404)
  }))
  try {
    await startedBatch(h2)
    await wait(2300)
    const note = document.querySelector('[data-testid="batch-note"]')
    assert.match(note.textContent, /批次任務已不存在.*已完成的鏡頭保留/)
    assert.ok(note.className.includes('is-error'))
    assert.equal(document.querySelector('[data-testid="batch-render"]').disabled, false, '解鎖')
    assert.equal(document.querySelector('[data-testid="batch-cancel"]'), null)
  } finally { await h2.cleanup() }
  let down = 0
  const h3 = await harness(api((url) => {
    if (url.includes('/batch-render/35')) return json({ ...job, status: 'queued' }, 202)
    if (url.includes('/batch-status/j3')) { down += 1; return json({ detail: 'down' }, 503) }
  }))
  try {
    await startedBatch(h3)
    await wait(7200)
    assert.equal(down, 3, '連續 3 次失敗才放棄')
    assert.match(document.querySelector('[data-testid="batch-note"]').textContent, /無法取得批次進度.*稍後/)
    assert.equal(document.querySelector('[data-testid="batch-render"]').disabled, false)
    await wait(2300)
    assert.equal(down, 3, '放棄後不再輪詢')
  } finally { await h3.cleanup() }
})

test('生成服務不可用：啟動批次時後端 503／連線失敗會顯示中文原因並解鎖', async () => {
  const h = await harness(api((url) => {
    if (url.includes('/batch-render/35')) return json({ detail: '未設定本機 tela 引擎（FILMPRINT_TELA_BASE_URL）' }, 503)
  }))
  try {
    await startedBatch(h)
    const note = document.querySelector('[data-testid="batch-note"]')
    assert.match(note.textContent, /批次出片失敗.*tela/)
    assert.equal(document.querySelector('[data-testid="batch-render"]').disabled, false)
  } finally { await h.cleanup() }
})

test('three-shot whitebox requires a saved snapshot, a matching job and a current video', async () => {
  let workspace = null
  let preview
  let kind = 'ok'
  let calls = []
  const h = await harness(api((url, init) => {
    if (url.includes('/workspace/35')) {
      if (init?.method === 'PUT') {
        workspace = JSON.parse(init.body).workspace
        calls.push('save')
      }
      return json({ workspace })
    }
    if (url.endsWith('/blocking/from-shots')) {
      const body = JSON.parse(init.body)
      calls.push('preview')
      assert.equal(body.preview, true)
      assert.equal(body.shot_ids.length, 3)
      assert.ok(body.shot_ids.every((id) => workspace.shots.some((shot) => shot.id === id)))
      if (kind === 'error') return json({ detail: { code: 'BLOCKING_BUSY' } }, 429)
      const spec = { fps: 24, characters: [{ id: 'c1' }], camera: { lens_mm: 35 } }
      preview = { spec: { ...spec, resolution: { width: 640, height: 360 }, props: [] }, job_id: 'a'.repeat(32), created_at: 1, duration_sec: 15, frame_count: 360 }
      return json({ spec, preview, stages: kind === 'empty' ? [] : body.shot_ids.map((id, i) => ({
        shot_id: id, shot_no: i + 1, start_frame: i * 120, end_frame: i * 120 + 119,
        shot_size: 'medium', lens_mm: 35 + i, characters: ['c1'], focus: 'c1',
      })) })
    }
    if (url.endsWith('/blocking/latest/video')) {
      calls.push('video')
      return new Response('fixture bytes', { headers: { 'content-type': 'video/mp4' } })
    }
    if (url.endsWith('/blocking/latest')) return json(kind === 'stale' ? { ...preview, job_id: 'b'.repeat(32) } : preview)
  }))
  try {
    await mountPage(h)
    await click(h.dom, document.querySelector('[data-testid="bar-toggle"]'))
    const panel = document.querySelector('[aria-label="白模走位預演"]')
    const findButton = (label) => [...panel.querySelectorAll('button')].find((button) => button.textContent.trim() === label)
    const blender = findButton('Blender')
    const live = findButton('用小工具')
    assert.equal(blender.getAttribute('aria-pressed'), 'true')
    await click(h.dom, live)
    assert.equal(live.getAttribute('aria-pressed'), 'true')
    assert.ok(findButton('開啟小工具'))
    assert.deepEqual(calls, [], '切換引擎沒有儲存或生成副作用')
    await click(h.dom, blender)
    const generate = findButton('生成白模預演')
    const confirm = findButton('確認白模走位')
    const skip = findButton('此專案不使用白模（改用文字運鏡）')
    const cards = [...document.querySelectorAll('[data-testid="shot-card"]')]
    for (const card of cards.slice(3)) await click(h.dom, card.querySelector('input[aria-label*="進入成片"]'))
    assert.equal(confirm.disabled, true)
    await click(h.dom, skip)
    assert.match(panel.textContent, /白模仍未確認/)
    await click(h.dom, generate)
    await wait()
    assert.deepEqual(calls.slice(0, 3), ['save', 'preview', 'video'])
    assert.match(panel.textContent, /36 mm/)
    assert.equal(confirm.disabled, false)
    await click(h.dom, confirm)
    assert.match(panel.textContent, /已確認白模走位/)
    await setValue(h.dom, cards[0].querySelector('textarea'), 'Changed camera notes')
    assert.equal(confirm.disabled, true)
    assert.match(panel.textContent, /已過期/)
    for (const failure of ['empty', 'error', 'stale']) {
      kind = failure
      calls = []
      await click(h.dom, generate)
      await wait()
      assert.equal(confirm.disabled, true, failure)
      assert.equal(panel.querySelector('video'), null, failure)
      assert.ok(panel.querySelector('[role="alert"]'), failure)
      assert.ok(!calls.includes('video'), failure)
    }
  } finally { await h.cleanup() }
})
