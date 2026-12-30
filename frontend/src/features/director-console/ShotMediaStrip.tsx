import { useState } from 'react'
import { Lock, Plus, X } from 'lucide-react'
import { MEDIA_KIND_LABELS, MEDIA_LIMITS, addMedia, canAdd, countMedia, removeMedia, type MediaItem, type MediaKind } from '../../lib/shotMedia'

type Props = {
  shotNo: number
  items: MediaItem[]
  onChange: (items: MediaItem[]) => void
}

const KINDS: { kind: MediaKind; hint: string; placeholder: string }[] = [
  { kind: 'image', hint: '角色、場景、道具、風格參考', placeholder: '/static/…/scene.png' },
  { kind: 'audio', hint: '供該鏡對嘴／音效參考（整片配樂請在底部設定）', placeholder: '/static/…/voice.wav' },
  { kind: 'video', hint: '動作示範、運鏡參考', placeholder: '/static/…/move.mp4' },
]

/** 即夢風單鏡多模態參考條：只畫已放入的素材縮圖＋「+ 素材 (n/12)」；點開才分圖／音／影三類。 */
export default function ShotMediaStrip({ shotNo, items, onChange }: Props) {
  const [open, setOpen] = useState(false)
  const [drafts, setDrafts] = useState<Record<MediaKind, string>>({ image: '', audio: '', video: '' })
  const [error, setError] = useState<string | null>(null)
  const counts = countMedia(items)
  const full = counts.total >= MEDIA_LIMITS.total

  const add = (kind: MediaKind) => {
    const url = drafts[kind].trim()
    if (!url) return
    const res = addMedia(items, { id: `m-${shotNo}-${kind}-${Date.now().toString(36)}-${items.length}`, kind, url, origin: 'manual', label: url.split('/').pop() || url })
    if (!res.ok) { setError(res.reason ?? '無法新增'); return }
    setError(null)
    setDrafts((d) => ({ ...d, [kind]: '' }))
    onChange(res.items)
  }

  return (
    <div className="dc-media" data-testid={`media-strip-${shotNo}`}>
      <div className="dc-media-row">
        <ul className="dc-media-thumbs" aria-label={`鏡 ${shotNo} 已放入素材`}>
          {items.map((it) => (
            <li key={it.id} className={it.origin === 'character_auto' ? 'is-auto' : undefined} title={`${MEDIA_KIND_LABELS[it.kind]}：${it.url}`}>
              {it.kind === 'image' ? <img src={it.url} alt={it.label} loading="lazy" /> : <span className="dc-media-kind">{it.kind === 'audio' ? '音' : '影'}</span>}
              {it.origin === 'character_auto' && <span className="dc-media-badge" data-testid="auto-badge"><Lock size={10} aria-hidden /> 鎖臉</span>}
            </li>
          ))}
          {items.length === 0 && <li className="dc-media-empty">尚無參考素材</li>}
        </ul>
        <button type="button" className="pf-btn pf-btn-ghost dc-media-add" aria-expanded={open} onClick={() => setOpen((v) => !v)} data-testid={`media-add-${shotNo}`}>
          <Plus size={14} aria-hidden /> 素材 ({counts.total}/{MEDIA_LIMITS.total})
        </button>
      </div>
      {open && (
        <div className="dc-media-pop" role="dialog" aria-label={`鏡 ${shotNo} 參考素材`} data-testid={`media-pop-${shotNo}`}>
          <div className="dc-media-pop-head">
            <strong>參考素材 {counts.total}/{MEDIA_LIMITS.total}</strong>
            <button type="button" className="dc-media-close" aria-label="關閉素材面板" onClick={() => setOpen(false)}><X size={16} aria-hidden /></button>
          </div>
          {full && <p className="dc-note is-warn" role="status" data-testid="media-full">已達 MiniMax-H3 單鏡上限 {MEDIA_LIMITS.total}（圖＋音＋影合計），所有「＋」已鎖定；移除任一素材即可解鎖。</p>}
          {KINDS.map(({ kind, hint, placeholder }) => {
            const gate = canAdd(items, kind)
            const mine = items.filter((it) => it.kind === kind)
            return (
              <section key={kind} className="dc-media-sec" data-kind={kind}>
                <h4>{MEDIA_KIND_LABELS[kind]} <span data-testid={`count-${kind}`}>{counts[kind]}/{MEDIA_LIMITS[kind]}</span></h4>
                <p className="dc-hint">{hint}</p>
                <ul className="dc-media-list">
                  {mine.map((it) => (
                    <li key={it.id}>
                      <span className="dc-media-name" title={it.url}>{it.origin === 'character_auto' ? '🔒 ' : ''}{it.label}</span>
                      <button type="button" aria-label={`移除 ${it.label}`} onClick={() => { setError(null); onChange(removeMedia(items, it.id)) }}><X size={14} aria-hidden /></button>
                    </li>
                  ))}
                </ul>
                <div className="dc-media-input">
                  <input
                    value={drafts[kind]}
                    placeholder={placeholder}
                    aria-label={`${MEDIA_KIND_LABELS[kind]}位址`}
                    disabled={!gate.ok}
                    onChange={(e) => setDrafts((d) => ({ ...d, [kind]: e.target.value }))}
                    onKeyDown={(e) => { if (e.key === 'Enter') add(kind) }}
                  />
                  <button type="button" className="pf-btn pf-btn-ghost" disabled={!gate.ok} title={gate.reason} aria-label={`新增${MEDIA_KIND_LABELS[kind]}`} data-testid={`plus-${kind}`} onClick={() => add(kind)}>
                    {gate.ok ? <Plus size={14} aria-hidden /> : <Lock size={14} aria-hidden />}
                  </button>
                </div>
                {!gate.ok && !full && <p className="dc-note is-warn">{gate.reason}</p>}
              </section>
            )
          })}
          {error && <p className="dc-note is-error" role="alert">{error}</p>}
        </div>
      )}
    </div>
  )
}
