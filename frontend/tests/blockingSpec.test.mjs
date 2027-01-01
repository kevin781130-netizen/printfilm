import assert from 'node:assert/strict'
import test from 'node:test'
import { readFileSync } from 'node:fs'
import { buildDefaultBlockingSpec, blockingDurationSec, specsEqual, parseBlockingMeta } from '../src/lib/blockingSpec.ts'
import { parseDirectorScript } from '../src/lib/directorConsole.ts'

const shots = (txt = '# 開場\n賽車駛過舊街') => parseDirectorScript(txt)

test('default spec satisfies backend contract bounds', () => {
  const spec = buildDefaultBlockingSpec(shots())
  assert.deepStrictEqual(spec.fps, 24)
  const total = Math.round(spec.duration_sec * 24)
  for (const c of spec.characters) {
    assert.ok(c.path.every((k) => k.frame >= 0 && k.frame <= total - 1))
    assert.ok(c.path.at(-1).frame > c.path[0].frame, 'must have motion for FROZEN_PREVIEW gate')
    assert.match(c.color, /^#[0-9a-f]{6}$/)
  }
  assert.ok(spec.camera.path.at(-1).position[1] !== spec.camera.path[0].position[1])
})

test('default spec includes scene geometry (W4280 scene sculpting)', () => {
  const spec = buildDefaultBlockingSpec(shots())
  const props = spec.props
  assert.ok(Array.isArray(props) && props.length >= 3, 'at least ground-level scene props')
  const walls = props.filter((p) => Array.isArray(p.size_m) && p.size_m.length === 3)
  assert.ok(walls.length >= 2, 'at least two rectangular-box walls')
  assert.ok(walls.some((p) => p.name === 'wall_left') && walls.some((p) => p.name === 'wall_back'))
  for (const p of walls) {
    assert.ok(p.size_m.every((v) => typeof v === 'number' && v > 0))
    assert.ok(typeof p.z0 === 'number')
  }
})

test('duration is clamped to [1,12] and follows only selected shots', () => {
  const s = shots('# 一\na\n# 二\nb')
  assert.deepStrictEqual(blockingDurationSec([]), 1)
  const long = s.map((x) => ({ ...x, durationSec: 100 }))
  assert.deepStrictEqual(blockingDurationSec(long), 12)
  const off = s.map((x, i) => ({ ...x, selected: i === 0, durationSec: 3 }))
  assert.deepStrictEqual(blockingDurationSec(off), 3)
})

test('editing shot duration makes a preview spec stale (specsEqual false)', () => {
  const s = shots()
  const prev = buildDefaultBlockingSpec(s)
  assert.deepStrictEqual(specsEqual(prev, buildDefaultBlockingSpec(s)), true)
  const edited = s.map((x, i) => (i === 0 ? { ...x, durationSec: x.durationSec + 1 } : x))
  assert.deepStrictEqual(specsEqual(prev, buildDefaultBlockingSpec(edited)), false)
})

test('specsEqual: numeric tolerance, key sets and array lengths are strict', () => {
  assert.deepStrictEqual(specsEqual({ a: [1, 2.0] }, { a: [1, 2] }), true)
  assert.deepStrictEqual(specsEqual({ a: 1 }, { a: 1, b: 2 }), false)
  assert.deepStrictEqual(specsEqual([1, 2], [1, 2, 3]), false)
  assert.deepStrictEqual(specsEqual({ a: 1 }, { a: 1.001 }), false)
  assert.deepStrictEqual(specsEqual('x', 1), false)
  assert.deepStrictEqual(specsEqual([], {}), false)
})

test('parseBlockingMeta rejects malformed responses', () => {
  const ok = { job_id: 'a'.repeat(32), frame_count: 24, duration_sec: 1, spec: {} }
  assert.ok(parseBlockingMeta(ok))
  for (const bad of [null, 5, { ...ok, job_id: '../x' }, { ...ok, spec: [] }, { ...ok, frame_count: '1' }, { ...ok, job_id: 'A'.repeat(32) }]) {
    assert.deepStrictEqual(parseBlockingMeta(bad), null)
  }
})

test('page wiring: preview must be current to enable gate; batch stays non-dispatching; skip kept', () => {
  const page = readFileSync(new URL('../src/features/director-console/DirectorConsolePage.tsx', import.meta.url), 'utf8')
  assert.match(page, /whiteboxHasPreview:\s*blockCurrent/)
  assert.match(page, /blockPreview\.projectId === projectId && blockPreview\.version === blockVersion/)
  assert.match(page, /if \(!blockCurrent\) return/)
  assert.match(page, /mode: 'skipped'/)
  assert.match(page, /blockGuard\.current\.isCurrent\(token, projectIdRef\.current\)/)
  const batch = readFileSync(new URL('../src/features/director-console/BatchGeneratePanel.tsx', import.meta.url), 'utf8')
  assert.doesNotMatch(batch, /fetch\(|method:\s*'(POST|PUT|PATCH)'/)
})

test('api client targets owner-scoped project routes and handles 404 as no preview', () => {
  const api = readFileSync(new URL('../src/api/blocking.ts', import.meta.url), 'utf8')
  assert.match(api, /\/api\/projects\/\$\{encodeURIComponent\(String\(projectId\)\)\}\/blocking/)
  assert.match(api, /status === 404\) return null/)
  assert.match(api, /method: 'POST'/)
})
