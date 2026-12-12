import test from 'node:test'
import assert from 'node:assert/strict'
import { api } from '../src/api/client.ts'

test('admin handles gateway errors, late 401s and empty success', async t => {
  const store = new Map([['admin_token', 'old']])
  globalThis.localStorage = {getItem: k => store.get(k) ?? null, removeItem: k => store.delete(k)}
  globalThis.window = {location: {pathname: '/engines', href: '/engines'}}
  t.after(() => { delete globalThis.window; delete globalThis.localStorage })
  let status = 502
  t.mock.method(globalThis, 'fetch', async () => new Response(status === 204 ? null : '<html>', {status}))
  await assert.rejects(api('/api/admin/engines/overview'), {status: 502, message: '请求失败 (502)'})
  status = 401
  const stale = api('/api/admin/engines/overview')
  store.set('admin_token', 'current')
  await assert.rejects(stale, {status: 401})
  assert.equal(store.get('admin_token'), 'current')
  assert.equal(window.location.href, '/engines')
  await assert.rejects(api('/api/auth/login'), {status: 401})
  assert.equal(store.get('admin_token'), 'current')
  await assert.rejects(api('/api/admin/engines/overview'), {status: 401})
  assert.equal(store.has('admin_token'), false)
  assert.equal(window.location.href, '/login')
  status = 204
  assert.equal(await api('/empty'), undefined)
  status = 200
  await assert.rejects(api('/invalid'), /JSON/)
})
