import assert from 'node:assert/strict'
import test from 'node:test'
import { spawnSync } from 'node:child_process'
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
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

// FP180-FE4-FIX1 缺口1/3：旧版此测试钉死错误口径（voice='preset-male' 直通＋
// custom-emotion 拼「（情感：溫柔）」进 prompt——後端 VOICES 只收
// narrator_calm/warm_storyteller/teacher_clear，且情感文字会被 TTS 唸出来）。
// 依工单改用後端口径并加「不在後端音色清单就拒」断言（非弱化：新断言更严）。
test('previewAudioPayload uses backend voice list, rejects others, never concatenates emotion', async () => {
  const { server, gate } = await loadModules()
  try {
    // 後端三值直通（镜像 studio_generation.py:23 VOICES）
    assert.deepEqual(gate.BACKEND_TTS_VOICES.map((option) => option.id),
      ['narrator_calm', 'warm_storyteller', 'teacher_clear'])
    for (const voice of ['narrator_calm', 'warm_storyteller', 'teacher_clear']) {
      assert.deepEqual(gate.previewAudioPayload(voice, '你好'),
        { toolId: 'audio', prompt: '你好', voice })
    }
    // 不在後端音色清单→拒绝（fail-closed；旧前端值绝不再送出）
    for (const bad of ['preset-female', 'preset-male', 'custom-emotion', 'other', '']) {
      assert.throws(() => gate.previewAudioPayload(bad, '你好'), /不支持的音色/)
    }
    // custom-emotion 不再拼进 prompt：prompt 即输入文字（trim），无「情感：」
    assert.equal(gate.previewAudioPayload('narrator_calm', '  你好  ').prompt, '你好')
    assert.ok(!JSON.stringify(gate.previewAudioPayload('narrator_calm', '你好')).includes('情感'))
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
        // FIX2 規格變更：旧值 preset-female 不再静默映射（REQA_B：narrator_calm 為
        // 女聲，「男聲/預設」静默映射属误导）→ 本测试改用有效後端音色跑原有
        // 「預覽後才解锁匯出」流程（测试目的不变，非弱化）。
        createElement(Route, { path: '/drama/projects/:id/director-console', element: createElement(Panel, { shots: SHOTS, locked: true, voice: 'narrator_calm', onVoiceChange: () => {} }) }),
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

// ==================== FP180-FE4-FIX1 新增測試（元件級：JSDOM+vite+act；真實斷言） ====================

const AUDIO_OK = () => Response.json({ kind: 'audio', urls: ['/static/mock/audio.mp3'], status: 'completed', preview_url: null })
const EXPORT_OK = { pin_id: 1, plan_digest: 'digest', rendered: true, output_mp4: 'out.mp4' }

async function mountLipsync(fetchImpl) {
  const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost' })
  const previous = new Map()
  const install = (name, value) => {
    previous.set(name, Object.getOwnPropertyDescriptor(globalThis, name))
    Object.defineProperty(globalThis, name, { configurable: true, writable: true, value })
  }
  for (const name of ['window', 'document', 'localStorage']) install(name, dom.window[name])
  install('IS_REACT_ACT_ENVIRONMENT', true)
  install('fetch', fetchImpl)
  const server = await createServer({
    configFile: false,
    root: fileURLToPath(new URL('..', import.meta.url)),
    plugins: [react()],
    cacheDir: '.tmp/vite-director-console-preview-tests',
    server: { middlewareMode: true, hmr: false, ws: false, watch: null },
  })
  const { default: Panel } = await server.ssrLoadModule('/src/features/director-console/LipsyncFinalPreviewPanel.tsx')
  const doc = dom.window.document
  const root = createRoot(doc.querySelector('#root'))
  const renderWith = async (shots, voice) => {
    await act(async () => root.render(createElement(
      MemoryRouter,
      { initialEntries: ['/drama/projects/42/director-console'] },
      createElement(Routes, null,
        createElement(Route, { path: '/drama/projects/:id/director-console', element: createElement(Panel, { shots, locked: true, voice, onVoiceChange: () => {} }) }),
      ),
    )))
  }
  const clickAria = async (label) => {
    const el = doc.querySelector(`[aria-label="${label}"]`)
    assert.ok(el, `aria-label element not found: ${label}`)
    await act(async () => el.dispatchEvent(new dom.window.MouseEvent('click', { bubbles: true })))
    return el
  }
  const clickText = async (needle) => {
    const el = [...doc.querySelectorAll('button')].find((b) => b.textContent.includes(needle))
    assert.ok(el, `button not found: ${needle}`)
    await act(async () => el.dispatchEvent(new dom.window.MouseEvent('click', { bubbles: true })))
    return el
  }
  const cleanup = async () => {
    await act(async () => root.unmount())
    await server.close()
    dom.window.close()
    for (const [name, descriptor] of previous) {
      if (descriptor) Object.defineProperty(globalThis, name, descriptor)
      else delete globalThis[name]
    }
  }
  return { dom, doc, renderWith, clickAria, clickText, cleanup }
}

// FIX1 原 T6（preset-female→narrator_calm 静默映射）依 FIX2 規格改寫：旧值不再
// 映射、明示不支援（REQA_B 小疵：narrator_calm 為女聲，静默映射属误导）。
test('FIX2: legacy voices are explicitly unsupported (no fetch, alert shown); valid voice sends backend values', async () => {
  const audioBodies = []
  const exportBodies = []
  const h = await mountLipsync(async (url, init) => {
    if (String(url).includes('/assemble-episode')) {
      exportBodies.push(init && init.body)
      return Response.json(EXPORT_OK)
    }
    audioBodies.push(init && init.body)
    return AUDIO_OK()
  })
  try {
    // 旧值 preset-male：明示不支援——不送出任何音訊請求＋警示文字
    await h.renderWith(SHOTS, 'preset-male')
    assert.match(h.doc.body.textContent, /不受支援/, 'legacy voice must show explicit unsupported alert')
    await h.clickAria('播放預覽')
    assert.equal(audioBodies.length, 0, 'legacy voice must not trigger any audio request')
    assert.match(h.doc.body.textContent, /不支持的音色/, 'play click must surface the rejection')
    // normalizeVoice 单元口径：後端三值直通；一切旧值/未知 → null（ kills 静默映射回归）
    const { server, lipsync } = await loadModules()
    try {
      for (const v of ['narrator_calm', 'warm_storyteller', 'teacher_clear']) {
        assert.equal(lipsync.normalizeVoice(v), v)
      }
      for (const bad of ['preset-female', 'preset-male', 'custom-emotion', 'other', '']) {
        assert.equal(lipsync.normalizeVoice(bad), null, bad)
      }
    } finally {
      await server.close()
    }
    // 有效音色：正常送出後端口徑＋僅已選鏡頭 prompt＋render_mp4=true
    await h.renderWith(SHOTS, 'narrator_calm')
    await h.clickAria('播放預覽')
    assert.equal(audioBodies.length, 1)
    assert.equal(audioBodies[0].get('voice'), 'narrator_calm')
    const prompt = audioBodies[0].get('prompt')
    assert.equal(prompt, '第一鏡旁白\n第二鏡旁白')
    assert.ok(!prompt.includes('未選鏡'), 'unselected shots must not enter the prompt (kills M7)')
    await h.clickText('匯出成片')
    assert.equal(exportBodies.length, 1)
    assert.equal(JSON.parse(exportBodies[0]).render_mp4, true,
      'export must request render_mp4=true (kills M10)')
  } finally {
    await h.cleanup()
  }
})

test('FIX1: export disabled while busy; second click cannot duplicate the request', async () => {
  let releaseExport = null
  const exportBodies = []
  const h = await mountLipsync(async (url, init) => {
    if (String(url).includes('/assemble-episode')) {
      exportBodies.push(init && init.body)
      return new Promise((resolve) => {
        releaseExport = () => resolve(Response.json(EXPORT_OK))
      })
    }
    return AUDIO_OK()
  })
  try {
    await h.renderWith(SHOTS, 'narrator_calm')
    await h.clickAria('播放預覽')
    const exportButton = [...h.doc.querySelectorAll('button')]
      .find((b) => b.textContent.includes('匯出成片'))
    assert.equal(exportButton.disabled, false)
    await act(async () => exportButton.dispatchEvent(new h.dom.window.MouseEvent('click', { bubbles: true })))
    assert.equal(exportButton.disabled, true,
      'export must be disabled while busy (kills 匯出忽略 busy)')
    await act(async () => exportButton.dispatchEvent(new h.dom.window.MouseEvent('click', { bubbles: true })))
    assert.equal(exportBodies.length, 1,
      'second click while busy must not fire a duplicate export')
    await act(async () => { if (releaseExport) releaseExport() })
  } finally {
    await h.cleanup()
  }
})

test('FIX1: preview invalidates when shots or voice change; play regenerates stale preview', async () => {
  const h = await mountLipsync(async () => AUDIO_OK())
  try {
    await h.renderWith(SHOTS, 'narrator_calm')
    await h.clickAria('播放預覽')
    const exportButton = [...h.doc.querySelectorAll('button')]
      .find((b) => b.textContent.includes('匯出成片'))
    assert.equal(exportButton.disabled, false, 'fresh preview enables export')
    // 鏡頭變動 → 過期 → 匯出重新禁用（kills 預覽音訊不隨鏡頭失效）
    const mutated = SHOTS.map((s) => (s.id === 's1' ? { ...s, narration: '第一鏡旁白（改）' } : s))
    await h.renderWith(mutated, 'narrator_calm')
    assert.equal(exportButton.disabled, true,
      'stale preview after shots change must disable export')
    assert.match(h.doc.body.textContent, /已過期/)
    // 過期時點擊播放 → 重新產生 → 恢復可用（不留死路）
    await h.clickAria('播放預覽')
    assert.equal(exportButton.disabled, false, 'regenerated preview re-enables export')
    // 音色變動 → 又過期
    await h.renderWith(mutated, 'teacher_clear')
    assert.equal(exportButton.disabled, true,
      'stale preview after voice change must disable export')
  } finally {
    await h.cleanup()
  }
})

test('FIX2: durationSec change invalidates preview and hides stale audio controls (kills Q3/P3)', async () => {
  const h = await mountLipsync(async () => AUDIO_OK())
  try {
    await h.renderWith(SHOTS, 'narrator_calm')
    await h.clickAria('播放預覽')
    const exportButton = [...h.doc.querySelectorAll('button')]
      .find((b) => b.textContent.includes('匯出成片'))
    assert.equal(exportButton.disabled, false, 'fresh preview enables export')
    assert.ok(h.doc.querySelector('audio[aria-label="配音預覽音訊"]'),
      'fresh preview shows audio controls')
    // Q3：已选镜头 durationSec 变动 → 指紋变 → 过期（匯出重锁＋音讯控制隐藏）
    const durationMutated = SHOTS.map((s) =>
      (s.id === 's1' ? { ...s, durationSec: 9 } : s))
    await h.renderWith(durationMutated, 'narrator_calm')
    assert.equal(exportButton.disabled, true,
      'durationSec change must invalidate the preview (kills Q3)')
    assert.equal(h.doc.querySelector('audio[aria-label="配音預覽音訊"]'), null,
      'stale preview must hide audio controls (kills P3 regression)')
    assert.match(h.doc.body.textContent, /已過期/)
    // 重新產生 → 恢復
    await h.clickAria('播放預覽')
    assert.equal(exportButton.disabled, false, 'regenerated preview re-enables export')
    assert.ok(h.doc.querySelector('audio[aria-label="配音預覽音訊"]'),
      'regenerated preview restores audio controls')
  } finally {
    await h.cleanup()
  }
})

test('FIX2: onEnded resets playing state (kills Q5)', async () => {
  const h = await mountLipsync(async () => AUDIO_OK())
  try {
    await h.renderWith(SHOTS, 'narrator_calm')
    await h.clickAria('播放預覽') // 產生預覽
    const audio = h.doc.querySelector('audio[aria-label="配音預覽音訊"]')
    assert.ok(audio, 'audio element must exist after generation')
    // play() 成功解析 → playing=true（aria-label 暫停預覽）
    h.dom.window.HTMLMediaElement.prototype.play = async () => {}
    await h.clickAria('播放預覽')
    assert.ok(h.doc.querySelector('[aria-label="暫停預覽"]'),
      'playing state true after play() resolves')
    // 播放結束事件 → playing 重設（Q5：onEnded 不重設 → 此断言红）
    await act(async () => audio.dispatchEvent(new h.dom.window.Event('ended')))
    assert.ok(h.doc.querySelector('[aria-label="播放預覽"]'),
      'ended event must reset playing state (kills Q5)')
    assert.ok(!h.doc.querySelector('[aria-label="暫停預覽"]'))
  } finally {
    await h.cleanup()
  }
})

test('FIX1: play() rejection sets error and keeps playing state false', async () => {
  const h = await mountLipsync(async () => AUDIO_OK())
  try {
    await h.renderWith(SHOTS, 'narrator_calm')
    await h.clickAria('播放預覽') // 產生預覽
    h.dom.window.HTMLMediaElement.prototype.play = async () => { throw new Error('not allowed') }
    await h.clickAria('播放預覽') // 播放分支 → play() 被拒
    assert.match(h.doc.body.textContent, /預覽音訊播放失敗/,
      'rejection branch must surface the error')
    assert.ok(h.doc.querySelector('[aria-label="播放預覽"]'),
      'label must stay 播放預覽 — setPlaying must not run before play() resolves')
    assert.ok(!h.doc.querySelector('[aria-label="暫停預覽"]'))
  } finally {
    await h.cleanup()
  }
})

test('FU1 L1: stale preview resets playing and hides audio controls', async () => {
  const h = await mountLipsync(async () => AUDIO_OK())
  try {
    await h.renderWith(SHOTS, 'narrator_calm')
    await h.clickAria('播放預覽') // 產生預覽
    h.dom.window.HTMLMediaElement.prototype.play = async () => {}
    await h.clickAria('播放預覽') // 播放 → playing=true
    assert.ok(h.doc.querySelector('[aria-label="暫停預覽"]'), 'should be playing')
    // 音色變動 → 指紋過期（L1：effect 須重設 playing 並隱藏音訊控制）
    await h.renderWith(SHOTS, 'warm_storyteller')
    assert.ok(!h.doc.querySelector('audio[aria-label="配音預覽音訊"]'),
      'stale preview must hide audio controls')
    assert.ok(h.doc.querySelector('[aria-label="播放預覽"]'),
      'stale preview must reset playing (L1)')
    assert.match(h.doc.body.textContent, /已過期/)
  } finally {
    await h.cleanup()
  }
})

test('FU1 L7: select does not fall back to narrator_calm for invalid/empty voice', async () => {
  const h = await mountLipsync(async () => AUDIO_OK())
  try {
    for (const bad of ['preset-male', 'custom-emotion', '']) {
      await h.renderWith(SHOTS, bad)
      const select = h.doc.querySelector('#dc-voice')
      assert.ok(select, 'voice select must exist')
      assert.equal(select.value, '',
        `voice=${bad} must render the empty placeholder, not narrator_calm`)
      assert.match(h.doc.body.textContent, /不受支援|不支持/,
        `voice=${bad} must show explicit unsupported alert`)
    }
    // 有效音色仍正確選中（未釘的回退不應影響正常路徑）
    await h.renderWith(SHOTS, 'teacher_clear')
    assert.equal(h.doc.querySelector('#dc-voice').value, 'teacher_clear')
  } finally {
    await h.cleanup()
  }
})

// 缺口2 的 gate 面板時間軸測試（含 textarea 输入）移至独立档
// tests/directorConsoleGateTimeline.test.mjs：react/react-dom 必须於 JSDOM
// 全域安装後動態 import（静态早期初始化会令 onChange 输入路径失效——
// 2026-12-23 探针实证；click 路径不受影响，故本档 T6-T9 维持静态 import）。

test('FIX1: runNodeTest adapter exits 1 on failing file; count-missing branch pinned to exit(1)', async () => {
  const frontendRoot = fileURLToPath(new URL('..', import.meta.url))
  const adapter = join(frontendRoot, 'tests', 'runNodeTest.mjs')
  const tmp = join(frontendRoot, '.tmp', 'adapter-fix1')
  mkdirSync(tmp, { recursive: true })
  // 行為：失敗測試檔 → adapter exit 1（counts 存在、fail>0 分支）
  const failFile = join(tmp, 'failing.mjs')
  writeFileSync(failFile,
    "import test from 'node:test'\ntest('boom', () => { throw new Error('x') })\n",
    'utf8')
  const proc = spawnSync(process.execPath, [adapter, failFile],
    { cwd: frontendRoot, encoding: 'utf8' })
  assert.equal(proc.status, 1, 'failing test file must make the adapter exit 1')
  // 源級钉住：計數缺失分支一律 exit(1)（不再 result.status ?? 1 放行）。
  // 誠實揭露：node --test 的 TAP runner 下「status 0＋計數缺失」實際不可達
  // （REQA-B 亦標 NOT VERIFIED）；此修為防禦性加固，以源級断言钉住。
  const src = readFileSync(adapter, 'utf8')
  assert.match(src, /child failed or TAP counts missing'[\s\S]{0,240}process\.exit\(1\)/)
  assert.ok(!src.includes('result.status ?? 1'),
    'old pass-through exit(result.status ?? 1) must be gone')
})

// ==================== FU2（#W1787）存活突變／P3 競態的紅燈測試 ====================

test('FU2 U2: A→B→A keeps the preview stale until regeneration (kills missing setPreviewFor)', async () => {
  const h = await mountLipsync(async () => AUDIO_OK())
  try {
    await h.renderWith(SHOTS, 'narrator_calm')
    await h.clickAria('播放預覽') // 產生 A 預覽
    const exportButton = [...h.doc.querySelectorAll('button')]
      .find((b) => b.textContent.includes('匯出成片'))
    assert.equal(exportButton.disabled, false, 'fresh A preview enables export')
    await h.renderWith(SHOTS, 'warm_storyteller') // B → 過期
    assert.equal(exportButton.disabled, true, 'B must invalidate the preview')
    await h.renderWith(SHOTS, 'narrator_calm') // 回到 A
    assert.equal(exportButton.disabled, true,
      'returning to the original voice must NOT revive the old preview (kills missing setPreviewFor)')
    assert.match(h.doc.body.textContent, /已過期/)
  } finally {
    await h.cleanup()
  }
})

test('FU2 U4: play is disabled while generating; duplicate click issues no second request (kills missing disabled={audioBusy})', async () => {
  let releaseAudio = null
  const audioBodies = []
  const h = await mountLipsync(async (url, init) => {
    if (String(url).includes('/assemble-episode')) return Response.json(EXPORT_OK)
    audioBodies.push(init && init.body)
    return new Promise((resolve) => { releaseAudio = () => resolve(AUDIO_OK()) })
  })
  try {
    await h.renderWith(SHOTS, 'narrator_calm')
    await h.clickAria('播放預覽') // 生成進行中
    const playButton = h.doc.querySelector('[aria-label="播放預覽"]')
    assert.equal(playButton.disabled, true, 'play must be disabled while audio is generating')
    await h.clickAria('播放預覽') // 額外點擊：disabled 應拋棄
    assert.equal(audioBodies.length, 1,
      'duplicate click while generating must not fire a second audio request')
    await act(async () => { if (releaseAudio) releaseAudio() })
    assert.equal(audioBodies.length, 1, 'no duplicate request after generation completes')
  } finally {
    await h.cleanup()
  }
})

test('FU2 P3: late resolve of a stale play() must not leave playing=true (kills missing fingerprint re-check)', async () => {
  let resolvePlay = null
  const h = await mountLipsync(async () => AUDIO_OK())
  try {
    await h.renderWith(SHOTS, 'narrator_calm')
    await h.clickAria('播放預覽') // 產生 A 預覽
    h.dom.window.HTMLMediaElement.prototype.play = () => new Promise((resolve) => { resolvePlay = resolve })
    await h.clickAria('播放預覽') // play() 進行中（pending）
    await h.renderWith(SHOTS, 'warm_storyteller') // B → 過期
    await h.renderWith(SHOTS, 'narrator_calm') // 回 A 仍過期（setPreviewFor('')）
    assert.ok(!h.doc.querySelector('[aria-label="暫停預覽"]'),
      'must not show 暫停預覽 while the preview is stale')
    await act(async () => { if (resolvePlay) resolvePlay() })
    assert.ok(!h.doc.querySelector('[aria-label="暫停預覽"]'),
      'late resolve of a stale play() must not set playing=true (P3)')
    assert.ok(h.doc.querySelector('[aria-label="播放預覽"]'))
  } finally {
    await h.cleanup()
  }
})
