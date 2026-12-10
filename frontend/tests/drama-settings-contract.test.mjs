import assert from 'node:assert/strict'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { createServer } from 'vite'
import { createDramaSettingsService } from '../src/features/drama-settings/service.ts'

test('local settings Adapter preserves upstream HTTP contracts and never generates on read/save', async () => {
  const server = await createServer({ configFile: false, root: fileURLToPath(new URL('..', import.meta.url)),
    server: { middlewareMode: true, hmr: false, ws: false, watch: null }, logLevel: 'error' })
  const previousFetch = globalThis.fetch
  const previousStorage = globalThis.localStorage
  globalThis.localStorage = { getItem: () => null }
  const calls = []
  const script = { id: 7, project_id: 12, summary: { seriesTitle: 'saved' }, params: {} }
  globalThis.fetch = async (url, init = {}) => {
    const path = new URL(url).pathname
    const method = init.method || 'GET'
    const body = init.body ? JSON.parse(init.body) : undefined
    calls.push({ path, method, body })
    if (path.endsWith('/agents/script_summary')) return Response.json({ queued: true, task_id: 99, script })
    return Response.json(path.includes('/scripts/') ? script : { id: 12, params: {} })
  }
  try {
    const { dramaApi } = await server.ssrLoadModule('/src/api/drama.ts')
    const service = createDramaSettingsService(dramaApi)
    assert.equal((await service.read(12)).script.summary.seriesTitle, 'saved')
    await service.save(12, { summary: { synopsis: 'manual' } })
    await service.save(12, { image_style_id: 'anime', source: 'manual source' })
    assert.deepEqual(calls, [
      { path: '/api/drama/scripts/12', method: 'GET', body: undefined },
      { path: '/api/drama/projects/12', method: 'GET', body: undefined },
      { path: '/api/drama/scripts/12', method: 'PATCH', body: { summary: { synopsis: 'manual' } } },
      { path: '/api/drama/scripts/12', method: 'PATCH', body: { image_style_id: 'anime', source: 'manual source' } },
    ])
    const result = await service.generateSummary(12)
    assert.equal(result.task_id, 99, 'the existing TaskRun response is preserved')
    assert.deepEqual(calls.at(-1), { path: '/api/drama/agents/script_summary', method: 'POST', body: { project_id: 12 } })
    let failures = 0
    globalThis.fetch = async () => { failures++; return Response.json({ detail: 'Provider 401' }, { status: 401 }) }
    await assert.rejects(service.generateSummary(12), /Provider 401/)
    assert.equal(failures, 1, 'no retry or provider fallback in the Adapter')
  } finally {
    globalThis.fetch = previousFetch
    if (previousStorage === undefined) delete globalThis.localStorage
    else globalThis.localStorage = previousStorage
    await server.close()
  }
})
