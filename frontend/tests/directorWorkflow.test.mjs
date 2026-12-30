// 導演台工作流：短劇／MV 模式、每鏡 5–15s、最多 12–15 參考（角色鎖臉優先）、階段狀態。
import assert from 'node:assert/strict'
import test from 'node:test'
import {
  MINIMAX_REF_DEFAULT, MINIMAX_REF_MAX, OUTPUT_MODES, applyModeRhythm, normalizeOutputMode, planShotReferences, workflowStages,
} from '../src/lib/directorWorkflow.ts'

const shot = (id, durationSec) => ({ id, shot_no: Number(id), narration: 'n', visual: 'v', durationSec, selected: true })

test('normalizeOutputMode falls back to short_drama for unknown values', () => {
  assert.equal(normalizeOutputMode('mv'), 'mv')
  assert.equal(normalizeOutputMode('short_drama'), 'short_drama')
  assert.equal(normalizeOutputMode('x'), 'short_drama')
  assert.equal(normalizeOutputMode(undefined), 'short_drama')
})

test('modes differ in rhythm and music; both keep 5-15s shots', () => {
  assert.equal(OUTPUT_MODES.short_drama.minSec, 5); assert.equal(OUTPUT_MODES.short_drama.maxSec, 15)
  assert.equal(OUTPUT_MODES.mv.minSec, 5); assert.ok(OUTPUT_MODES.mv.maxSec < 15)
  assert.equal(OUTPUT_MODES.mv.music, 'lead'); assert.equal(OUTPUT_MODES.short_drama.music, 'bed')
})

test('applyModeRhythm clamps durations per mode and does not mutate', () => {
  const src = [shot('1', 2), shot('2', 10), shot('3', 20)]
  const d = applyModeRhythm(src, 'short_drama').map((s) => s.durationSec)
  assert.deepEqual(d, [5, 10, 15])
  const m = applyModeRhythm(src, 'mv').map((s) => s.durationSec)
  assert.deepEqual(m, [5, OUTPUT_MODES.mv.maxSec, OUTPUT_MODES.mv.maxSec])
  assert.equal(src[0].durationSec, 2)
})

test('planShotReferences puts locked character refs first, dedupes, caps at 12 default and 15 max', () => {
  const chars = ['c1', 'c2']; const extra = Array.from({ length: 20 }, (_, i) => `e${i}`)
  const p = planShotReferences(chars, [...extra, 'c1'])
  assert.equal(MINIMAX_REF_DEFAULT, 12); assert.equal(MINIMAX_REF_MAX, 15)
  assert.equal(p.refs.length, 12); assert.deepEqual(p.refs.slice(0, 2), chars)
  assert.equal(p.dropped, 10)
  const q = planShotReferences(chars, extra, 15)
  assert.equal(q.refs.length, 15)
  assert.equal(planShotReferences(chars, extra, 99).refs.length, 15)
  assert.equal(planShotReferences(chars, extra, 0).refs.length, 1)
})

test('character refs are never dropped in favour of extras, even when over the cap', () => {
  const chars = Array.from({ length: 16 }, (_, i) => `c${i}`)
  const p = planShotReferences(chars, ['e1'], 12)
  assert.equal(p.refs.length, 12); assert.ok(p.refs.every((r) => r.startsWith('c'))); assert.equal(p.charactersTruncated, true)
})

test('workflowStages marks the first unfinished stage as current and later ones locked', () => {
  const base = { characterCount: 2, lockedCount: 0, shotCount: 0, shotsConfirmed: false, generatedCount: 0, assembled: false }
  const s0 = workflowStages(base)
  assert.deepEqual(s0.map((s) => s.key), ['turnaround', 'script', 'storyboard', 'generate', 'assemble'])
  assert.equal(s0[0].state, 'current'); assert.ok(s0.slice(1).every((s) => s.state === 'todo'))
  const s1 = workflowStages({ ...base, lockedCount: 2, shotCount: 3 })
  assert.deepEqual(s1.map((s) => s.state), ['done', 'done', 'current', 'todo', 'todo'])
  const s2 = workflowStages({ ...base, lockedCount: 2, shotCount: 3, shotsConfirmed: true, generatedCount: 3 })
  assert.deepEqual(s2.map((s) => s.state), ['done', 'done', 'done', 'done', 'current'])
  assert.ok(workflowStages({ ...base, lockedCount: 2, shotCount: 3, shotsConfirmed: true, generatedCount: 3, assembled: true }).every((s) => s.state === 'done'))
})

test('no characters means the turnaround stage is skipped, not blocking', () => {
  const s = workflowStages({ characterCount: 0, lockedCount: 0, shotCount: 1, shotsConfirmed: false, generatedCount: 0, assembled: false })
  assert.equal(s[0].state, 'done')
})

test('duplicate character refs are collapsed before counting against the cap', () => {
  const p = planShotReferences(['c1', 'c1', 'c2'], ['e1'], 12)
  assert.deepEqual(p.refs, ['c1', 'c2', 'e1']); assert.equal(p.dropped, 0)
})

import { buildPlanRequest } from '../src/lib/directorWorkflow.ts'


test('buildPlanRequest sends mode, clamped ref cap, every selected model and per-shot refs', () => {
  const shots = [shot('2', 6), shot('1', 5), { ...shot('3', 7), selected: false }]
  const req = buildPlanRequest({ shots, mode: 'mv', refCap: 99, selectedModels: ['b', 'a'], allowedModels: ['a', 'b', 'c'], characterRefs: ['c1'], extraRefs: ['e1'] })
  assert.equal(req.mode, 'mv'); assert.equal(req.ref_cap, MINIMAX_REF_MAX)
  assert.deepEqual(req.models, ['b', 'a']); assert.deepEqual(req.allowed_models, ['a', 'b', 'c'])
  assert.deepEqual(req.shots.map((s) => s.shot_no), [1, 2])
  assert.deepEqual(req.shots[0].character_refs, ['c1']); assert.deepEqual(req.shots[0].refs, ['e1'])
  assert.equal(req.shots[0].prompt, 'v')
})

test('buildPlanRequest returns null when no model is selected or no shot is selected', () => {
  const base = { shots: [shot('1', 5)], mode: 'short_drama', refCap: 12, selectedModels: ['a'], allowedModels: ['a'], characterRefs: [], extraRefs: [] }
  assert.equal(buildPlanRequest({ ...base, selectedModels: [] }), null)
  assert.equal(buildPlanRequest({ ...base, shots: [{ ...shot('1', 5), selected: false }] }), null)
})

test('buildPlanRequest drops selected models that are not allowed instead of sending them', () => {
  const req = buildPlanRequest({ shots: [shot('1', 5)], mode: 'short_drama', refCap: 12, selectedModels: ['a', 'zz'], allowedModels: ['a'], characterRefs: [], extraRefs: [] })
  assert.deepEqual(req.models, ['a'])
})

test('W4201 buildPlanRequest sends has_scene_ref only when the shot has a scene_auto image', () => {
  const base = { shots: [shot('1', 5)], mode: 'short_drama', refCap: 12, selectedModels: ['a'], allowedModels: ['a'], characterRefs: [], extraRefs: [] }
  const withScene = buildPlanRequest({ ...base, shotMedia: { '1': [{ id: 'sc', kind: 'image', url: '/static/scene.png', origin: 'scene_auto', label: '場景 1' }] } })
  assert.equal(withScene.shots[0].has_scene_ref, true)
  const characterOnly = buildPlanRequest({ ...base, shotMedia: { '1': [{ id: 'c', kind: 'image', url: '/static/c.png', origin: 'character_auto', label: '角色' }] } })
  assert.equal(characterOnly.shots[0].has_scene_ref, undefined)
  const noMedia = buildPlanRequest(base)
  assert.equal(noMedia.shots[0].has_scene_ref, undefined)
})

import { characterRefUrls, progressFromStatus } from '../src/lib/directorWorkflow.ts'

const slot = (url, status = 'ready') => ({ status, url })
const ch = (front, side, back, imageUrl = null) => ({ slots: { front: slot(front, front ? 'ready' : 'missing'), side: slot(side, side ? 'ready' : 'missing'), back: slot(back, back ? 'ready' : 'missing') }, imageUrl })

test('characterRefUrls gives front/side/back static urls per character, front first, falls back to imageUrl', () => {
  const refs = characterRefUrls([ch('/static/a_f.png', '/static/a_s.png', null), ch(null, null, null, '/static/b.png')])
  assert.deepEqual(refs, ['/static/a_f.png', '/static/a_s.png', '/static/b.png'])
})

test('characterRefUrls drops non-static, missing and duplicate urls instead of sending ids or foreign urls', () => {
  const refs = characterRefUrls([ch('/other/x.png', '/static/a.png', '/static/a.png'), { slots: { front: slot('/static/z.png', 'missing'), side: slot(null), back: slot(null) }, imageUrl: null }])
  assert.deepEqual(refs, ['/static/a.png'])
})

test('progressFromStatus counts only generated shots that are still selected; assembled needs a fresh file', () => {
  const shots = [shot('1', 5), shot('2', 5), { ...shot('3', 5), selected: false }]
  assert.deepEqual(progressFromStatus(shots, { generated: [1, 3, 9], assembled_url: null, assembled_stale: false }), { generatedCount: 1, assembled: false })
  assert.equal(progressFromStatus(shots, { generated: [1, 2], assembled_url: '/static/a.mp4', assembled_stale: false }).assembled, true)
  assert.equal(progressFromStatus(shots, { generated: [1, 2], assembled_url: '/static/a.mp4', assembled_stale: true }).assembled, false)
  assert.equal(progressFromStatus(shots, { generated: [1], assembled_url: '/static/a.mp4', assembled_stale: false }).assembled, false)
  assert.deepEqual(progressFromStatus(shots, null), { generatedCount: 0, assembled: false })
})

test('buildPlanRequest carries project id, and a valid refmod to every shot; invalid strength is dropped', () => {
  const base = { shots: [shot('1', 5)], mode: 'mv', refCap: 12, selectedModels: ['a'], allowedModels: ['a'], characterRefs: [], extraRefs: [], projectId: 7 }
  const req = buildPlanRequest({ ...base, refmod: { name: 'hero', strength: 0.8 } })
  assert.equal(req.project_id, 7); assert.deepEqual(req.shots[0].refmod, { name: 'hero', strength: 0.8 })
  assert.equal(buildPlanRequest({ ...base, refmod: { name: '  ', strength: 1 } }).shots[0].refmod, undefined)
  assert.equal(buildPlanRequest({ ...base, refmod: { name: 'hero', strength: 9 } }).shots[0].refmod.strength, 2)
})

import { parseDirectorStatus } from '../src/lib/directorWorkflow.ts'

test('parseDirectorStatus accepts the backend shape and rejects anything malformed', () => {
  assert.deepEqual(parseDirectorStatus({ generated: [1, 2], assembled_url: null, assembled_stale: false }), { generated: [1, 2], assembled_url: null, assembled_stale: false })
  for (const bad of [null, {}, { generated: 'x', assembled_url: null }, { generated: [0], assembled_url: null }, { generated: [1], assembled_url: 5 }]) assert.equal(parseDirectorStatus(bad), null)
})

import { AUDIO_MODES, WORKBENCH_TABS, normalizeAudioMode, withoutNewFields } from '../src/lib/directorWorkflow.ts'

test('workbench has exactly four ordered tabs; audio modes are bed/lead/original/mute', () => {
  assert.deepEqual(WORKBENCH_TABS.map((t) => t.key), ['script', 'cast', 'audio', 'output'])
  assert.deepEqual(AUDIO_MODES.map((m) => m.key), ['bed', 'lead', 'original', 'mute'])
  assert.ok(WORKBENCH_TABS.every((t) => t.label && !t.label.includes('指令碼')))
})

test('normalizeAudioMode follows the production mode by default and rejects unknown values', () => {
  assert.equal(normalizeAudioMode(undefined, 'mv'), 'lead')
  assert.equal(normalizeAudioMode(undefined, 'short_drama'), 'bed')
  assert.equal(normalizeAudioMode('mute', 'mv'), 'mute')
  assert.equal(normalizeAudioMode('loud', 'mv'), 'lead')
})

test('buildPlanRequest locks no-subtitles by default and carries the audio mode', () => {
  const base = { shots: [shot('1', 5)], mode: 'mv', refCap: 12, selectedModels: ['a'], allowedModels: ['a'], characterRefs: [], extraRefs: [] }
  const req = buildPlanRequest(base)
  assert.equal(req.no_subtitles, true); assert.equal(req.audio_mode, 'lead')
  const off = buildPlanRequest({ ...base, noSubtitles: false, audioMode: 'mute' })
  assert.equal(off.no_subtitles, false); assert.equal(off.audio_mode, 'mute')
})

test('withoutNewFields drops only fields older backends reject', () => {
  const req = buildPlanRequest({ shots: [shot('1', 5)], mode: 'mv', refCap: 12, selectedModels: ['a'], allowedModels: ['a'], characterRefs: [], extraRefs: [], projectId: 3 })
  const old = withoutNewFields(req)
  assert.equal('no_subtitles' in old, false); assert.equal('audio_mode' in old, false)
  assert.equal(old.project_id, 3); assert.deepEqual(old.models, ['a'])
})

test('parseDirectorStatus keeps optional character_refs only when they are /static urls', () => {
  const ok = parseDirectorStatus({ generated: [], assembled_url: null, character_refs: ['/static/a.png'] })
  assert.deepEqual(ok.character_refs, ['/static/a.png'])
  assert.equal(parseDirectorStatus({ generated: [], assembled_url: null }).character_refs, undefined)
  assert.deepEqual(parseDirectorStatus({ generated: [], assembled_url: null, character_refs: ['http://x/y.png', '/static/b.png', 5] }).character_refs, ['/static/b.png'])
})

import { isProjectMissingError } from '../src/lib/directorWorkflow.ts'

test('isProjectMissingError recognises not-found messages so the cast tab can show a guide instead of a red error', () => {
  for (const m of ['漫剧项目不存在', '漫劇專案不存在', 'Project not found', '404 Not Found']) assert.equal(isProjectMissingError(m), true, m)
  for (const m of ['三視圖讀取逾時（15 秒）', '', null, undefined]) assert.equal(isProjectMissingError(m), false, String(m))
})

test('parseDirectorStatus accepts backend character_refs as [{label,url}] objects and legacy strings (W4144)', async () => {
  const { parseDirectorStatus } = await import('../src/lib/directorWorkflow.ts')
  const base = { generated: [], assembled_url: null, assembled_stale: false }
  const objs = parseDirectorStatus({ ...base, character_refs: [{ label: 'char_head', url: '/static/p/char_head.png' }, { label: 'x', url: 'https://evil/x.png' }, { label: 'char_sheet', url: '/static/p/char_sheet.png' }] })
  assert.deepEqual(objs.character_refs, ['/static/p/char_head.png', '/static/p/char_sheet.png'])
  const strs = parseDirectorStatus({ ...base, character_refs: ['/static/a.png', '/static/a.png', 3] })
  assert.deepEqual(strs.character_refs, ['/static/a.png'])
})

test('V3 episode rows prefer explicit episodes and preserve the legacy playback', async () => {
  const { episodeRows, parseDirectorStatus } = await import('../src/lib/directorWorkflow.ts')
  const legacy = parseDirectorStatus({ generated: [], assembled_url: '/static/old.mp4' })
  assert.deepEqual(episodeRows(legacy, [2]), [{ number: 1, url: '/static/old.mp4' }, { number: 2, url: null }])
  const status = parseDirectorStatus({ generated: [], episodes: [
    { episode_no: 3, url: '/static/third.mp4' }, { episode_no: 1, url: 'https://invalid.test/x' },
  ] })
  assert.deepEqual(episodeRows(status, [3, 4]), [{ number: 3, url: '/static/third.mp4' }, { number: 4, url: null }])
})
