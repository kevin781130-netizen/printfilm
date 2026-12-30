// W4237 AI MV V2 專屬前端：音樂中樞＋2 格視覺錨點＋鏡卡二元切換＋卡點鎖原曲組裝。
// 零 GPU；全部以 mock fetch 驅動真頁面（JSDOM＋vite ssrLoadModule）。
import assert from 'node:assert/strict'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { JSDOM } from 'jsdom'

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
const MV_SHOTS = [
  { shot_no: 1, start_s: 0, end_s: 4, duration_s: 4, section: 'intro', energy: 'low', shot_type: 'broll', prompt_hint: '前奏氛圍空鏡' },
  { shot_no: 2, start_s: 4, end_s: 8, duration_s: 4, section: 'verse', energy: 'medium', shot_type: 'singing', prompt_hint: '主歌歌手對唱' },
  { shot_no: 3, start_s: 8, end_s: 12, duration_s: 4, section: 'chorus', energy: 'high', shot_type: 'singing', prompt_hint: '副歌高能對唱' },
  { shot_no: 4, start_s: 12, end_s: 16, duration_s: 4, section: 'outro', energy: 'low', shot_type: 'broll', prompt_hint: '尾奏收束空鏡' },
]
const statusBody = { generated: [1, 2, 3, 4], assembled_url: null, assembled_stale: false, character_refs: [], shots: [] }

function router(calls) {
  return async (url, init) => {
    const u = String(url)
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