import assert from 'node:assert/strict'
import test from 'node:test'
import { createServer } from 'vite'

test('director engine selection uses the authenticated API and preserves default multipart routing', async (t) => {
  const server = await createServer({ configFile: false, server: { middlewareMode: true, hmr: false } })
  t.after(() => server.close())
  const tools = await server.ssrLoadModule('/src/api/tools.ts')
  const { buildRunPayload } = await server.ssrLoadModule('/src/lib/shotVideoDispatch.ts')
  const calls = []
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    calls.push({ path: new URL(url, 'http://test.invalid').pathname, ...init })
    if (calls.length === 1) return Response.json({
      selector_configured: true,
      engines: [{ id: 'motion_canvas', version: '3.17.2', available: true },
        { id: 'remotion', version: null, available: false }],
    })
    return Response.json({ kind: 'video', urls: [], status: 'queued', task_id: 'task-1' })
  })
  const savedStorage = Object.getOwnPropertyDescriptor(globalThis, 'localStorage')
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: { getItem: () => 'fixture-token' } })
  t.after(() => {
    if (savedStorage) Object.defineProperty(globalThis, 'localStorage', savedStorage)
    else delete globalThis.localStorage
  })
  const engines = await tools.listStudioEngines()
  assert.deepEqual(engines.map(({ id }) => id), ['motion_canvas'])
  assert.equal(calls[0].path, '/api/engine-selector/engines')
  assert.equal(calls[0].headers.get('Authorization'), 'Bearer fixture-token')
  const shot = { id: 1, shot_no: 1, duration: 5, video_prompt: 'scene', video_url: null }
  const options = { ratio: '16:9', resolution: '480p' }
  await tools.runStudioTool(buildRunPayload(shot, { ...options, engine: engines[0].id }))
  await tools.runStudioTool(buildRunPayload(shot, options))
  assert.equal(calls[1].path, '/api/tools/run')
  assert.equal(calls[1].method, 'POST')
  assert.equal(calls[1].body.get('engine'), 'motion_canvas')
  assert.equal(calls[2].body.has('engine'), false)
  for (const c of calls.slice(1)) {
    assert.equal(c.body.get('tool_id'), 't2v')
    assert.equal(c.body.get('model_id'), 'MiniMax-H3')
  }
})
