import test from 'node:test'
import assert from 'node:assert/strict'
import { pollTaskBatches, canvasTaskStatus } from '../src/features/printfilm-studio/taskPolling.ts'

test('poll every distinct task, isolate errors and reject unrelated node matches', async () => {
  const ids = Array.from({length: 112}, (_, i) => 'task-' + i)
  const sizes = []
  const result = await pollTaskBatches([...ids, ids[0]], async batch => {
    sizes.push(batch.length)
    if (sizes.length === 2) throw new Error('offline')
    return { data: [...batch, 'old'].map(id => ({id, node_id: 'same'})) }
  }, () => true)
  assert.deepEqual(sizes, [50, 50, 12])
  assert.equal(result.size, 62)
  assert.ok(result.has('task-111'))
  assert.ok(!result.has('old'))
})

test('unmount stops subsequent queries', async () => {
  let calls = 0
  await pollTaskBatches(Array.from({length: 100}, (_, i) => String(i)),
    async () => { calls++; return {data: []} }, () => calls === 0)
  assert.equal(calls, 1)
})

for (const [status, expected] of Object.entries({failed:'failed',cancelled:'cancelled',succeeded:'completed',running:'queued',cancel_requested:'running'})) {
  test(status + ' with stale provider queue', () => {
    assert.equal(canvasTaskStatus({ status, generation_stage: 'queued' }), expected)
  })
}
