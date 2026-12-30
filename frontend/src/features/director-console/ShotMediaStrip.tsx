import LocalFile, { type PickDirectorFile } from './LocalFile'
import { useRef, useState } from 'react'
import { Lock, Music2, Pause, Plus, X } from 'lucide-react'
import { addMedia, removeMedia, type MediaItem, type MediaKind } from '../../lib/shotMedia'
import { mediaRows, quotaLine } from '../../lib/directorV4'
import { dialogueBadge } from '../../lib/directorV5'

type Props = {
  pick?: PickDirectorFile
  shotNo: number
  items: MediaItem[]
  onChange: (items: MediaItem[]) => void
}

const shortName = (url: string) => (url.split('?')[0].split('/').pop() || url).replace(/\.[a-z0-9]+$/i, '').slice(0, 8)
const localOnly: PickDirectorFile = async (file) => URL.createObjectURL(file)

function AudioTile({ item }: { item: MediaItem }) {
  const ref = useRef<HTMLAudioElement>(null)
  const [on, setOn] = useState(false)
  return (
    <button type="button" className="dc-tile-audio" aria-label={`試聽 ${item.label}`} aria-pressed={on}
      onClick={() => { const a = ref.current; if (!a) return; if (on) { a.pause(); setOn(false) } else { void a.play()?.catch(() => setOn(false)); setOn(true) } }}>
      {on ? <Pause size={16} aria-hidden /> : <Music2 size={16} aria-hidden />}
      <small>{item.label || shortName(item.url)}</small>
      <audio ref={ref} src={item.url} preload="none" onEnded={() => setOn(false)} />
    </button>
  )
}

function Thumb({ item }: { item: MediaItem }) {
  if (item.kind === 'image') return <img src={item.url} alt={item.label} loading="lazy" />
  if (item.kind === 'video') return <video src={`${item.url}#t=0.1`} preload="metadata" muted playsInline aria-label={item.label} />
  return <AudioTile item={item} />
}

/** 單鏡素材：圖片／音訊／影片三排，已放縮圖往右排，緊貼右邊一格 + 直接開本機選檔；單排或合計滿額時 + 鎖死變灰。 */
export default function ShotMediaStrip({ shotNo, items, onChange, pick = localOnly }: Props) {
  const [error, setError] = useState<string | null>(null)
  const itemsRef = useRef(items)
  itemsRef.current = items

  const push = (k: MediaKind, url: string, name: string) => {
    const res = addMedia(itemsRef.current, { id: `m-${shotNo}-${k}-${Date.now().toString(36)}-${itemsRef.current.length}`, kind: k, url, origin: 'manual', label: name.replace(/\.[a-z0-9]+$/i, '').slice(0, 10) })
    if (!res.ok) { setError(res.reason ?? '無法新增'); return }
    setError(null)
    itemsRef.current = res.items
    onChange(res.items)
  }

  return (
    <div className="dc-strip" data-testid={`media-strip-${shotNo}`}>
      <p className="dc-strip-quota" data-testid={`media-quota-${shotNo}`}>{quotaLine(items)}</p>
      {mediaRows(items).map((row) => (
        <div key={row.kind} className="dc-strip-row" data-kind={row.kind} data-testid={`media-row-${shotNo}-${row.kind}`}>
          <span className="dc-row-label">{row.label} {row.count}/{row.limit}</span>
          <ul className="dc-strip-tiles" aria-label={`鏡 ${shotNo} ${row.label}`}>
            {row.items.map((it) => (
              <li key={it.id} className={`dc-tile${it.origin === 'character_auto' ? ' is-auto' : ''}`} data-kind={it.kind}>
                <Thumb item={it} />
                {it.origin === 'character_auto' && <span className="dc-tile-badge" data-testid="auto-badge">鎖臉</span>}
                {it.origin === 'scene_auto' && <span className="dc-tile-badge is-scene" data-testid="scene-badge" title={it.label}>場景</span>}
                {it.dialogueSlot && <span className="dc-tile-badge is-role" data-testid="role-badge">{dialogueBadge(items, it)}</span>}
                <button type="button" className="dc-tile-x" aria-label={`移除 ${it.label}`} onClick={() => { setError(null); onChange(removeMedia(items, it.id)) }}><X size={11} aria-hidden /></button>
              </li>
            ))}
            <li>
              <LocalFile kind={row.kind} pick={pick} disabled={!row.canAdd} onUrl={(url, name) => push(row.kind, url, name)}
                className={`dc-tile dc-tile-plus${row.canAdd ? '' : ' is-full'}`} testId={`media-add-${shotNo}-${row.kind}`}
                label={row.canAdd ? `加入本機${row.label}` : (row.reason ?? `${row.label}已滿`)}>
                {row.canAdd ? <Plus size={18} aria-hidden /> : <Lock size={14} aria-hidden />}
              </LocalFile>
            </li>
          </ul>
          {row.kind === 'video' && <small className="dc-row-hint">影片 1 可放 Blender 白模走位（預留）</small>}
        </div>
      ))}
      {items.some((it) => it.url.startsWith('blob:')) && <p className="dc-hint">未上傳的檔案僅供本機預覽。</p>}
      {error && <p className="dc-note is-error" role="alert">{error}</p>}
    </div>
  )
}
