import assert from 'node:assert/strict'
import test from 'node:test'
import { PRODUCTION_TYPES, normalizeProductionType, productionParams, validateProjectCreate } from '../src/lib/projectCreateForm.ts'

const draft = (o = {}) => ({ title: 't', source: '雨夜里，一封没有署名的来信让她重新想起十年前的那场离别。', description: '', imageStyleId: '', episodeCount: '3', ...o })

test('production type defaults to drama and only short_drama writes params', () => {
  assert.deepEqual(PRODUCTION_TYPES.map((t) => t.value), ['drama', 'short_drama'])
  assert.equal(normalizeProductionType(undefined), 'drama')
  assert.equal(normalizeProductionType('bogus'), 'drama')
  assert.equal(productionParams('drama'), undefined)
  assert.deepEqual(productionParams('short_drama'), { production_type: 'short_drama' })
})

test('validateProjectCreate carries productionType for drama and resets for canvas', () => {
  assert.equal(validateProjectCreate(draft(), { kind: 'drama' }).values.productionType, 'drama')
  assert.equal(validateProjectCreate(draft({ productionType: 'short_drama' }), { kind: 'drama' }).values.productionType, 'short_drama')
  assert.equal(validateProjectCreate(draft({ productionType: 'short_drama' }), { kind: 'canvas' }).values.productionType, 'drama')
})
