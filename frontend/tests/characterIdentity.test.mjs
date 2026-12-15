import assert from 'node:assert/strict'
import test from 'node:test'
import { bindCommand, bindingsAt, bindingStatus, identityLabel, latestBindings, lookLabel, referenceNotices, sheetPrompt, targetLabel, unbindCommand, validateSheet } from '../src/features/character-identity/identity.ts'
import { createIdentityCache } from '../src/features/character-identity/identityCache.ts'

const canvas = { kind: 'canvas', project_id: 1, node_id: 'n1', document_version: 3 }
const short = { kind: 'short', project_id: 9, shot_id: 5, shot_version: 2 }
const look = (n, status) => ({ look_revision: n, status, canonical_sheet: {}, appearance: '', style: '', costume: '' })
const state = {
  revision: 6, character_id: 'c', looks: { a: [look(1, 'LOCKED'), look(2, 'LOCKED')], b: [look(1, 'REVIEW_REQUIRED')] },
  locked_revisions: { a: 2, b: null },
  bindings: [
    { look_id: 'a', look_revision: 1, target: canvas, stale: true },
    { look_id: 'a', look_revision: 2, target: canvas, stale: false },
    { look_id: 'a', look_revision: 1, target: short, stale: true },
  ],
}

test('binding commands only send fields accepted by the KNIFE 02 contract', () => {
  assert.deepEqual(bindCommand(canvas), { action: 'bind_canvas', node_id: 'n1', document_version: 3 })
  assert.deepEqual(bindCommand(short), { action: 'bind_short', short_project_id: 9, shot_id: 5, shot_version: 2 })
})

test('labels keep looks independent and distinguish locked from pending revisions', () => {
  assert.equal(identityLabel(state), '造型 1 · R2 已锁定 / 造型 2 · R1 待确认')
  assert.equal(identityLabel({ revision: 0 }), '未定型')
  assert.equal(lookLabel(state, 'b'), '造型 2')
})

test('targets never match another project or kind, and saving the canvas never expires them', () => {
  assert.equal(bindingsAt(state, canvas)[0].look_revision, 2)
  assert.equal(bindingsAt(state, canvas).length, 1)
  assert.equal(bindingsAt(state, { ...canvas, document_version: 4 })[0].stale, false)
  assert.equal(bindingsAt(state, { ...short, shot_version: 9 })[0].look_revision, 1)
  assert.deepEqual(bindingsAt(state, { ...canvas, project_id: 2 }), [])
  assert.deepEqual(bindingsAt(state, { ...short, shot_id: 6 }), [])
})

test('a replaced look revision lists every affected canvas and short reference', () => {
  assert.deepEqual(latestBindings(state, 'a').map(b => b.target.kind + b.look_revision), ['canvas2', 'short1'])
  assert.deepEqual(latestBindings(state, 'b'), [])
  assert.equal(bindingStatus(state, state.bindings[2]).tone, 'outdated')
  assert.equal(bindingStatus(state, state.bindings[1]).tone, 'locked')
  assert.equal(bindingStatus(state, { look_id: 'a', look_revision: 2, stale: true }).tone, 'review')
})

test('drama fragments bind and release without leaving the old look behind', () => {
  const drama = { kind: 'drama', project_id: 1, episode_id: 3, fragment_id: 5 }
  assert.deepEqual(bindCommand(drama), { action: 'bind_drama', episode_id: 3, fragment_id: 5 })
  assert.deepEqual(unbindCommand(drama), { action: 'unbind', kind: 'drama', fragment_id: 5 })
  assert.deepEqual(unbindCommand(canvas), { action: 'unbind', kind: 'canvas', node_id: 'n1' })
  assert.deepEqual(unbindCommand(short), { action: 'unbind', kind: 'short', short_project_id: 9, shot_id: 5 })
  assert.equal(targetLabel(drama), '漫剧分集 #3 分镜 #5')
  const row = { look_id: 'a', look_revision: 2, target: drama, stale: false }
  const on = { ...state, bindings: [row] }
  assert.equal(bindingsAt(on, drama).length, 1)
  const off = { ...state, bindings: [row, { ...row, stale: true, unbound_at: 'now', stale_reason: 'unbound' }] }
  assert.deepEqual([bindingsAt(off, drama), latestBindings(off, 'a')], [[], []])
  assert.equal(bindingStatus(state, { ...row, stale: true, stale_reason: 'target_missing' }).text, '目标已不存在')
})

test('models that cannot take the sheet are named instead of silently accepted', () => {
  const models = [['a', 'supported'], ['b', 'unsupported'], ['c', 'unverified']].map(([id, status]) => ({ id, label: id, character_reference: { status, reason: 'r' } }))
  assert.deepEqual(referenceNotices(models, ['a', undefined, 'missing']), [])
  assert.deepEqual(referenceNotices(models, ['b', 'b', 'c']).map(item => item.blocked), [true, false])
})

test('prompt asks for one uncropped sheet and validation matches the server limits', () => {
  assert.match(sheetPrompt('A', '', '', ''), /仅输出一张横向三栏/)
  validateSheet('image/png', 100, 90, 40)
  for (const bad of [['image/gif', 1, 90, 40], ['image/png', 0, 90, 40], ['image/png', 20 * 1024 * 1024 + 1, 90, 40], ['image/png', 1, 40, 90], ['image/png', 1, 40, 40], ['image/png', 1, 9000, 8000]])
    assert.throws(() => validateSheet(...bad))
})

test('cache limits concurrency, isolates roles and merges duplicate reads', async () => {
  let running = 0, peak = 0, calls = 0
  const cache = createIdentityCache({ owner: () => 'u', limit: 2, load: async id => {
    calls++; running++; peak = Math.max(peak, running)
    await new Promise(resolve => setTimeout(resolve, 2)); running--
    return { revision: id }
  } })
  await Promise.all([1, 2, 3, 4, 5, 5].map(id => cache.refresh(id)))
  assert.equal(peak, 2); assert.equal(calls, 5)
  assert.equal(cache.get(3).state.revision, 3)
})

test('late reads cannot roll back a published revision, and failures keep the last state', async () => {
  let reply
  const cache = createIdentityCache({ owner: () => 'u', load: () => new Promise((resolve, reject) => { reply = { resolve, reject } }) })
  const late = cache.refresh(1)
  await Promise.resolve(); cache.publish(1, { revision: 5 }); reply.resolve({ revision: 4 }); await late
  assert.equal(cache.get(1).state.revision, 5)
  const failed = cache.refresh(1)
  await Promise.resolve(); reply.reject(Object.assign(new Error('拒绝'), { status: 404 })); await failed
  assert.deepEqual([cache.get(1).state.revision, cache.get(1).status], [5, 404])
})

test('switching accounts drops cached and in-flight identities', async () => {
  let user = 'a', resolve
  const cache = createIdentityCache({ owner: () => user, load: () => new Promise(done => { resolve = done }) })
  cache.publish(2, { revision: 1 })
  const pending = cache.refresh(1)
  await Promise.resolve(); user = 'b'; resolve({ revision: 1 }); await pending
  assert.equal(cache.get(1), undefined); assert.equal(cache.get(2), undefined)
})
