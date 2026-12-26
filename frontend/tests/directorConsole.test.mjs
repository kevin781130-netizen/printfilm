import assert from 'node:assert/strict'
import test from 'node:test'
import { parseDirectorScript, shotsToScriptText } from '../src/lib/directorConsole.ts'
import { fetchDirectorShots, productionShotsToDirectorShots } from '../src/features/director-console/directorConsoleApi.ts'

const backendShot = (overrides = {}) => ({
  shot_id: 's1',
  order: 1,
  title: '開場',
  prompt: '賽車駛過舊街',
  duration: 6,
  camera: 'wide',
  revision: 1,
  stale: false,
  stale_reason: '',
  asset_ids: [],
  asset_revisions: {},
  execution_mode: 'video',
  target_duration_sec: 8,
  approval_status: 'approved',
  previs: null,
  video_task: null,
  video: null,
  ...overrides,
})

test('parseDirectorScript keeps one shot per non-empty line and strips heading markers', () => {
  const shots = parseDirectorScript('# 開場：台北夜空\n\n賽車駛過舊街\n')
  assert.equal(shots.length, 2)
  assert.deepEqual(shots.map((shot) => shot.narration), ['開場：台北夜空', '賽車駛過舊街'])
  assert.deepEqual(shots.map((shot) => shot.shot_no), [1, 2])
  assert.ok(shots.every((shot) => shot.selected && shot.durationSec === 5))
})

test('shotsToScriptText round-trips through parseDirectorScript', () => {
  const shots = parseDirectorScript('# A\nB\nC')
  assert.deepEqual(parseDirectorScript(shotsToScriptText(shots)).map((shot) => shot.narration), ['A', 'B', 'C'])
})

test('productionShotsToDirectorShots sorts by backend order and prefers target_duration_sec', () => {
  const mapped = productionShotsToDirectorShots([
    backendShot({ shot_id: 'second', order: 2, title: '第二鏡', target_duration_sec: 10 }),
    backendShot({ shot_id: 'first', order: 1, title: '第一鏡', target_duration_sec: 4, duration: 6 }),
  ])
  assert.deepEqual(mapped.map((shot) => shot.id), ['first', 'second'])
  assert.deepEqual(mapped.map((shot) => shot.shot_no), [1, 2])
  assert.equal(mapped[0].durationSec, 4)
  assert.equal(mapped[1].durationSec, 10)
  assert.equal(mapped[0].narration, '第一鏡')
  assert.equal(mapped[0].visual, '賽車駛過舊街')
})

test('productionShotsToDirectorShots falls back to duration then 5 and unselects skip shots', () => {
  const [fallback, missing, skipped] = productionShotsToDirectorShots([
    backendShot({ shot_id: 'a', order: 1, target_duration_sec: undefined, duration: 7 }),
    backendShot({ shot_id: 'b', order: 2, target_duration_sec: undefined, duration: undefined }),
    backendShot({ shot_id: 'c', order: 3, execution_mode: 'skip' }),
  ])
  assert.equal(fallback.durationSec, 7)
  assert.equal(missing.durationSec, 5)
  assert.equal(skipped.selected, false)
  assert.equal(fallback.selected, true)
})

test('fetchDirectorShots reads the production view and maps its shots', async () => {
  const loadView = async (projectId, signal) => {
    assert.equal(projectId, 42)
    assert.equal(signal, undefined)
    return {
      document_version: 3,
      status: {},
      assets: {},
      shots: { s2: backendShot({ shot_id: 's2', order: 2 }), s1: backendShot({ shot_id: 's1', order: 1 }) },
    }
  }
  const shots = await fetchDirectorShots(42, loadView)
  assert.deepEqual(shots.map((shot) => shot.id), ['s1', 's2'])
})

test('fetchDirectorShots returns an empty list for an empty project and propagates backend errors', async () => {
  assert.deepEqual(await fetchDirectorShots(7, async () => ({ document_version: 0, status: {}, assets: {}, shots: {} })), [])
  await assert.rejects(
    () => fetchDirectorShots(7, async () => { throw new Error('HTTP 500') }),
    /HTTP 500/,
  )
})
