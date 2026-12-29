import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { CODE_VIDEO_PATH } from '../src/lib/siteLinks.ts'
import { canRenderCodeVideo, EXAMPLE_SEGMENTS, makeCodeVideoPreview } from '../src/lib/codeVideoWorkbench.ts'

test('code video is an internal navigation link for all visitors', () => {
  const nav = readFileSync(new URL('../src/components/layout/SiteNav.tsx', import.meta.url), 'utf8')
  const link = nav.slice(nav.indexOf('function renderCodeVideo'), nav.indexOf('function renderMarketplace'))
  assert.equal(CODE_VIDEO_PATH, '/code-video')
  assert.match(link, /<Link to=\{CODE_VIDEO_PATH\}/)
  assert.doesNotMatch(link, /target=|href=|fog\.printfilm/)
})

test('confirming a preview unlocks it and editing requires confirmation again', () => {
  const initial = makeCodeVideoPreview('remotion', 'Black holes', EXAMPLE_SEGMENTS)
  const edited = makeCodeVideoPreview('remotion', 'Gravity', EXAMPLE_SEGMENTS)
  assert.equal(canRenderCodeVideo(initial, null, false), false)
  assert.equal(canRenderCodeVideo(initial, initial, false), true)
  assert.equal(canRenderCodeVideo(edited, initial, false), false)
  assert.equal(canRenderCodeVideo(initial, initial, true), false)
})

test('each engine receives its native script format', () => {
  const remotion = makeCodeVideoPreview('remotion', 'Black holes', EXAMPLE_SEGMENTS)
  const motion = makeCodeVideoPreview('motion_canvas', 'Black holes', EXAMPLE_SEGMENTS)
  assert.equal(remotion.payload.input.scene_id, 'ScienceExplainer')
  assert.equal(JSON.parse(remotion.payload.input.props_json).script.scenes[1].narration, EXAMPLE_SEGMENTS[1].narration)
  assert.equal(motion.payload.input.props_json.shots[1].duration_s, EXAMPLE_SEGMENTS[1].seconds)
  assert.equal(motion.payload.input.duration_sec, 9)
  assert.equal(makeCodeVideoPreview('remotion', 'Black holes', [{ ...EXAMPLE_SEGMENTS[0], seconds: 16 }]), null)
})

test('page calls the selector after the confirmation guard and exposes the preview video', () => {
  const page = readFileSync(new URL('../src/pages/CodeVideoPage.tsx', import.meta.url), 'utf8')
  const dispatch = page.slice(page.indexOf('async function render()'), page.indexOf('return <main'))
  assert.match(dispatch, /if \(!preview \|\| !canRenderCodeVideo[\s\S]*return[\s\S]*await renderWithStudioEngine\(preview\.payload\)/)
  assert.match(page, /<video controls src=\{previewUrl\}/)
  assert.match(page, /download="science-video\.mp4"/)
})

test('motion_canvas shots carry title and narration; remotion payload is unchanged', () => {
  const motion = makeCodeVideoPreview('motion_canvas', 'Black holes', EXAMPLE_SEGMENTS)
  motion.payload.input.props_json.shots.forEach((shot, i) => {
    assert.equal(shot.title, EXAMPLE_SEGMENTS[i].title)
    assert.equal(shot.narration, EXAMPLE_SEGMENTS[i].narration)
    assert.equal(shot.duration_s, EXAMPLE_SEGMENTS[i].seconds)
  })
  const remotion = makeCodeVideoPreview('remotion', 'Black holes', EXAMPLE_SEGMENTS)
  const scene = JSON.parse(remotion.payload.input.props_json).script.scenes[0]
  assert.deepEqual(Object.keys(scene).sort(), ['durationSec', 'id', 'narration', 'title', 'visual'])
  assert.equal(JSON.parse(remotion.payload.input.props_json).script.scenes.length, 3)
})

test('motion_canvas enforces title<=100 and narration<=500 instead of sending an invalid payload', () => {
  const seg = (title, narration) => [{ title, seconds: 3, narration }]
  assert.ok(makeCodeVideoPreview('motion_canvas', 't', seg('題'.repeat(100), '述'.repeat(500))))
  assert.equal(makeCodeVideoPreview('motion_canvas', 't', seg('題'.repeat(101), '述')), null)
  assert.equal(makeCodeVideoPreview('motion_canvas', 't', seg('題', '述'.repeat(501))), null)
  assert.ok(makeCodeVideoPreview('remotion', 't', seg('題'.repeat(101), '述')))
})
