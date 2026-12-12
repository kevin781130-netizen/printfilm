import test from 'node:test'
import assert from 'node:assert/strict'
import { JSDOM } from 'jsdom'
import { createServer } from 'vite'
import react from '@vitejs/plugin-react'

test('model center loads passive status and probes only on click', async t => {
  const dom = new JSDOM('<div id="root"></div>', {url: 'http://localhost/'})
  const previous = new Map()
  for (const key of ['window','document','localStorage','HTMLElement','HTMLDialogElement','Node','IS_REACT_ACT_ENVIRONMENT']) {
    previous.set(key, Object.getOwnPropertyDescriptor(globalThis, key))
    Object.defineProperty(globalThis, key, {configurable:true, value:key === 'IS_REACT_ACT_ENVIRONMENT' ? true : dom.window[key]})
  }
  HTMLDialogElement.prototype.showModal = function () { this.open = true }
  HTMLDialogElement.prototype.close = function () { this.open = false }
  const calls = []
  t.mock.method(globalThis, 'fetch', async url => {
    const path = new URL(url, window.location.href)
    calls.push(path.pathname + path.search)
    if (path.pathname.endsWith('/model-library')) return Response.json({models:[], loras:[], root_errors:[], discovery_enabled:true, schema_version:1, runtime_note:''})
    return Response.json({
      gpu:{active_lease_count:1,manual_recovery_required_count:0}, engine_hooks:{},
      local_providers:[{channel_id:'local-comfyui-video',name:'Comfy Video',protocol:'comfyui',enabled:true,
        models:[{model_id:'demo',readiness:path.search ? 'READY' : 'NOT_PROBED'}]}],
    })
  })
  const server = await createServer({configFile:false, plugins:[react()], cacheDir:'.tmp/vite-runtime-test',
    optimizeDeps:{noDiscovery:true,include:[]}, server:{middlewareMode:true, hmr:false, ws:false, watch:null}})
  const {act,createElement} = await import('react')
  const {createRoot} = await import('react-dom/client')
  const root = createRoot(document.getElementById('root'))
  try {
    const {ModelLibraryPanel} = await server.ssrLoadModule('/src/features/printfilm-studio/WorkspacePanels.tsx')
    // The surrounding canvas also listens for Escape before the modal mounts.
    window.addEventListener('keydown', e => {
      if (e.target === document.body && e.key === 'Escape') e.preventDefault()
    })
    let closes = 0
    await act(async () => root.render(createElement(ModelLibraryPanel,{onClose:()=>{ closes++ }})))
    assert.ok(calls.includes('/api/printfilm-studio/model-library'))
    assert.ok(calls.includes('/api/capabilities/runtime-status'))
    assert.ok(!calls.some(url => url.includes('probe=true')))
    const panel = document.querySelector('.pf-runtime-status')
    assert.match(panel.textContent,/NOT_PROBED/)
    await act(async () => panel.querySelector('button').click())
    assert.equal(calls.at(-1),'/api/capabilities/runtime-status?probe=true')
    assert.match(panel.textContent,/demo: .*READY/)
    const escape = () => new window.KeyboardEvent('keydown', {key:'Escape', bubbles:true, cancelable:true})
    const handled = escape()
    handled.preventDefault()
    panel.dispatchEvent(handled)
    assert.equal(closes, 0)
    document.body.dispatchEvent(escape())
    assert.equal(closes, 1)
  } finally {
    await act(async () => root.unmount())
    await server.close()
    dom.window.close()
    for (const [key,value] of previous) {
      if (value) Object.defineProperty(globalThis,key,value)
      else delete globalThis[key]
    }
  }
})
