import { useState } from 'react'
import { Users, X } from 'lucide-react'
import { deleteActor, listActors } from '../../api/directorAbsorb'
import type { Actor } from '../../lib/directorV12'

/** W4184：跨專案演員庫（預設收合）：展開才讀清單，點選帶入角色槽 1/2/3，× 刪除。 */
export default function ActorLibrary({ onUse }: { onUse: (a: Actor, slot: number) => void }) {
  const [actors, setActors] = useState<Actor[] | null>(null)
  const [slots, setSlots] = useState<Record<string, number>>({})
  const [note, setNote] = useState<{ text: string; error: boolean } | null>(null)
  const load = () => {
    setNote(null)
    listActors().then(setActors).catch(() => { setActors([]); setNote({ text: '讀取演員庫失敗，請確認後端已啟動。', error: true }) })
  }
  const remove = (a: Actor) => {
    deleteActor(a.id).then(() => setActors((cur) => (cur ?? []).filter((x) => x.id !== a.id))).catch(() => setNote({ text: `刪除「${a.name}」失敗，請稍後再試。`, error: true }))
  }
  return (
    <details className="dc-chargen dc-actor-lib" data-testid="actor-lib" onToggle={(e) => { if ((e.currentTarget as HTMLDetailsElement).open) load() }}>
      <summary><Users size={14} aria-hidden /> 從演員庫帶入</summary>
      <div className="dc-chargen-body">
        {actors === null ? <small className="dc-note">讀取中…</small> : actors.length === 0 ? <small className="dc-note">演員庫還是空的：在角色卡按「存進演員庫」即可跨專案重用。</small> : (
          <ul className="dc-actor-list">
            {actors.map((a) => (
              <li key={a.id} data-testid="actor-row">
                <img src={a.head_url} alt={a.name} />
                <span className="dc-actor-meta"><strong>{a.name}</strong>{a.voice && <small>{a.voice}</small>}</span>
                <select data-testid="actor-slot" aria-label={`${a.name} 帶入到`} value={slots[a.id] ?? 1} onChange={(e) => setSlots((cur) => ({ ...cur, [a.id]: Number(e.target.value) }))}>
                  {[1, 2, 3].map((n) => <option key={n} value={n}>角色 {n}</option>)}
                </select>
                <button type="button" className="dc-chip" data-testid="actor-use" onClick={() => { onUse(a, slots[a.id] ?? 1); setNote({ text: `已把「${a.name}」帶入角色 ${slots[a.id] ?? 1}。`, error: false }) }}>帶入</button>
                <button type="button" className="dc-tile-x is-inline" data-testid="actor-del" aria-label={`從演員庫刪除 ${a.name}`} onClick={() => remove(a)}><X size={12} aria-hidden /></button>
              </li>
            ))}
          </ul>
        )}
        {note && <small className={note.error ? 'dc-note is-error' : 'dc-note'} role="status">{note.text}</small>}
      </div>
    </details>
  )
}
