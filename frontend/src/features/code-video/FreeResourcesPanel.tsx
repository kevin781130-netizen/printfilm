import { useEffect, useState } from 'react'
import { API_BASE } from '../../api/client'
import { attributionLines, resourceRows } from '../../lib/freeResources'
import type { FreeResourceRow } from '../../lib/freeResources'

type Registry = { sources?: Array<Record<string, unknown>>; attributionTemplates?: Array<Record<string, unknown>> } | null

export default function FreeResourcesPanel() {
  const [open, setOpen] = useState(false)
  const [rows, setRows] = useState<FreeResourceRow[]>([])
  const [attr, setAttr] = useState<string[]>([])
  const [state, setState] = useState<'idle' | 'loading' | 'ready' | 'error'>('idle')

  useEffect(() => {
    if (!open || state !== 'idle') return
    setState('loading')
    fetch(API_BASE + '/free-resources/registry')
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(String(r.status)))))
      .then((data: Registry) => {
        setRows(resourceRows(data))
        setAttr(attributionLines(data))
        setState('ready')
      })
      .catch(() => setState('error'))
  }, [open, state])

  return (
    <details onToggle={(event) => setOpen((event.target as HTMLDetailsElement).open)} style={{ marginTop: 16 }}>
      <summary style={{ cursor: 'pointer' }}>Free commercial-use resources (TVCN free-video-resources)</summary>
      {state === 'loading' && <p>Loading…</p>}
      {state === 'error' && <p role="alert">Resource registry unavailable. Build it first: tools/freevr_build_registry.mjs.</p>}
      {state === 'ready' && (
        <>
          <table>
            <thead><tr><th>Source</th><th>Category</th><th>License</th></tr></thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.id}>
                  <td><a href={r.sourceUrl} target="_blank" rel="noreferrer">{r.title}</a></td>
                  <td>{r.category}</td>
                  <td>{r.licenseLevel} · {r.licenseName}{r.attribution === 'required' ? ' (attribution required)' : ''}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <h4>Attribution templates</h4>
          <ul>{attr.map((a) => <li key={a}>{a}</li>)}</ul>
        </>
      )}
    </details>
  )
}