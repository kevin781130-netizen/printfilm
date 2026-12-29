// W4131 F1/F2：真實鏡頭顯示（status 建卡＋可預覽）與成片可播入口（含過期標記）。
import assert from 'node:assert/strict'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { parseDirectorStatus, shotsFromStatus } from '../src/lib/directorWorkflow.ts'

const STATUS_BASE = { generated: [1, 2], assembled_url: null, assembled_stale: false }

test('parseDirectorStatus accepts per-shot urls; old backend (no field) still parses; malformed rejects', () => {
  const ok = parseDirectorStatus({
    ...STATUS_BASE,
    shots: [
      { shot_no: 1, url: '/static/generated/director/p2/shot_001.mp4' },
      { shot_no: 2, url: '/static/generated/p2/shot_002_1798561196.mp4' },
    ],
  })
  assert.deepEqual(ok.shots, [
    { shot_no: 1, url: '/static/generated/director/p2/shot_001.mp4' },
    { shot_no: 2, url: '/static/generated/p2/shot_002_1798561196.mp4' },
  ])
  // 舊後端無 shots 欄位：仍可解析（向後相容）
  assert.equal(parseDirectorStatus(STATUS_BASE).shots, undefined)
  // 形狀不對 fail-closed
  assert.equal(parseDirectorStatus({ ...STATUS_BASE, shots: [{ shot_no: 1, url: 'http://evil/x.mp4' }] }), null)
  assert.equal(parseDirectorStatus({ ...STATUS_BASE, shots: 'x' }), null)
  assert.equal(parseDirectorStatus({ ...STATUS_BASE, shots: [{ shot_no: 0, url: '/static/a.mp4' }] }), null)
})

test('shotsFromStatus builds previewable cards from generated list + per-shot urls', () => {
  const status = {
    ...STATUS_BASE,
    generated: [1, 2, 3],
    shots: [{ shot_no: 2, url: '/static/generated/p2/shot_002.mp4' }], // 部分鏡有 URL
  }
  const cards = shotsFromStatus(status)
  assert.equal(cards.length, 3) // 由 generated 清單建卡
  assert.deepEqual(cards.map((c) => c.shot_no), [1, 2, 3])
  assert.equal(cards[0].selected, true)
  assert.equal(cards[1].videoUrl, '/static/generated/p2/shot_002.mp4')
  assert.equal(cards[0].videoUrl, null) // 無 URL → 無預覽，不虛構
  assert.deepEqual(shotsFromStatus({ ...STATUS_BASE, generated: [] }), [])
  assert.deepEqual(shotsFromStatus(null), [])
})

test('WorkflowModePanel renders the play-assembled link; stale marked; absent when no url', async () => {
  const { createServer } = await import('vite')
  const react = (await import('@vitejs/plugin-react')).default
  const { createElement } = await import('react')
  const { renderToStaticMarkup } = await import('react-dom/server')
  const server = await createServer({ configFile: false, root: fileURLToPath(new URL('..', import.meta.url)),
    plugins: [react()], cacheDir: '.tmp/vite-w4131-shots',
    server: { middlewareMode: true, hmr: false, ws: false, watch: null } })
  try {
    const { default: Panel } = await server.ssrLoadModule('/src/features/director-console/WorkflowModePanel.tsx')
    const base = {
      mode: 'short_drama', onMode() {}, refCap: 12, onRefCap() {},
      progress: { characterCount: 0, lockedCount: 0, shotCount: 0, shotsConfirmed: false, generatedCount: 0, assembled: false },
      onApplyRhythm() {}, onPlan() {}, planStatus: 'idle', plan: null,
      refmod: { name: '', strength: 1 }, onRefmod() {}, musicUrl: '', onMusicUrl() {},
      onAssemble() {}, assembleStatus: 'idle', canAssemble: false,
    }
    const html = renderToStaticMarkup(createElement(Panel, { ...base, assembledUrl: '/static/generated/p2/final.mp4', assembledStale: false }))
    assert.match(html, /data-testid="play-assembled"/)
    assert.match(html, /播放成片/)
    assert.match(html, /href="\/static\/generated\/p2\/final\.mp4"/)
    assert.doesNotMatch(html, /過期/)
    const stale = renderToStaticMarkup(createElement(Panel, { ...base, assembledUrl: '/static/generated/p2/final.mp4', assembledStale: true }))
    assert.match(stale, /過期/)
    const none = renderToStaticMarkup(createElement(Panel, { ...base, assembledUrl: null, assembledStale: false }))
    assert.doesNotMatch(none, /data-testid="play-assembled"/)
  } finally { await server.close() }
})