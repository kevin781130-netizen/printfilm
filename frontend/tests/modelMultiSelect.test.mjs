// 模型複選：主模型（後端單值）＋額外模型（前端保存），一個能力可同時勾選多個。
import assert from 'node:assert/strict'
import test from 'node:test'
import { fileURLToPath } from 'node:url'
import { MODEL_CAPABILITIES, effectiveSelections, parseModelOverview, selectModel, toggleExtraModel } from '../src/lib/modelOptions.ts'

const cap = (extra = {}) => ({
  capability: 'image', selected: null,
  options: [{ id: 'a', name: 'A', available: true, note: '' }, { id: 'b', name: 'B', available: true, note: '' },
    { id: 'c', name: 'C', available: true, note: '' }, { id: 'x', name: 'X', available: false, note: 'off' }], ...extra,
})
const raw = (over = {}) => ({
  revision: 2,
  capabilities: MODEL_CAPABILITIES.map((m) => ({ ...cap(), capability: m.key, ...(m.key === 'image' ? over : {}) })),
})
const image = (ov) => ov.capabilities.find((c) => c.capability === 'image')

test('parse accepts selected as a list or selected_ids and exposes primary + ids', () => {
  const a = image(parseModelOverview(raw({ selected: ['b', 'a'] })))
  assert.equal(a.selected, 'b'); assert.deepEqual(a.selectedIds, ['b', 'a'])
  const b = image(parseModelOverview(raw({ selected: 'a', selected_ids: ['a', 'c'] })))
  assert.equal(b.selected, 'a'); assert.deepEqual(b.selectedIds, ['a', 'c'])
  const c = image(parseModelOverview(raw({ selected: 'a' })))
  assert.deepEqual(c.selectedIds, ['a'])
  assert.deepEqual(image(parseModelOverview(raw())).selectedIds, [])
  assert.equal(parseModelOverview(raw({ selected: ['a', 5] })), null)
})

test('toggleExtraModel adds/removes extras, keeps primary first, rejects unknown/unavailable/primary', () => {
  const base = parseModelOverview(raw({ selected: 'a' }))
  const on = toggleExtraModel(base, 'image', 'b')
  assert.equal(on.ok, true); assert.deepEqual(image(on.overview).selectedIds, ['a', 'b'])
  const more = toggleExtraModel(on.overview, 'image', 'c')
  assert.deepEqual(image(more.overview).selectedIds, ['a', 'b', 'c'])
  const off = toggleExtraModel(more.overview, 'image', 'b')
  assert.deepEqual(image(off.overview).selectedIds, ['a', 'c'])
  assert.deepEqual(toggleExtraModel(base, 'image', 'x'), { ok: false, code: 'OPTION_UNAVAILABLE' })
  assert.deepEqual(toggleExtraModel(base, 'image', 'nope'), { ok: false, code: 'UNKNOWN_OPTION' })
  assert.deepEqual(toggleExtraModel(base, 'sapi', 'b'), { ok: false, code: 'UNKNOWN_CAPABILITY' })
  assert.deepEqual(toggleExtraModel(base, 'image', 'a'), { ok: false, code: 'IS_PRIMARY' })
  assert.deepEqual(image(base).selectedIds, ['a'])
})

test('changing the primary keeps extras and never duplicates the new primary', () => {
  const base = parseModelOverview(raw({ selected: ['a', 'b', 'c'] }))
  const r = selectModel(base, 'image', 'b')
  assert.equal(image(r.overview).selected, 'b'); assert.deepEqual(image(r.overview).selectedIds, ['b', 'a', 'c'])
})

test('effectiveSelections lists all chosen ids, or the default first available option', () => {
  assert.deepEqual(effectiveSelections(image(parseModelOverview(raw({ selected: ['a', 'c'] })))), { ids: ['a', 'c'], isDefault: false })
  assert.deepEqual(effectiveSelections(image(parseModelOverview(raw()))), { ids: ['a'], isDefault: true })
})

test('saveModelSelection sends only the primary (backend is single-valued) and keeps extras locally', async () => {
  const store = new Map()
  globalThis.localStorage = { getItem: (k) => store.get(k) ?? null, setItem: (k, v) => store.set(k, v), removeItem: (k) => store.delete(k) }
  const realFetch = globalThis.fetch
  const bodies = []
  globalThis.fetch = async (url, init) => {
    const method = (init?.method ?? 'GET').toUpperCase()
    if (method === 'PUT') { bodies.push(JSON.parse(init.body)); return new Response(JSON.stringify(raw({ selected: 'a' })), { status: 200, headers: { 'Content-Type': 'application/json' } }) }
    return new Response(JSON.stringify(raw({ selected: 'a' })), { status: 200, headers: { 'Content-Type': 'application/json' } })
  }
  const { createServer } = await import('vite')
  const server = await createServer({ configFile: false, root: fileURLToPath(new URL('..', import.meta.url)),
    cacheDir: '.tmp/vite-model-multi-api', server: { middlewareMode: true, hmr: false, ws: false, watch: null } })
  try {
    const { saveModelSelection, fetchModelOptions } = await server.ssrLoadModule('/src/api/modelOptions.ts')
    const saved = await saveModelSelection(7, 'image', ['a', 'b', 'c'], 2)
    assert.deepEqual(bodies[0], { selection: { image: 'a' }, expected_revision: 2 })
    assert.deepEqual(image(saved).selectedIds, ['a', 'b', 'c'])
    assert.deepEqual(image(await fetchModelOptions(7)).selectedIds, ['a', 'b', 'c']) // 重新載入仍在
    store.set('pf-model-multi:7', JSON.stringify({ image: ['b', 'a'] })) // 主模型已和後端不同 → 忽略舊的額外選擇
    assert.deepEqual(image(await fetchModelOptions(7)).selectedIds, ['a'])
    await saveModelSelection(7, 'image', 'b', 3) // 單值字串仍可用
    assert.deepEqual(bodies[1], { selection: { image: 'b' }, expected_revision: 3 })
  } finally { globalThis.fetch = realFetch; delete globalThis.localStorage; await server.close() }
})

test('ModelSettingsPanel renders a checkbox for every other available model', async () => {
  const { createServer } = await import('vite')
  const react = (await import('@vitejs/plugin-react')).default
  const { createElement } = await import('react')
  const { renderToStaticMarkup } = await import('react-dom/server')
  const server = await createServer({ configFile: false, root: fileURLToPath(new URL('..', import.meta.url)), plugins: [react()],
    cacheDir: '.tmp/vite-model-multi-tests', server: { middlewareMode: true, hmr: false, ws: false, watch: null } })
  try {
    const { default: Panel } = await server.ssrLoadModule('/src/features/director-console/ModelSettingsPanel.tsx')
    const html = renderToStaticMarkup(createElement(Panel, { overview: parseModelOverview(raw({ selected: ['a', 'b'] })), status: 'ready', error: null, onSelect() {}, onToggleExtra() {} }))
    const boxes = [...html.matchAll(/<input[^>]*data-capability-extra="image"[^>]*>/g)].map((m) => m[0])
    assert.equal(boxes.length, 2) // 可用且非主模型：b、c（x 不可用、a 是主模型）
    assert.equal(boxes.filter((b) => /checked/.test(b)).length, 1)
  } finally { await server.close() }
})
