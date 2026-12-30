import { TTS_VOICES } from '../printfilm-studio/canvas/ttsVoices'
import LocalFile, { type PickDirectorFile } from './LocalFile'
import { Plus, X } from 'lucide-react'
import { MAX_CAST, type CastSlot } from '../../lib/castSlots'

type Props = {
  singer?: boolean
  pick: PickDirectorFile
  cast: CastSlot[]
  onToggle: (id: string, enabled: boolean) => void
  onField: (id: string, patch: { head?: string; sheet?: string; voice?: string }) => void
  onAdd: () => void
  onRemove: (id: string) => void
}

function Slot({ label, url, onUrl, pick }: { label: string; url: string; onUrl: (v: string) => void; pick: PickDirectorFile }) {
  return (
    <div className="dc-cast-slot">
      <LocalFile kind="image" label={`選本機圖片：${label}`} pick={pick} onUrl={onUrl}>
        {url ? <img src={url} alt={label} /> : <Plus size={22} aria-hidden />}
      </LocalFile>
      <span>{label}</span>
      {url && <button type="button" className="dc-tile-x" aria-label={`清除${label}`} onClick={() => onUrl('')}><X size={11} aria-hidden /></button>}
    </div>
  )
}

/** 最多 3 位角色：每位「頭肩鎖臉＋全身三視圖」2 張縮圖，可勾選是否參與一鍵貼合。 */
export default function CastRow({ cast, onToggle, onField, onAdd, onRemove, pick, singer }: Props) {
  return (
    <div className="dc-cast-row" data-testid="cast-row">
      {cast.map((c) => (
        <div key={c.id} className={c.enabled ? 'dc-cast-card' : 'dc-cast-card is-off'} data-testid="cast-card">
          <label className="dc-cast-name">
            <input type="checkbox" checked={c.enabled} onChange={(e) => onToggle(c.id, e.target.checked)} aria-label={`啟用 ${c.name}`} />
            <strong>{singer ? c.name.replace("角色", "歌手") : c.name}</strong>
            {c.id !== 'cast-1' && <button type="button" className="dc-tile-x is-inline" aria-label={`移除 ${c.name}`} onClick={(e) => { e.preventDefault(); onRemove(c.id) }}><X size={12} aria-hidden /></button>}
          </label>
          <div className="dc-cast-slots">
            <Slot pick={pick} label="頭肩" url={c.head} onUrl={(v) => onField(c.id, { head: v })} />
            <Slot pick={pick} label="三視圖" url={c.sheet} onUrl={(v) => onField(c.id, { sheet: v })} />
          </div>
          {!singer && c.enabled && <label className="dc-cast-voice">角色音色 <select value={c.voice ?? ''} onChange={e => onField(c.id, { voice: e.target.value })}>
            <option value="">沿用旁白</option>
            {TTS_VOICES.map(v => <option value={v.id} key={v.id}>{v.label}</option>)}
          </select></label>}
        </div>
      ))}
      {cast.length < MAX_CAST && (
        <button type="button" className="dc-cast-add" onClick={onAdd} data-testid="add-cast"><Plus size={18} aria-hidden /> 新增角色 ({cast.length}/{MAX_CAST})</button>
      )}
    </div>
  )
}
