import assert from 'node:assert/strict'
import { test } from 'node:test'
import { resolveConfig } from 'vite'

test('production preview forwards same-origin API, session and static requests', async () => {
  const config = await resolveConfig({}, 'serve', 'production', 'production', true)
  assert.equal(config.env.VITE_API_BASE, '')
  for (const route of ['/api', '/static']) {
    assert.equal(config.preview.proxy[route].target, 'http://127.0.0.1:8000')
    assert.equal(config.server.proxy[route].target, config.preview.proxy[route].target)
  }
})
