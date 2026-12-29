import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { createServer } from 'vite'

async function loadModules(t) {
  const server = await createServer({ configFile: false, server: { middlewareMode: true, hmr: false } })
  t.after(() => server.close())
  const tools = await server.ssrLoadModule('/src/api/tools.ts')
  const dispatch = await server.ssrLoadModule('/src/lib/shotVideoDispatch.ts')
  return { tools, dispatch }
}

function mockToken(t) {
  const saved = Object.getOwnPropertyDescriptor(globalThis, 'localStorage')
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: { getItem: () => 'fixture-token' } })
  t.after(() => {
    if (saved) Object.defineProperty(globalThis, 'localStorage', saved)
    else delete globalThis.localStorage
  })
}

const shot = (no = 1) => ({ id: no * 10, shot_no: no, duration: 5, video_prompt: `scene ${no}`, video_url: null })

test('selected engine dispatches POST /api/engine-selector/render with {engine_id, input} and skips /api/tools/run', async (t) => {
  const { tools, dispatch } = await loadModules(t)
  mockToken(t)
  const calls = []
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    calls.push({ path: new URL(url, 'http://test.invalid').pathname, method: init?.method, body: init?.body, headers: init?.headers })
    return Response.json({
      ok: true, code: null, fallback: null,
      engine_id: 'motion_canvas', engine_version: '3.17.2',
      output_contract: { rendered_path: 'out/demo.mp4', codec: 'h264', width: 1280, height: 720, fps: 30, frame_count: 150, duration_sec: 5, sha256: 'a'.repeat(64) },
    })
  })
  let polled = 0
  const states = await dispatch.dispatchShotVideos([shot(1)], { ratio: '16:9', resolution: '480p', engine: 'motion_canvas' }, {
    run: tools.runStudioTool,
    poll: async () => { polled++; return { status: 'succeeded', urls: [] } },
    renderEngine: tools.renderWithStudioEngine,
    sleep: async () => {},
  })
  assert.equal(calls.length, 1)
  assert.equal(calls[0].path, '/api/engine-selector/render')
  assert.equal(calls[0].method, 'POST')
  assert.equal(calls[0].headers.get('Authorization'), 'Bearer fixture-token')
  const sent = JSON.parse(calls[0].body)
  assert.deepEqual(Object.keys(sent).sort(), ['engine_id', 'input'])
  assert.equal(sent.engine_id, 'motion_canvas')
  assert.equal(sent.input.shot_id, 10)
  assert.equal(sent.input.shot_no, 1)
  assert.equal(sent.input.prompt, 'scene 1')
  assert.equal(sent.input.duration_sec, 5)
  assert.equal(polled, 0)
  assert.equal(states[0].phase, 'succeeded')
  assert.equal(states[0].engineOutcome, 'succeeded')
  assert.equal(states[0].code, null)
  assert.equal(states[0].fallback, null)
  assert.equal(states[0].renderedPath, 'out/demo.mp4')
})

test('unselected engine preserves default /api/tools/run multipart t2v path without engine field', async (t) => {
  const { tools, dispatch } = await loadModules(t)
  mockToken(t)
  const calls = []
  t.mock.method(globalThis, 'fetch', async (url, init) => {
    calls.push({ path: new URL(url, 'http://test.invalid').pathname, method: init?.method, body: init?.body })
    return Response.json({ kind: 'video', urls: [], status: 'queued', task_id: 'task-t2v-1' })
  })
  const states = await dispatch.dispatchShotVideos([shot(1)], { ratio: '16:9', resolution: '480p' }, {
    run: tools.runStudioTool,
    poll: async () => ({ status: 'succeeded', urls: ['/static/t2v.mp4'] }),
    renderEngine: tools.renderWithStudioEngine,
    sleep: async () => {},
    pollMs: 1,
  })
  assert.equal(calls.length, 1)
  assert.equal(calls[0].path, '/api/tools/run')
  assert.equal(calls[0].body.get('tool_id'), 't2v')
  assert.equal(calls[0].body.has('engine'), false)
  assert.equal(states[0].phase, 'succeeded')
  assert.equal(states[0].url, '/static/t2v.mp4')
})

test('explicit three-state mapping: succeeded / degraded (with fallback) / error (no fallback) and network errors never swallowed', async (t) => {
  const { dispatch } = await loadModules(t)
  const responses = [
    { ok: true, code: null, fallback: null, engine_id: 'remotion', engine_version: '4.0.551', output_contract: { rendered_path: 'out/1.mp4', codec: 'h264', width: 1280, height: 720, fps: 30, frame_count: 90, duration_sec: 3, sha256: 'b'.repeat(64) } },
    { ok: false, code: 'ENGINE_UNAVAILABLE', fallback: 'motion_canvas' },
    { ok: false, code: 'INPUT_INVALID', fallback: null },
  ]
  let idx = 0
  const out = await dispatch.dispatchShotVideos([shot(1), shot(2), shot(3), shot(4)], { ratio: '16:9', resolution: '480p', engine: 'remotion' }, {
    run: async () => { throw new Error('must not call /api/tools/run') },
    poll: async () => { throw new Error('must not poll t2v') },
    renderEngine: async () => {
      if (idx < responses.length) return responses[idx++]
      throw new Error('HTTP 502 gateway failure')
    },
    sleep: async () => {},
  })
  assert.equal(out[0].phase, 'succeeded')
  assert.equal(out[0].engineOutcome, 'succeeded')
  assert.equal(out[1].phase, 'degraded')
  assert.equal(out[1].engineOutcome, 'degraded')
  assert.equal(out[1].code, 'ENGINE_UNAVAILABLE')
  assert.equal(out[1].fallback, 'motion_canvas')
  assert.ok(out[1].error?.includes('ENGINE_UNAVAILABLE'))
  assert.ok(out[1].error?.includes('motion_canvas'))
  assert.equal(out[2].phase, 'failed')
  assert.equal(out[2].engineOutcome, 'error')
  assert.equal(out[2].code, 'INPUT_INVALID')
  assert.equal(out[2].fallback, null)
  assert.ok(out[2].error?.includes('INPUT_INVALID'))
  assert.equal(out[3].phase, 'submit_failed')
  assert.equal(out[3].engineOutcome, 'error')
  assert.equal(out[3].code, 'ENGINE_UNAVAILABLE')
  assert.ok(out[3].error?.includes('502'))
})

test('selected engine without renderEngine dependency fails closed instead of falling back to /api/tools/run', async (t) => {
  const { dispatch } = await loadModules(t)
  let ranLegacy = 0
  const out = await dispatch.dispatchShotVideos([shot(1)], { ratio: '16:9', resolution: '480p', engine: 'remotion' }, {
    run: async () => { ranLegacy++; return { status: 'queued', urls: [], task_id: 'nope' } },
    poll: async () => ({ status: 'succeeded', urls: ['/nope.mp4'] }),
    sleep: async () => {},
  })
  assert.equal(ranLegacy, 0)
  assert.equal(out[0].phase, 'failed')
  assert.equal(out[0].engineOutcome, 'error')
  assert.equal(out[0].code, 'ENGINE_UNAVAILABLE')
})

test('StoryboardPage wires renderWithStudioEngine and renders explicit three-state outcome copy', () => {
  const src = readFileSync(new URL('../src/pages/studio/StoryboardPage.tsx', import.meta.url), 'utf8')
  assert.ok(src.includes('renderWithStudioEngine'))
  assert.ok(src.includes('degraded'))
  assert.ok(!src.includes('当前服务器仍使用默认视频路由'))
})
