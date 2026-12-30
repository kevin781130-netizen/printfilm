import LocalFile, { type PickDirectorFile } from './LocalFile'
import { useRef, useState } from 'react'
import { Lock, Music2, Plus, X } from 'lucide-react'
import { MEDIA_KIND_LABELS, MEDIA_LIMITS, addMedia, canAdd, countMedia, removeMedia, type MediaItem, type MediaKind } from '../../lib/shotMedia'

export type MediaSuggestion = { kind: MediaKind; url: string; label: string }

type Props = {
  pick: PickDirectorFile
  shotNo: number
  items: MediaItem[]
  onChange: (items: MediaItem[]) => void
  /** 點選即可加入的既有素材（角色鎖臉圖、各鏡成果影片）。 */
  suggestions?: MediaSuggestion[]
}

const shortName = (url: string) => (url.split('?')[0].split('/').pop() || url).replace(/\.[a-z0-9]+$/i, '').slice(0, 8)
const KIND_ORDER: MediaKind[] = ['image', 'audio', 'video']

function Thumb({ item }: { item: MediaItem }) {
  if (item.kind === 'image') return <img src={item.url} alt={item.label} loading="lazy" />
  if (item.kind === 'video') return <video src={`${item.url}#t=0.1`} preload="metadata" muted playsInline aria-label={item.label} />
  return <span className="dc-tile-audio"><Music2 size={18} aria-hidden /><small>{shortName(item.url)}</small></span>
}

/** 單鏡參考素材列：純視覺小縮圖往右排開，最右邊一格 + （n/12）；單類或合計滿額時鎖死。 */
export default function ShotMediaStrip({ shotNo, items, onChange, suggestions = [], pick }: Props) {
  const [open, setOpen] = useState(false)
  const [kind, setKind] = useState<MediaKind>('image')
  const [error, setError] = useState<string | null>(null)
  const itemsRef = useRef(items)
  itemsRef.current = items
  const counts = countMedia(items)
  const full = counts.total >= MEDIA_LIMITS.total

  const push = (k: MediaKind, url: string, name = shortName(url)) => {
    const res = addMedia(itemsRef.current, { id: `m-${shotNo}-${k}-${Date.now().toString(36)}-${itemsRef.current.length}`, kind: k, url, origin: 'manual', label: name })
    if (!res.ok) { setError(res.reason ?? '無法新增'); return false }
    setError(null)
    itemsRef.current = res.items
    onChange(res.items)
    return true
  }
  const picks = suggestions.filter((s) => s.kind === kind && !items.some((it) => it.url === s.url))

  return (
    <div className="dc-strip" data-testid={`media-strip-${shotNo}`}>
      <ul className="dc-strip-tiles" aria-label={`鏡 ${shotNo} 參考素材`}>
        {items.map((it) => (
          <li key={it.id} className={`dc-tile${it.origin === 'character_auto' ? ' is-auto' : ''}`} data-kind={it.kind} title={MEDIA_KIND_LABELS[it.kind]}>
            <Thumb item={it} />
            <span className="dc-tile-badge" data-testid={it.origin === 'character_auto' ? 'auto-badge' : undefined}>
              {it.origin === 'character_auto' ? '鎖臉' : it.kind === 'video' ? '影' : it.kind === 'audio' ? '音' : '圖'}
            </span>
            <button type="button" className="dc-tile-x" aria-label={`移除 ${it.label}`} onClick={() => { setError(null); onChange(removeMedia(items, it.id)) }}><X size={11} aria-hidden /></button>
          </li>
        ))}
        <li className="dc-tile-plus-wrap">
          <button
            type="button"
            className={`dc-tile dc-tile-plus${full ? ' is-full' : ''}`}
            disabled={full}
            aria-expanded={open && !full}
            aria-label={full ? `素材已滿 ${counts.total}/${MEDIA_LIMITS.total}` : `新增素材 ${counts.total}/${MEDIA_LIMITS.total}`}
            title={full ? `已達 MiniMax-H3 單鏡上限 ${MEDIA_LIMITS.total}（圖＋音＋影合計），移除任一素材即可解鎖。` : undefined}
            onClick={() => setOpen((v) => !v)}
            data-testid={`media-add-${shotNo}`}
          >
            {full ? <><Lock size={16} aria-hidden /><small data-testid="media-full">{counts.total}/{MEDIA_LIMITS.total} 已滿</small></> : <><Plus size={20} aria-hidden /><small>{counts.total}/{MEDIA_LIMITS.total}</small></>}
          </button>
        </li>
      </ul>
      {open && !full && (
        <div className="dc-menu" role="dialog" aria-label={`鏡 ${shotNo} 加入素材`} data-testid={`media-pop-${shotNo}`}>
          <div className="dc-menu-kinds" role="radiogroup" aria-label="素材類型">
            {KIND_ORDER.map((k) => {
              const gate = canAdd(items, k)
              return (
                <button key={k} type="button" role="radio" aria-checked={kind === k} className={kind === k ? 'is-active' : undefined} disabled={!gate.ok} title={gate.reason} data-testid={`kind-${k}`} onClick={() => { setKind(k); setError(null) }}>
                  {MEDIA_KIND_LABELS[k]} {counts[k]}/{MEDIA_LIMITS[k]}{!gate.ok && <Lock size={12} aria-hidden />}
                </button>
              )
            })}
          </div>
          {kind === 'audio' && <p className="dc-hint">音訊供該鏡對嘴／音效；整片配樂請在底部設定。</p>}
          {picks.length > 0 && (
            <ul className="dc-menu-picks" aria-label="可直接加入">
              {picks.map((s) => (
                <li key={s.url}>
                  <button type="button" onClick={() => push(s.kind, s.url)} title={s.label} aria-label={`加入 ${s.label}`}>
                    {s.kind === 'image' ? <img src={s.url} alt={s.label} /> : s.kind === 'video' ? <video src={`${s.url}#t=0.1`} preload="metadata" muted /> : <Music2 size={18} aria-hidden />}
                  </button>
                </li>
              ))}
            </ul>
          )}
          <div className="dc-menu-input">
            {items.some(it => it.url.startsWith("blob:")) && <small>未上傳的檔案僅供本機預覽。</small>}
            {KIND_ORDER.map((k) => <LocalFile key={k} kind={k} pick={pick}
              label={k === 'image' ? '選本機圖片' : k === 'audio' ? '選本機音檔' : '選本機影片'}
              disabled={!canAdd(items, k).ok} onUrl={(url, name) => push(k, url, name)} />)}
          </div>
          {error && <p className="dc-note is-error" role="alert">{error}</p>}
        </div>
      )}
    </div>
  )
}
