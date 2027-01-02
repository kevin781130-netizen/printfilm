import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'

const read = (p) => readFile(new URL(`../${p}`, import.meta.url), 'utf8')

test('W4139 步驟 3：鎖定無字幕預設勾選並渲染四種音訊模式', async () => {
  const server = await createServer({ server: { middlewareMode: true, hmr: false, ws: false, watch: null }, appType: 'custom', logLevel: 'silent' })
  try {
    const { default: Panel } = await server.ssrLoadModule('/src/features/director-console/AudioSubtitlePanel.tsx')
    const html = renderToStaticMarkup(createElement(Panel, { noSubtitles: true, onNoSubtitles() {}, audioMode: 'bed', onAudioMode() {}, musicUrl: '', onMusicUrl() {}, voiceTrack: '', onVoiceTrack() {} }))
    assert.match(html, /type="checkbox"[^>]*checked/)
    for (const label of ['配樂墊底', '音樂主導', '保留原聲', '靜音']) assert.ok(html.includes(label), label)
  } finally { await server.close() }
})

test('W4144 頁面：單頁三區（取代 W4139 的 4 分頁）、預設無字幕、不含「指令碼」', async () => {
  const page = await read('src/features/director-console/DirectorConsolePage.tsx')
  assert.match(page, /useState\(true\)[\s\S]{0,40}/)
  assert.match(page, /noSubtitles/)
  assert.match(page, /<PrepDrawer/)
  assert.match(page, /<ShotStage/)
  assert.match(page, /<GlobalBar/)
  assert.doesNotMatch(page, /<WorkbenchTabs/)
  for (const f of ['AudioSubtitlePanel', 'CastLockPanel', 'WorkflowModePanel', 'PrepDrawer', 'ShotStage', 'ShotMediaStrip', 'GlobalBar']) assert.ok(!(await read(`src/features/director-console/${f}.tsx`)).includes('指令碼'))
})

test('W4139 API：舊後端 422 時去掉新欄位重試', async () => {
  const api = await read('src/api/directorWorkflow.ts')
  // W4161：改為依序降級（完整 → 去鏡位情緒 → 去全部新欄位），只有 422 才往下。
  assert.match(api, /\[body, withoutV7Fields\(body\), withoutNewFields\(body\)\]/)  // W4361：有 LoRA 時降級不再拿掉 loras
  assert.match(api, /if \(!is422\(cause\)\) throw cause/)
})

test('W4139 CSS：導演台還原外洩的 .pf-card 窄條與截斷', async () => {
  const css = await read('src/features/director-console/directorConsole.css')
  assert.match(css, /\.dc-page \.pf-card\s*\{[^}]*width:\s*auto[^}]*overflow:\s*visible/)
})
