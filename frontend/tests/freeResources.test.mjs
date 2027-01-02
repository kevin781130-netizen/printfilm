import assert from 'node:assert/strict'
import { test } from 'node:test'
import { resourceRows, attributionLines } from '../src/lib/freeResources.ts'

const registry = {
  sources: [
    { id: 'bensound', title: 'Bensound', category: 'music', licenseLevel: 'B', licenseName: 'Bensound Free License', sourceUrl: 'https://bensound.com/', attribution: 'required' },
    { id: 'freepd', title: 'FreePD', category: 'music', licenseLevel: 'A', licenseName: 'CC0 1.0', sourceUrl: 'https://freepd.com/', attribution: 'none' },
    { id: 'pixabay-music', title: 'Pixabay Music', category: 'music', licenseLevel: 'A', licenseName: 'Pixabay Content License', sourceUrl: 'https://pixabay.com/music/', attribution: 'none' },
    { id: 'rare-c', title: 'C tier', category: 'sfx', licenseLevel: 'C', licenseName: 'CC series', sourceUrl: 'https://x/', attribution: 'conditional' },
  ],
  attributionTemplates: [
    { license: 'CC0 1.0', template: 'Public domain (CC0).' },
    { license: 'CC BY 4.0', template: 'TASL: Title - Author - Source - License.' },
  ],
}

test('resourceRows keeps A/B only, sorted A first then id', () => {
  const rows = resourceRows(registry)
  assert.deepEqual(rows.map((r) => r.id), ['freepd', 'pixabay-music', 'bensound'])
  assert.equal(rows[0].attribution, 'none')
  assert.equal(rows[2].attribution, 'required')
})

test('resourceRows tolerates null/empty registry', () => {
  assert.deepEqual(resourceRows(null), [])
  assert.deepEqual(resourceRows(undefined), [])
  assert.deepEqual(resourceRows({}), [])
})

test('attributionLines formats license and template', () => {
  assert.deepEqual(attributionLines(registry), [
    'CC0 1.0: Public domain (CC0).',
    'CC BY 4.0: TASL: Title - Author - Source - License.',
  ])
  assert.deepEqual(attributionLines(null), [])
})
