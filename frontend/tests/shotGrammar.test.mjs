import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import {
  BEAT_FUNCTIONS, CAMERA_ANGLES, CAMERA_MOVEMENTS, SHOT_SIZES,
  asCameraAngle, asCameraMovement, asShotSize, beatTraceReport, grammarComplete, parseBeatTable,
} from '../src/lib/shotGrammar.ts'
import { productionShotsToDirectorShots } from '../src/features/director-console/directorConsoleApi.ts'
import { shotsFingerprint } from '../src/lib/directorConsole.ts'

const beat = (n, extra = {}) => ({ beat_id: `b${n}`, sequence: n, scene: 'S1', summary: '開場', duration_sec: 5, function: 'setup', emotion: '平靜', ...extra })

test('列舉值域與後端一致（鍵與中文標籤）', () => {
  assert.deepStrictEqual(Object.keys(SHOT_SIZES), ['close_up', 'medium_close', 'medium', 'wide'])
  assert.deepStrictEqual(Object.keys(CAMERA_ANGLES), ['high', 'low', 'eye_level', 'dutch'])
  assert.deepStrictEqual(Object.keys(CAMERA_MOVEMENTS), ['static', 'push_in', 'pull_out', 'pan', 'track'])
  assert.deepStrictEqual([...BEAT_FUNCTIONS], ['setup', 'inciting', 'rising', 'turn', 'climax', 'resolution'])
})

test('as* 只放行精確列舉值', () => {
  assert.deepStrictEqual(asShotSize('wide'), 'wide')
  for (const bad of ['', 'WIDE', ' wide', 'toString', '__proto__', 'constructor', null, 3, undefined]) {
    assert.deepStrictEqual(asShotSize(bad), undefined, String(bad))
    assert.deepStrictEqual(asCameraAngle(bad), undefined, String(bad))
    assert.deepStrictEqual(asCameraMovement(bad), undefined, String(bad))
  }
})

test('parseBeatTable：缺失/空表/損壞一律 fail-closed，不當成 ready', () => {
  assert.deepStrictEqual(parseBeatTable(undefined), { status: 'not_built', revision: 0, beats: [] })
  assert.deepStrictEqual(parseBeatTable({ status: 'not_built', revision: 0, beats: [] }), { status: 'not_built', revision: 0, beats: [] })
  assert.deepStrictEqual(parseBeatTable({ status: 'ready', revision: 1, beats: [] }).status, 'invalid')
  assert.deepStrictEqual(parseBeatTable({ status: 'ready', revision: 1, beats: [beat(1, { function: 'x' })] }).status, 'invalid')
  assert.deepStrictEqual(parseBeatTable({ status: 'ready', revision: 1, beats: [beat(1), beat(2, { beat_id: 'b1' })] }).status, 'invalid')
  const ok = parseBeatTable({ status: 'ready', revision: 2, beats: [beat(1)] })
  assert.deepStrictEqual(ok.status, 'ready')
  assert.deepStrictEqual(ok.revision, 2)
})

test('beatTraceReport：三維齊全且綁到現行節拍才算可回溯', () => {
  const table = parseBeatTable({ status: 'ready', revision: 1, beats: [beat(1)] })
  const full = { id: 'a', shotSize: 'wide', cameraAngle: 'low', cameraMovement: 'pan', beatId: 'b1' }
  assert.deepStrictEqual(beatTraceReport([full], table), { total: 1, untraceable: [], allTraceable: true })
  assert.deepStrictEqual(beatTraceReport([{ ...full, cameraMovement: undefined }], table).untraceable, ['a'])
  assert.deepStrictEqual(beatTraceReport([{ ...full, beatId: 'zz' }], table).untraceable, ['a'])
  assert.deepStrictEqual(beatTraceReport([full], parseBeatTable(undefined)).allTraceable, false)
  assert.deepStrictEqual(beatTraceReport([], table).allTraceable, false)
  assert.deepStrictEqual(grammarComplete(full), true)
})

const backendShot = (extra = {}) => ({
  shot_id: 's1', order: 1, title: 't', prompt: 'p', duration: 5, camera: 'medium_shot', revision: 1,
  stale: false, stale_reason: '', asset_ids: [], asset_revisions: {}, previs: null, video_task: null, video: null, ...extra,
})

test('後端鏡頭映射：合法值帶入、非法值丟棄、舊資料無新鍵', () => {
  const [legacy] = productionShotsToDirectorShots([backendShot()])
  assert.deepStrictEqual(Object.keys(legacy).sort(), ['durationSec', 'id', 'narration', 'selected', 'shot_no', 'visual'])
  const [mapped] = productionShotsToDirectorShots([backendShot({ shot_size: 'wide', camera_angle: 'bogus', camera_movement: 'pan', beat_id: 'b1' })])
  assert.deepStrictEqual(mapped.shotSize, 'wide')
  assert.deepStrictEqual(mapped.cameraAngle, undefined)
  assert.deepStrictEqual(mapped.cameraMovement, 'pan')
  assert.deepStrictEqual(mapped.beatId, 'b1')
})

test('指紋：舊資料不變；標註後變動會使確認失效', () => {
  const base = { id: 'a', shot_no: 1, narration: 'n', visual: 'v', durationSec: 5, selected: true }
  assert.deepStrictEqual(shotsFingerprint([base]), JSON.stringify([['a', 'n', 'v', 5]]))
  assert.notDeepStrictEqual(shotsFingerprint([{ ...base, shotSize: 'wide' }]), shotsFingerprint([base]))
  assert.notDeepStrictEqual(shotsFingerprint([{ ...base, beatId: 'b1' }]), shotsFingerprint([base]))
})

test('接線守衛：產線 API 用 PATCH 打 director；導演台不得有寫入呼叫；選單來自列舉', () => {
  const api = readFileSync(new URL('../src/features/printfilm-studio/production/productionApi.ts', import.meta.url), 'utf8')
  assert.match(api, /send<UpdateShotDirectorResult>\('PATCH'/)
  assert.doesNotMatch(api, /post<UpdateShotDirectorResult>/)
  const fields = readFileSync(new URL('../src/features/director-console/ShotGrammarFields.tsx', import.meta.url), 'utf8')
  for (const name of ['SHOT_SIZES', 'CAMERA_ANGLES', 'CAMERA_MOVEMENTS']) assert.match(fields, new RegExp(`Object\\.entries\\(${name}\\)`))
  assert.match(fields, /disabled=\{!beatReady\}/)
  const panel = readFileSync(new URL('../src/features/printfilm-studio/production/ProductionPanel.tsx', import.meta.url), 'utf8')
  assert.match(panel, /fields\.beat_id = editGrammar\.beat_id/)
  const story = readFileSync(new URL('../src/features/director-console/StoryboardStagePanel.tsx', import.meta.url), 'utf8')
  assert.match(story, /<BeatTablePanel beats=\{beats\} shots=\{shots\} \/>/)
})
