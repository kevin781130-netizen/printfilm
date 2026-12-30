import { CAST_VOICES, castVoice } from '../../lib/directorV7'
import LocalFile, { type PickDirectorFile } from './LocalFile'
import { Plus, Square, Volume2, X } from 'lucide-react'
import type { VoicePreview } from './useVoicePreview'
import { MAX_CAST, type CastSlot } from '../../lib/castSlots'
import { useState } from 'react'
import { actorBodyFromCast, type Actor } from '../../lib/directorV12'

type Props = {
  singer?: boolean
  pick: PickDirectorFile
  cast: CastSlot[]
  onToggle: (id: string, enabled: boolean) => void
  onField: (id: string, patch: { head?: string; sheet?: string; voice?: string }) => void
  onAdd: () => void
  onRemove: (id: string) => void
  preview?: VoicePreview
  /** W4184：有名稱＋頭肩＋三視圖（/static）的角色卡可存進跨專案演員庫。 */
  onSaveActor?: (body: Omit<Actor, 'id'>) => Promise<unknown>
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
export default function CastRow({ cast, onToggle, onField, onAdd, onRemove, pick, singer, preview, onSaveActor }: Props) {
  const [saved, setSaved] = useState<Record<string, string>>({})
  return (
    <div className="dc-cast-row" data-testid="cast-row">
      {cast.map((c, idx) => (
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
          {!singer && c.enabled && <div className="dc-cast-voice">
            <select aria-label={`${c.name} 聲線`} value={castVoice(c.voice, idx + 1)} onChange={e => onField(c.id, { voice: e.target.value })}>
              {CAST_VOICES.map(v => <option value={v.id} key={v.id}>{v.label}</option>)}
            </select>
            {preview && <button type="button" className="dc-chip" data-testid="preview-voice" aria-pressed={preview.playing === c.id} aria-label={`試聽 ${c.name} 音色`}
              onClick={() => void preview.toggle(c.id, `我是${c.name}，這是我的聲音。`, castVoice(c.voice, idx + 1))}>
              {preview.playing === c.id ? <><Square size={13} aria-hidden /> 停止</> : <><Volume2 size={14} aria-hidden /> 試聽</>}
            </button>}
          </div>}
          {onSaveActor && (() => {
            const body = actorBodyFromCast(c, castVoice(c.voice, idx + 1))
            if (!body) return null
            return <div className="dc-cast-save">
              <button type="button" className="dc-mini-btn" data-testid="save-actor" disabled={saved[c.id] === '儲存中…'} onClick={() => {
                setSaved((cur) => ({ ...cur, [c.id]: '儲存中…' }))
                onSaveActor(body).then(() => setSaved((cur) => ({ ...cur, [c.id]: '已存進演員庫' }))).catch(() => setSaved((cur) => ({ ...cur, [c.id]: '存檔失敗' })))
              }}>存進演員庫</button>
              {saved[c.id] && saved[c.id] !== '儲存中…' && <small className={saved[c.id] === '存檔失敗' ? 'dc-note is-error' : 'dc-note'}>{saved[c.id]}</small>}
            </div>
          })()}
        </div>
      ))}
      {cast.length < MAX_CAST && (
        <button type="button" className="dc-cast-add" onClick={onAdd} data-testid="add-cast"><Plus size={18} aria-hidden /> 新增角色 ({cast.length}/{MAX_CAST})</button>
      )}
    </div>
  )
}
