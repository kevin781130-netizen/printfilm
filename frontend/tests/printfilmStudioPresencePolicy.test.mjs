import test from 'node:test'
import assert from 'node:assert/strict'
import { fileURLToPath } from 'node:url'
import { createServer } from 'vite'
import react from '@vitejs/plugin-react'
import { JSDOM } from 'jsdom'
import { act, createElement } from 'react'
import { createRoot } from 'react-dom/client'

test('retired presence creates zero sockets through mount, refresh and unmount', async () => {
  const dom = new JSDOM('<div id="root"></div>', { url: 'http://localhost' }), old = new Map()
  for (const [key, value] of Object.entries({ window: dom.window, document: dom.window.document,
    localStorage: dom.window.localStorage, IS_REACT_ACT_ENVIRONMENT: true,
    WebSocket: class { constructor() { throw new Error('Disabled presence opened a socket') } } })) {
    old.set(key, Object.getOwnPropertyDescriptor(globalThis, key))
    Object.defineProperty(globalThis, key, { configurable: true, writable: true, value })
  }
  localStorage.setItem('token', 'fake.unit.token')
  const server = await createServer({ configFile: false, plugins: [react()], root: fileURLToPath(new URL('..', import.meta.url)),
    server: { middlewareMode: true, hmr: false, ws: false, watch: null }, logLevel: 'error' })
  let root
  try {
    const { useCanvasPresence } = await server.ssrLoadModule('/src/features/printfilm-studio/collaboration.ts')
    let presence
    function Host({ epoch }) { presence = useCanvasPresence(593, true, epoch); return null }
    root = createRoot(document.querySelector('#root'))
    for (let epoch = 0; epoch < 3; epoch++) await act(async () => root.render(createElement(Host, { epoch })))
    assert.equal(presence.store.getSnapshot().status, 'disabled')
    presence.update({ cursor: { x: 0, y: 0 } })
    await act(async () => root.unmount()); root = null
    assert.deepEqual(presence.store.getSnapshot().peers, [])
  } finally {
    if (root) await act(async () => root.unmount())
    await server.close(); dom.window.close()
    for (const [key, descriptor] of old) {
      if (descriptor) Object.defineProperty(globalThis, key, descriptor)
      else delete globalThis[key]
    }
  }
})

test('standalone presence uses bounded backoff and Redis 1013 stops immediately', async () => {
  const server = await createServer({ configFile: false, root: fileURLToPath(new URL('..', import.meta.url)),
    server: { middlewareMode: true, hmr: false, ws: false, watch: null }, logLevel: 'error' })
  const oldTimeout = globalThis.setTimeout, pending = [], sockets = [], statuses = []
  let connection
  try {
    const { connectPresence } = await server.ssrLoadModule('/src/features/printfilm-studio/collaboration.ts')
    globalThis.setTimeout = (fn, ms) => { pending.push({ fn, ms }); return 0 }
    class Socket { constructor() { sockets.push(this) } close() {} }
    connection = connectPresence('ws://localhost/presence', 'unit-token', () => {}, s => statuses.push(s), Socket)
    for (let index = 0; index < 6; index++) {
      sockets.at(-1).onclose({ code: 1006 })
      if (pending.length) pending.shift().fn()
    }
    assert.equal(sockets.length, 6, 'one initial attempt and five retries')
    assert.equal(statuses.at(-1), 'stopped')
    assert.equal(pending.length, 0)
    connection.close()
    connection = connectPresence('ws://localhost/presence', 'unit-token', () => {}, s => statuses.push(s), Socket)
    sockets.at(-1).onclose({ code: 1013 })
    assert.equal(statuses.at(-1), 'stopped')
    assert.equal(pending.length, 0)
    connection.close()
    assert.equal(sockets.at(-1).onmessage, null)
  } finally { globalThis.setTimeout = oldTimeout; connection?.close(); await server.close() }
})
