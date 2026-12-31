import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { CODE_VIDEO_PATH } from '../src/lib/siteLinks.ts'
import { canRenderCodeVideo, EXAMPLE_SEGMENTS, makeCodeVideoPreview, segmentStarts, moveSegment, formatTimecode, buildCodeVideoHandoff } from '../src/lib/codeVideoWorkbench.ts'

test('code video path stays internal; top nav no longer links it (W4183 decommercialized shell)', () => {
  const nav = readFileSync(new URL('../src/components/layout/SiteNav.tsx', import.meta.url), 'utf8')
  assert.equal(CODE_VIDEO_PATH, '/code-video')
  assert.doesNotMatch(nav, /CODE_VIDEO_PATH|code-video|fog\.printfilm/)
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

// ---- W4291：向導演台看齊——視覺選取、時間碼重排、持久化、CutPilot 母帶交接 ----
test('remotion 視覺選取：指定 visual 照用；未指定或非法值退回循環默认', () => {
  const withVisual = makeCodeVideoPreview('remotion', 't', [{ ...EXAMPLE_SEGMENTS[0], visual: 'orbits' }])
  assert.equal(JSON.parse(withVisual.payload.input.props_json).script.scenes[0].visual, 'orbits')
  const invalid = makeCodeVideoPreview('remotion', 't', [{ ...EXAMPLE_SEGMENTS[0], visual: 'bogus' }])
  assert.equal(JSON.parse(invalid.payload.input.props_json).script.scenes[0].visual, 'accretion-disk')
  const plain = makeCodeVideoPreview('remotion', 't', EXAMPLE_SEGMENTS)
  const scenes = JSON.parse(plain.payload.input.props_json).script.scenes
  assert.deepEqual(scenes.map((s) => s.visual), ['accretion-disk', 'orbits', 'layers'], '未指定時維持循環')
  for (const visual of ['orbits', 'aureole-lamp', 'prism-light', 'pulse-grid']) {
    const segments = [{ ...EXAMPLE_SEGMENTS[0], visual }]
    assert.equal(makeCodeVideoPreview('motion_canvas', 't', segments), null)
    assert.equal(JSON.parse(makeCodeVideoPreview('remotion', 't', segments).payload.input.props_json)
      .script.scenes[0].visual, visual)
  }
})

test('segmentStarts 給每段起訖秒；moveSegment 重排；formatTimecode 轉 m:ss', () => {
  assert.deepEqual(segmentStarts(EXAMPLE_SEGMENTS), [0, 3, 6])
  assert.deepEqual(segmentStarts([{ seconds: 5 }, { seconds: 2 }]), [0, 5])
  const moved = moveSegment(EXAMPLE_SEGMENTS, 0, 1)
  assert.equal(moved[0].title, EXAMPLE_SEGMENTS[1].title)
  assert.equal(moved[1].title, EXAMPLE_SEGMENTS[0].title)
  assert.equal(moveSegment(EXAMPLE_SEGMENTS, 0, -1).length, 3, '邊界不動')
  assert.equal(formatTimecode(0), '0:00')
  assert.equal(formatTimecode(65), '1:05')
})

test('buildCodeVideoHandoff：幀對齊、連續覆蓋、cue 着陸於對應鏡（CutPilot 契約）', () => {
  const doc = buildCodeVideoHandoff({
    topic: '黑洞是什麼', engineId: 'remotion', segments: EXAMPLE_SEGMENTS,
    sha256: 'a'.repeat(64), sequenceId: 'seq-test',
  })
  assert.equal(doc.schema_version, 1)
  assert.equal(doc.project_id, 'code-video')
  assert.equal(doc.source_revision, '1')
  assert.ok(doc.model_metadata && Object.keys(doc.model_metadata).length > 0)
  assert.equal(doc.title, '黑洞是什麼')
  const source = doc.source
  assert.equal(source.path, 'master.mp4')
  assert.equal(source.fps_num, 30); assert.equal(source.fps_den, 1)
  assert.equal(source.frame_count, 270, '9 秒 × 30fps')
  assert.equal(source.duration_ticks, 270 * 4000, 'duration_ticks = frame_count × ticks_per_frame')
  assert.equal(source.width, 1280); assert.equal(source.height, 720)
  assert.equal(source.caption_state, 'clean')
  assert.equal(source.sha256, 'a'.repeat(64))
  let cursor = 0
  for (const shot of doc.shots) {
    assert.equal(shot.start_tick, cursor, 'shots 連續覆蓋')
    assert.equal(shot.end_tick % 4000, 0, 'end 對齊幀格')
    cursor = shot.end_tick
  }
  assert.equal(cursor, source.duration_ticks, '覆蓋至結尾')
  assert.deepEqual(doc.shots.map((s) => s.shot_id), ['scene-1', 'scene-2', 'scene-3'])
  assert.equal(doc.dialogue.length, 3)
  doc.dialogue.forEach((cue, i) => {
    assert.equal(cue.cue_id, `cue-${i + 1}`)
    assert.equal(cue.shot_id, `scene-${i + 1}`)
    assert.equal(cue.text, EXAMPLE_SEGMENTS[i].narration)
    assert.equal(cue.lang, 'zh')
    assert.equal(cue.timing_source, 'manual')
    assert.ok(cue.start_tick < cue.end_tick)
  })
  const motion = buildCodeVideoHandoff({ topic: 't', engineId: 'motion_canvas', segments: EXAMPLE_SEGMENTS, sha256: 'b'.repeat(64) })
  assert.equal(motion.source.fps_num, 24); assert.equal(motion.source.width, 640)
  assert.equal(motion.source.duration_ticks, 9 * 24 * 5000)
})

test('頁面：視覺選取、時間碼、重排、持久化與母帶交接出口都在（W4291）', () => {
  const page = readFileSync(new URL('../src/pages/CodeVideoPage.tsx', import.meta.url), 'utf8')
  assert.match(page, /buildCodeVideoHandoff/, '有 handoff 組裝')
  assert.match(page, /crypto\.subtle\.digest/, 'SHA-256 用戶端算')
  assert.match(page, /printfilm-code-video/, 'localStorage 持久化鍵')
  assert.match(page, /moveSegment/, '重排')
  assert.match(page, /formatTimecode|segmentStarts/, '時間碼')
  assert.match(page, /visual/, '視覺選取')
})
