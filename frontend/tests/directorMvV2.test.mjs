// W4237 AI MV V2 專屬前端：音樂中樞＋2 格視覺錨點＋鏡卡二元切換＋卡點鎖原曲組裝。
// 零 GPU；全部以 mock fetch 驅動真頁面（JSDOM＋vite ssrLoadModule）。
import assert from 'node:assert/strict'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { JSDOM } from 'jsdom'
import { buildPlanRequest } from '../src/lib/directorWorkflow.ts'
import { buildWorkspaceSnapshot, parseWorkspace } from '../src/lib/directorV11.ts'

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
  const server = await createServer({ configFile: false, root: rootDir, plugins: [react()], cacheDir: '.tmp/vite-mv-v2-tests', server: { middlewareMode: true, hmr: false, ws: false, watch: null } })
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
const wait = (ms = 100) => act(async () => { await new Promise((r) => setTimeout(r, ms)) })

async function mountPage(h, view = 'mv') {
  const { default: Page } = await h.server.ssrLoadModule('/src/features/director-console/DirectorConsolePage.tsx')
  const { I18nProvider } = await h.server.ssrLoadModule('/src/i18n/index.ts')
  const { MemoryRouter, Routes, Route } = await import('react-router-dom')
  await act(async () => h.root.render(createElement(MemoryRouter, { initialEntries: [`/drama/projects/35/director-console?view=${view}`] },
    createElement(I18nProvider, null, createElement(Routes, null, createElement(Route, { path: '/drama/projects/:projectId/director-console', element: createElement(Page) }))))))
  await act(async () => { await new Promise((r) => setTimeout(r, 120)) })
}

// ── mock 資料 ──
// W4467：mock 提示詞同步後端英文 _MV_HINT（最終提示詞不得含中文）。
const MV_SHOTS = [
  { shot_no: 1, start_s: 0, end_s: 4, duration_s: 4, section: 'intro', energy: 'low', shot_type: 'broll', prompt_hint: 'Intro ambience empty shot, slow push establishing the main visual tone' },
  { shot_no: 2, start_s: 4, end_s: 8, duration_s: 4, section: 'verse', energy: 'medium', shot_type: 'singing', prompt_hint: 'Verse singer duet perspective, matching the lyric emotion' },
  { shot_no: 3, start_s: 8, end_s: 12, duration_s: 4, section: 'chorus', energy: 'high', shot_type: 'singing', prompt_hint: 'Chorus high-energy duet, tight rhythm locked to the beat' },
  { shot_no: 4, start_s: 12, end_s: 16, duration_s: 4, section: 'outro', energy: 'low', shot_type: 'broll', prompt_hint: 'Outro closing empty shot, fading out the main visual' },
]
const statusBody = { generated: [1, 2, 3, 4], assembled_url: null, assembled_stale: false, character_refs: [], shots: [] }

function router(calls) {
  return async (url, init) => {
    const u = String(url)
    if (u.includes('/drama/assets')) { calls.dramaAssets = (calls.dramaAssets ?? 0) + 1; return Response.json({ assets: [] }) }
    if (u.includes('/director-workflow/status/')) return Response.json(statusBody)
    if (u.includes('/mv-analyze')) return Response.json({ duration_s: 16, bpm: 120, bpm_source: 'detected', intro_s: 0, verse_s: 4, chorus_s: 8, outro_s: 12 })
    if (u.includes('/mv-auto-shots')) {
      calls.autoShots = JSON.parse(init.body)
      return Response.json({ duration_s: 16, bpm: 120, bpm_source: 'hint', sections: { intro_s: 0, verse_s: 4, chorus_s: 8, outro_s: 12 }, shots: MV_SHOTS })
    }
    if (u.includes('/mv-slice-vocal/')) {
      calls.slice = JSON.parse(init.body)
      return Response.json({ url: `/static/generated/director/p35/audio/mv_shot_${String(calls.slice.shot_no).padStart(3, '0')}.wav`, shot_no: calls.slice.shot_no, duration_s: Math.round((calls.slice.end_s - calls.slice.start_s) * 1000) / 1000 })
    }
    if (u.includes('/director-workflow/assemble')) {
      calls.assemble = JSON.parse(init.body)
      return Response.json({ music: 'lead', url: '/static/generated/director/p35/assembled.mp4' })
    }
    if (u.includes('/director-workflow/upload/')) return Response.json({ url: '/static/generated/director/p35/uploads/song.mp3', kind: 'audio', name: 'song.mp3' })
    if (u.includes('/loras')) return Response.json({ loras: [] })
    return new Response('{}', { status: 404 })
  }
}

async function uploadMusic(h) {
  const input = document.querySelector('[data-testid="mv-main-audio"] input[type=file]')
  assert.ok(input, '主音軌上傳格存在')
  const file = new File([new Uint8Array(8)], 'song.mp3', { type: 'audio/mpeg' })
  Object.defineProperty(input, 'files', { value: [file], configurable: true })
  await act(async () => input.dispatchEvent(new h.dom.window.Event('change', { bubbles: true })))
  await wait(120)
}

// ① MV 頁徹底脫離短劇套殼：無角色／場景頁籤、無自動拆鏡、無獨立台詞；有音樂中樞＋2 格視覺錨點。
test('W4237 ① MV 頁無短劇套殼，顯示音樂中樞與 2 格視覺錨點', async () => {
  const calls = {}
  const h = await harness(router(calls))
  try {
    await mountPage(h, 'mv')
    await wait()
    assert.ok(document.querySelector('[data-testid="mv-workbench"]'), '音樂中樞存在')
    assert.ok(document.querySelector('[data-testid="mv-visual-anchors"]'), '視覺錨點區存在')
    assert.ok(document.querySelector('[data-testid="mv-anchor-key"]'), '主視覺定調格存在')
    assert.ok(document.querySelector('[data-testid="mv-anchor-singer"]'), '歌手造型格存在')
    assert.equal(document.querySelector('[data-testid="tab-cast"]'), null, '無角色／歌手頁籤')
    assert.equal(document.querySelector('[data-testid="tab-scenes"]'), null, '無場景頁籤')
    assert.equal(document.querySelector('[data-testid="auto-shot-row"]'), null, '無自動拆鏡')
    const text = document.body.textContent ?? ''
    assert.ok(!/獨立[臺台]詞/.test(text), '無獨立台詞')
    assert.ok(!/歌手鎖臉|角色鎖臉/.test(text), '無鎖臉列')
    assert.ok(text.includes('主視覺定調') && text.includes('歌手造型'))
  } finally { await h.cleanup() }
})

// ②③ 選密度→一鍵按節拍切鏡回填鏡卡；切 🎤 對唱→切入此段原曲對嘴入音訊 1。
test('W4237 ②③ 密度切鏡回填鏡卡＋歌手對唱切原曲入音訊 1', async () => {
  const calls = {}
  const h = await harness(router(calls))
  try {
    await mountPage(h, 'mv')
    await wait()
    await uploadMusic(h)
    // 能量結構條：上傳完成即自動回填 BPM 與四段起點。
    const bar = document.querySelector('[data-testid="mv-energy-bar"]')
    assert.ok(bar, '能量結構條存在')
    assert.match(bar.textContent ?? '', /BPM 120/)
    for (const id of ['mv-energy-intro', 'mv-energy-verse', 'mv-energy-chorus', 'mv-energy-outro']) {
      assert.ok(document.querySelector(`[data-testid="${id}"]`), `${id} 存在`)
    }
    // 選「副歌快切」密度。
    await click(h.dom, document.querySelector('[data-testid="mv-density-fast"]'))
    assert.equal(document.querySelector('[data-testid="mv-density-fast"]').getAttribute('aria-pressed'), 'true')
    // 一鍵按節拍切鏡。
    await click(h.dom, document.querySelector('[data-testid="mv-auto-shots-btn"]'))
    await wait(150)
    assert.equal(calls.autoShots?.density, 'fast')
    assert.equal(calls.autoShots?.audio_url, '/static/generated/director/p35/uploads/song.mp3')
    let cards = document.querySelectorAll('[data-testid="shot-card"]')
    assert.equal(cards.length, 4, '回填 4 張 MV 鏡卡')
    assert.equal(cards[0].querySelector('[data-testid="mv-timecode"]').textContent, '00:00.0 – 00:04.0')
    assert.equal(cards[2].querySelector('[data-testid="mv-section-capsule"]').textContent, '副歌 · 高能')
    assert.equal(cards[1].querySelector('[data-testid="mv-toggle-singing"]').getAttribute('aria-pressed'), 'true', 'verse 預設 🎤')
    assert.equal(cards[0].querySelector('[data-testid="mv-toggle-broll"]').getAttribute('aria-pressed'), 'true', 'intro 預設 🎬')
    // ③ 鏡 1（🎬）切到 🎤 歌手對唱 → 出現「切入此段原曲對嘴」→ 切片入音訊 1。
    await click(h.dom, cards[0].querySelector('[data-testid="mv-toggle-singing"]'))
    await wait(80)
    cards = document.querySelectorAll('[data-testid="shot-card"]')
    assert.equal(cards[0].querySelector('[data-testid="mv-toggle-singing"]').getAttribute('aria-pressed'), 'true')
    const sliceBtn = cards[0].querySelector('[data-testid="mv-slice-vocal"]')
    assert.ok(sliceBtn, '對唱鏡出現切入原曲按鈕')
    await click(h.dom, sliceBtn)
    await wait(150)
    assert.deepEqual(calls.slice, { audio_url: '/static/generated/director/p35/uploads/song.mp3', shot_no: 1, start_s: 0, end_s: 4 })
    assert.match(cards[0].querySelector('[data-testid="mv-slice-note"]').textContent ?? '', /已切入原曲對唱段/)
    assert.match(cards[0].querySelector('[data-testid="media-row-1-audio"] .dc-row-label').textContent ?? '', /音訊 1\/3/, '原曲段已入該鏡音訊列')
  } finally { await h.cleanup() }
})

// ④ MV 組裝自動送 audio_mode="music_only"＋music_url＋shot_durations。
test('W4237 ④ MV 組裝送 music_only＋music_url＋shot_durations', async () => {
  const calls = {}
  const h = await harness(router(calls))
  try {
    await mountPage(h, 'mv')
    await wait()
    await uploadMusic(h)
    await click(h.dom, document.querySelector('[data-testid="mv-auto-shots-btn"]'))
    await wait(150)
    const assemble = document.querySelector('[data-testid="assemble"]')
    assert.ok(assemble && !assemble.disabled, '組裝按鈕可用（主音軌＋4 鏡已生成）')
    await click(h.dom, assemble)
    await wait(200)
    assert.equal(calls.assemble?.audio_mode, 'music_only')
    assert.equal(calls.assemble?.music_url, '/static/generated/director/p35/uploads/song.mp3')
    assert.equal(calls.assemble?.mode, 'mv')
    assert.deepEqual(calls.assemble?.expected_shots, [1, 2, 3, 4])
    assert.deepEqual(calls.assemble?.shot_durations, [4, 4, 4, 4])
    assert.equal(calls.assemble?.no_subtitles, undefined, 'MV 組裝不送 no_subtitles')
  } finally { await h.cleanup() }
})

// ───────── W4241 返修測試 ─────────

// ① MV 頁進階區絕不掛 TurnaroundPreviewPanel（不打 /api/drama/assets）。
test('W4241 ① MV 頁展開進階不打 /api/drama/assets', async () => {
  const calls = {}
  const h = await harness(router(calls))
  try {
    await mountPage(h, 'mv')
    await wait()
    await click(h.dom, document.querySelector('[data-testid="advanced-toggle"]'))
    await wait(200)
    const panel = document.querySelector('[data-testid="advanced-panel"]')
    assert.ok(panel && !panel.hidden, '進階區已展開')
    assert.equal(calls.dramaAssets, undefined, 'MV 頁不得打 /api/drama/assets')
  } finally { await h.cleanup() }
})

// ② 🎬 視覺空鏡不派發對唱音軌；workspace 快照持久化並還原 MV metadata。
test('W4241 ② broll 鏡音軌過濾＋workspace 還原 MV metadata', async () => {
  const mkShot = (no, mvType) => ({
    id: `s${no}`, shot_no: no, narration: `n${no}`, visual: '', durationSec: 4, selected: true,
    mv: { section: 'verse', energy: 'medium', shotType: mvType, startSec: 0, endSec: 4 },
  })
  const mkAudio = (no, url, label) => ({ id: `a${no}`, kind: 'audio', url, origin: 'manual', label })
  const singing = mkShot(1, 'singing')
  const broll = mkShot(2, 'broll')
  const shotMedia = {
    s1: [mkAudio(1, '/static/generated/director/p35/audio/mv_shot_001.wav', '對唱段 1'), mkAudio(2, '/static/sfx.wav', '音效')],
    s2: [mkAudio(3, '/static/generated/director/p35/audio/mv_shot_002.wav', '對唱段 2'), mkAudio(4, '/static/sfx.wav', '音效')],
  }
  const base = {
    mode: 'mv', refCap: 12, selectedModels: ['h3'], allowedModels: ['h3'],
    characterRefs: [], extraRefs: [], shotMedia,
  }
  // MV 模式：🎤 保留對唱音軌；🎬 過濾 mv_shot_*.wav（只留其他音訊）。
  const plan = buildPlanRequest({
    ...base, shots: [singing, broll],
    mvAnchors: { shotTypeOf: (sh) => sh.mv?.shotType },
  })
  assert.ok(plan)
  const byNo = new Map(plan.shots.map((s) => [s.shot_no, s]))
  assert.deepEqual(byNo.get(1).audio_refs,
    ['/static/generated/director/p35/audio/mv_shot_001.wav', '/static/sfx.wav'], '🎤 對唱鏡保留對唱音軌')
  assert.deepEqual(byNo.get(2).audio_refs, ['/static/sfx.wav'], '🎬 視覺空鏡過濾對唱切片，只送純畫面音訊')
  // 向後相容：未附 mvAnchors（短劇）音軌完全不變。
  const plain = buildPlanRequest({ ...base, shots: [singing, broll] })
  assert.ok(plain)
  const plainByNo = new Map(plain.shots.map((s) => [s.shot_no, s]))
  assert.deepEqual(plainByNo.get(2).audio_refs,
    ['/static/generated/director/p35/audio/mv_shot_002.wav', '/static/sfx.wav'], '短劇模式音軌不變')
  // workspace 快照：MV metadata 持久化並還原，重整不遺失。
  const mvShot = { id: 'mv-1', shot_no: 1, narration: 'n', visual: '', durationSec: 4, selected: true,
    mv: { section: 'chorus', energy: 'high', shotType: 'singing', startSec: 4, endSec: 8 } }
  const snapshot = buildWorkspaceSnapshot({
    idea: '', shots: [mvShot], dialogues: {}, confirmed: {}, inherit: {}, seeds: {}, skillPrompts: {},
    shotScenes: {}, cast: [], scenes: [], shotMedia: {}, noSubtitles: true,
    musicUrl: '/static/s.mp3', musicName: '', aspectRatio: '9:16', resolution: '480p',
  })
  const restored = parseWorkspace(JSON.parse(JSON.stringify(snapshot)), () => 'voice-x')
  assert.ok(restored)
  assert.deepEqual(restored.shots[0].mv,
    { section: 'chorus', energy: 'high', shotType: 'singing', startSec: 4, endSec: 8 }, 'MV metadata 重整不遺失')
})

// ③ MV 組裝 422：僅錯誤明確指出不支援時降級回 lead 並顯示提示；真實資料錯誤直接拋不吞。
test('W4241 ③ MV 組裝不支援時降級回 lead＋UI 提示；值錯不吞', async () => {
  const calls = { assembleBodies: [] }
  const oldBackendReject = new Response(JSON.stringify({
    detail: [
      { type: 'literal_error', loc: ['body', 'audio_mode'], msg: "Input should be 'bed', 'lead', 'original' or 'mute'", input: 'music_only' },
      { type: 'extra_forbidden', loc: ['body', 'shot_durations'], msg: 'Extra inputs are not permitted' },
    ],
  }), { status: 422 })
  const h = await harness(async (url, init) => {
    const u = String(url)
    if (u.includes('/drama/assets')) { calls.dramaAssets = (calls.dramaAssets ?? 0) + 1; return Response.json({ assets: [] }) }
    if (u.includes('/director-workflow/status/')) return Response.json(statusBody)
    if (u.includes('/mv-analyze')) return Response.json({ duration_s: 16, bpm: 120, bpm_source: 'detected', intro_s: 0, verse_s: 4, chorus_s: 8, outro_s: 12 })
    if (u.includes('/mv-auto-shots')) {
      calls.autoShots = JSON.parse(init.body)
      return Response.json({ duration_s: 16, bpm: 120, bpm_source: 'hint', sections: { intro_s: 0, verse_s: 4, chorus_s: 8, outro_s: 12 }, shots: MV_SHOTS })
    }
    if (u.includes('/director-workflow/assemble')) {
      calls.assembleBodies.push(JSON.parse(init.body))
      if (calls.assembleBodies.length === 1) return oldBackendReject
      if (calls.assembleBodies.length === 2 && calls.assembleBodies[1].audio_mode === 'lead') {
        return Response.json({ music: 'lead', url: '/static/generated/director/p35/assembled.mp4' })
      }
      return new Response('{}', { status: 404 })
    }
    if (u.includes('/director-workflow/upload/')) return Response.json({ url: '/static/generated/director/p35/uploads/song.mp3', kind: 'audio', name: 'song.mp3' })
    if (u.includes('/loras')) return Response.json({ loras: [] })
    return new Response('{}', { status: 404 })
  })
  try {
    await mountPage(h, 'mv')
    await wait()
    await uploadMusic(h)
    await click(h.dom, document.querySelector('[data-testid="mv-auto-shots-btn"]'))
    await wait(150)
    await click(h.dom, document.querySelector('[data-testid="assemble"]'))
    await wait(300)
    assert.equal(calls.assembleBodies.length, 2, '首送不原樣重送：僅一次降級重送')
    assert.equal(calls.assembleBodies[0].audio_mode, 'music_only')
    assert.equal(calls.assembleBodies[0].no_subtitles, undefined, 'MV 首送不含 no_subtitles')
    assert.deepEqual(calls.assembleBodies[0].shot_durations, [4, 4, 4, 4])
    assert.equal(calls.assembleBodies[1].audio_mode, 'lead', '降級回音樂主導')
    assert.equal(calls.assembleBodies[1].shot_durations, undefined, '降級拿掉 shot_durations')
    assert.equal(calls.assembleBodies[1].music_url, '/static/generated/director/p35/uploads/song.mp3', 'music_url 保留')
    const note = document.querySelector('[data-testid="assemble-note"]')
    assert.ok(note && /降級/.test(note.textContent ?? ''), 'UI 顯示降級提示')
  } finally { await h.cleanup() }
})

test('W4241 ③b 真實資料錯誤（422 值錯）直接拋不吞不降級', async () => {
  const calls = { assembleBodies: [] }
  const h = await harness(async (url, init) => {
    const u = String(url)
    if (u.includes('/drama/assets')) { calls.dramaAssets = (calls.dramaAssets ?? 0) + 1; return Response.json({ assets: [] }) }
    if (u.includes('/director-workflow/status/')) return Response.json(statusBody)
    if (u.includes('/mv-analyze')) return Response.json({ duration_s: 16, bpm: 120, bpm_source: 'detected', intro_s: 0, verse_s: 4, chorus_s: 8, outro_s: 12 })
    if (u.includes('/mv-auto-shots')) {
      return Response.json({ duration_s: 16, bpm: 120, bpm_source: 'hint', sections: { intro_s: 0, verse_s: 4, chorus_s: 8, outro_s: 12 }, shots: MV_SHOTS })
    }
    if (u.includes('/director-workflow/assemble')) {
      calls.assembleBodies.push(JSON.parse(init.body))
      return new Response(JSON.stringify({
        detail: [{ type: 'greater_than_equal', loc: ['body', 'shot_durations', 0], msg: 'Input should be greater than or equal to 0.5', input: 0.2 }],
      }), { status: 422 })
    }
    if (u.includes('/director-workflow/upload/')) return Response.json({ url: '/static/generated/director/p35/uploads/song.mp3', kind: 'audio', name: 'song.mp3' })
    if (u.includes('/loras')) return Response.json({ loras: [] })
    return new Response('{}', { status: 404 })
  })
  try {
    await mountPage(h, 'mv')
    await wait()
    await uploadMusic(h)
    await click(h.dom, document.querySelector('[data-testid="mv-auto-shots-btn"]'))
    await wait(150)
    await click(h.dom, document.querySelector('[data-testid="assemble"]'))
    await wait(300)
    assert.equal(calls.assembleBodies.length, 1, '值錯不重送不降級')
    assert.equal(document.querySelector('[data-testid="assemble-note"]'), null, '值錯不顯示降級提示')
  } finally { await h.cleanup() }
})

test('W4467 MV 鏡頭最終提示詞 CJK 數為 0', async () => {
  // 最終提示詞由前端組出：applyMvShots 把 prompt_hint 放進 narration，再經 promptForShot（effectiveShotPrompt ∘ formatH3ShotPrompt）。
  const h = await harness()
  try {
    const { formatH3ShotPrompt } = await h.server.ssrLoadModule('/src/lib/directorV5.ts')
    const { effectiveShotPrompt } = await h.server.ssrLoadModule('/src/lib/directorV8.ts')
    const cjk = (s) => (s.match(/[\u3400-\u9fff]/g) || []).length
    const hints = MV_SHOTS.map((s) => s.prompt_hint).concat([
      'Verse pure-visual empty shot, extending the scene narrative',
      'Chorus high-energy visual flash, cuts locked to the beat',
    ])
    assert.equal(hints.length, 6, '六句 key 組合')
    for (const [i, hint] of hints.entries()) {
      const shot = { shotNo: i + 1, narration: hint, media: [], cast: [], dialogues: [], inheritPrev: false, camera: {} }
      const p = effectiveShotPrompt(formatH3ShotPrompt(shot), { noSubtitles: true })
      assert.equal(cjk(p), 0, '最終提示詞含中文：' + p)
    }
  } finally { await h.cleanup() }
})