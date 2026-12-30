import { Plus, X } from 'lucide-react'
import { MAX_CAST, type CastSlot } from '../../lib/castSlots'

type Props = {
  cast: CastSlot[]
  onToggle: (id: string, enabled: boolean) => void
  onField: (id: string, patch: { head?: string; sheet?: string }) => void
  onAdd: () => void
  onRemove: (id: string) => void
}

function Slot({ label, url, onUrl }: { label: string; url: string; onUrl: (v: string) => void }) {
  return (
    <div className="dc-cast-slot">
      {url ? <img src={url} alt={label} /> : <input aria-label={`${label}網址`} placeholder="貼 /static/ 網址" onBlur={(e) => { if (e.target.value.trim()) onUrl(e.target.value.trim()) }} onKeyDown={(e) => { if (e.key === 'Enter') onUrl((e.target as HTMLInputElement).value.trim()) }} />}
      <span>{label}</span>
      {url && <button type="button" className="dc-tile-x" aria-label={`清除${label}`} onClick={() => onUrl('')}><X size={11} aria-hidden /></button>}
    </div>
  )
}

/** 最多 3 位角色：每位「頭肩鎖臉＋全身三視圖」2 張縮圖，可勾選是否參與一鍵貼合。 */
export default function CastRow({ cast, onToggle, onField, onAdd, onRemove }: Props) {
  return (
    <div className="dc-cast-row" data-testid="cast-row">
      {cast.map((c) => (
        <div key={c.id} className={c.enabled ? 'dc-cast-card' : 'dc-cast-card is-off'} data-testid="cast-card">
          <label className="dc-cast-name">
            <input type="checkbox" checked={c.enabled} onChange={(e) => onToggle(c.id, e.target.checked)} aria-label={`啟用 ${c.name}`} />
            <strong>{c.name}</strong>
            {c.id !== 'cast-1' && <button type="button" className="dc-tile-x is-inline" aria-label={`移除 ${c.name}`} onClick={(e) => { e.preventDefault(); onRemove(c.id) }}><X size={12} aria-hidden /></button>}
          </label>
          <div className="dc-cast-slots">
            <Slot label="頭肩" url={c.head} onUrl={(v) => onField(c.id, { head: v })} />
            <Slot label="三視圖" url={c.sheet} onUrl={(v) => onField(c.id, { sheet: v })} />
          </div>
        </div>
      ))}
      {cast.length < MAX_CAST && (
        <button type="button" className="dc-cast-add" onClick={onAdd} data-testid="add-cast"><Plus size={18} aria-hidden /> 新增角色 ({cast.length}/{MAX_CAST})</button>
      )}
    </div>
  )
}
