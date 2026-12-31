import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { planRequest, validateShotDraft, changedShotIds, SHOT_OBJECTS, objectLabel, QWEN3_VOICES } from '../src/lib/codeVideoShots.ts'

const scene = { id: 'shot-2', title: '事件視界', narration: '這條界線叫事件視界。越過就無法返回。', durationSec: 11.4, visual: 'orbits' }

test('planRequest maps workbench segments, defaulting visual', () => {
  const r = planRequest(' 黑洞是什麼 ', [{ title: 'a', seconds: 5, narration: 'n' }, { title: 'b', seconds: 6, narration: 'm', visual: 'layers' }])
  assert.deepEqual(r, { topic: '黑洞是什麼', segments: [{ title: 'a', seconds: 5, narration: 'n', visual: 'orbits' }, { title: 'b', seconds: 6, narration: 'm', visual: 'layers' }] })
})

test('validateShotDraft accepts sorted cues inside the shot and camera in range', () => {
  const r = validateShotDraft(scene, { cues: [{ atSec: 0.3, starts: ['label'] }, { atSec: 5.61, starts: ['infall'] }], camera: { zoom: [1, 1.35], pan: [-70, 15] } })
  assert.equal(r.ok, true)
  assert.deepEqual(r.patch.camera, { zoom: [1, 1.35], pan: [-70, 15] })
})

test('validateShotDraft rejects bad drafts with a Chinese reason', () => {
  assert.match(validateShotDraft(scene, { cues: [{ atSec: 3, starts: [] }, { atSec: 1, starts: [] }] }).error, /由小到大/)
  assert.match(validateShotDraft(scene, { cues: [{ atSec: 11.4, starts: [] }] }).error, /鏡頭長度/)
  assert.match(validateShotDraft(scene, { cues: [{ atSec: 1, starts: ['disk'] }] }).error, /不屬於/)
  assert.match(validateShotDraft(scene, { camera: { zoom: [1, 3], pan: [0, 0] } }).error, /推近/)
  assert.match(validateShotDraft(scene, { camera: { zoom: [1, 1.2], pan: [0, 500] } }).error, /平移/)
})

test('changedShotIds compares per-shot video versions', () => {
  const a = [{ id: 'shot-1', video_url: '/x/shot-1.mp4?v=aa' }, { id: 'shot-2', video_url: '/x/shot-2.mp4?v=bb' }, { id: 'shot-3', video_url: null }]
  const b = [{ id: 'shot-1', video_url: '/x/shot-1.mp4?v=aa' }, { id: 'shot-2', video_url: '/x/shot-2.mp4?v=cc' }, { id: 'shot-3', video_url: '/x/shot-3.mp4?v=dd' }]
  assert.deepEqual(changedShotIds(a, b), ['shot-2', 'shot-3'])
})

test('object vocabulary matches the engine and has labels', () => {
  assert.deepEqual(SHOT_OBJECTS.orbits, ['arcs', 'infall', 'particles', 'label', 'lens'])
  assert.equal(objectLabel('infall'), '墜落物質')
})

test('code video page mounts the shot panel for remotion and the panel uses the shots API', () => {
  const page = readFileSync(new URL('../src/pages/CodeVideoPage.tsx', import.meta.url), 'utf8')
  assert.match(page, /engine === 'remotion' && <CodeVideoShotsPanel/)
  const panel = readFileSync(new URL('../src/features/code-video/CodeVideoShotsPanel.tsx', import.meta.url), 'utf8')
  for (const fn of ['createShotPlan', 'shotStill', 'saveShot', 'renderShots', 'voiceShots']) assert.match(panel, new RegExp(`${fn}(<\\w+>)?\\(`))
  assert.match(panel, /renderShots(<\w+>)?\(plan\.plan_id, \{ only: selected\.id \}\)/)
  assert.doesNotMatch(panel, /window\.confirm/)
})

test('W4394 panel lets the user pick the voice engine and sends it with the voice call', () => {
  const panel = readFileSync(new URL('../src/features/code-video/CodeVideoShotsPanel.tsx', import.meta.url), 'utf8')
  const tools = readFileSync(new URL('../src/api/tools.ts', import.meta.url), 'utf8')
  assert.match(panel, /<option value="windows_sapi">Windows 配音<\/option>/)
  assert.match(panel, /<option value="qwen3_local">Qwen3 本機<\/option>/)
  assert.match(panel, /voiceEngine === 'qwen3_local' \? \{ engine: voiceEngine, voice: qwenVoice \} : \{ engine: voiceEngine \}/)
  assert.match(tools, /voiceShots = <T,>\(planId: string, body: ShotVoiceBody = [^\n]*'POST', body\)/)
  assert.deepEqual([...QWEN3_VOICES], ['Vivian', 'Serena', 'Uncle_Fu', 'Dylan', 'Eric'])
})
