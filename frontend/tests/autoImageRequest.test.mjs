import test from 'node:test'
import assert from 'node:assert/strict'
import { autoImageQuery } from '../src/features/printfilm-studio/autoImageRequest.ts'

test('local image recommendation uses generation defaults and distinguishes changed workloads', () => {
  const key = (res, ratio, count, refs) => autoImageQuery(res, ratio, count, refs, 0).toString()
  const base = key('2K', 'auto', '1', [])
  assert.equal(base, 'resolution=2K&ratio=2%3A3&count=1&reference=false')
  assert.equal(base, key('2K', '2:3', '1', []))
  for (const args of [['1K','auto','1',[]], ['2K','1:1','1',[]], ['2K','auto','2',[]], ['2K','auto','1',['image']]]) {
    assert.notEqual(key(...args), base)
  }
})

test('unsupported local image inputs cannot silently become a single image request', () => {
  for (const refs of [['image','image'], ['video'], ['audio']]) {
    assert.equal(autoImageQuery('2K', 'auto', '1', refs, 0), null)
  }
  assert.equal(autoImageQuery('2K', 'auto', '1', [], 1), null)
})
