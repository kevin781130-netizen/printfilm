import LocalFile, { type PickDirectorFile } from './LocalFile'
import { placeBlockingClip, type BlockingClip } from '../../lib/directorV12'
import { libraryAssetMedia } from '../../api/directorAbsorb'
import { useRef, useState } from 'react'
import { Lock, Pause, Play, Plus, X } from 'lucide-react'
import { addMedia, removeMedia, MEDIA_KIND_LABELS, type MediaItem, type MediaKind } from '../../lib/shotMedia'
import { mediaRows, quotaLine } from '../../lib/directorV4'
import { dialogueBadge } from '../../lib/directorV5'
import type { MediaLibraryItem } from '../../api/drama'

type Props = {
  pick?: PickDirectorFile
  shotNo: number
  items: MediaItem[]
  onChange: (items: MediaItem[]) => void
  /** W4184：讀取本專案 Blender 白模產物（影片列「帶入白模」）。 */
  fetchBlocking?: (shotNo: number) => Promise<BlockingClip[]>
  /** W4219 漫劇 P4：僅在有傳入時顯示「既有素材」按鈕；點擊才打 GET /api/drama/library-assets（預設零請求）。 */
  fetchLibraryAssets?: () => Promise<MediaLibraryItem[]>
}

const shortName = (url: string) => (url.split('?')[0].split('/').pop() || url).replace(/\.[a-z0-9]+$/i, '').slice(0, 8)
const localOnly: PickDirectorFile = async (file) => URL.createObjectURL(file)

/** W4189：同一時間只播一格音訊；播新的一格前先停掉正在播的那格。 */
let nowPlaying: HTMLAudioElement | null = null

function AudioTile({ item }: { item: MediaItem }) {
  const ref = useRef<HTMLAudioElement>(null)
  const [on, setOn] = useState(false)
  const toggle = () => {
    const a = ref.current
    if (!a) return
    if (on) { a.pause(); return }
    if (nowPlaying && nowPlaying !== a) nowPlaying.pause()
    nowPlaying = a
    void a.play()?.catch(() => setOn(false))
  }
  return (
    <button type="button" className="dc-tile-audio" aria-label={`${on ? '暫停' : '播放'} ${item.label}`} aria-pressed={on} onClick={toggle}>
      {on ? <Pause size={18} aria-hidden /> : <Play size={18} aria-hidden />}
      <small>{item.label || shortName(item.url)}</small>
      <audio ref={ref} src={item.url} preload="none"
        onPlay={() => setOn(true)}
        onPause={() => { setOn(false); if (nowPlaying === ref.current) nowPlaying = null }}
        onEnded={() => { setOn(false); if (nowPlaying === ref.current) nowPlaying = null }} />
    </button>
  )
}

function Thumb({ item }: { item: MediaItem }) {
  if (item.kind === 'image') return <img src={item.url} alt={item.label} loading="lazy" />
  if (item.kind === 'video') return <video src={`${item.url}#t=0.1`} preload="metadata" muted playsInline aria-label={item.label} />
  return <AudioTile item={item} />
}

/** 單鏡素材：圖片／音訊／影片三排，已放縮圖往右排，緊貼右邊一格 + 直接開本機選檔；單排或合計滿額時 + 鎖死變灰。 */
export default function ShotMediaStrip({ shotNo, items, onChange, pick = localOnly, fetchBlocking, fetchLibraryAssets }: Props) {
  const [error, setError] = useState<string | null>(null)
  const [clips, setClips] = useState<BlockingClip[] | null>(null)
  const [blockNote, setBlockNote] = useState<string | null>(null)
  // W4219 漫劇 P4：既有素材——點擊才載入（預設零請求）；404／空清單友善提示；加入遵守 9/3/3 與 12 上限。
  const [libAssets, setLibAssets] = useState<MediaLibraryItem[] | null>(null)
  const [libNote, setLibNote] = useState<string | null>(null)
  const loadLibrary = () => {
    if (!fetchLibraryAssets) return
    setLibNote(null)
    setLibAssets(null)
    fetchLibraryAssets()
      .then((list) => { if (list.length) setLibAssets(list); else setLibNote('尚無既有資產') })
      .catch(() => setLibNote('尚無既有資產'))
  }
  const applyLibraryAsset = (asset: MediaLibraryItem) => {
    // W4223：依真實副檔名分類——影片列只收 .mp4/.mov/.webm、音訊列只收 .wav/.mp3/.m4a/.ogg；
    // 只有 PNG 封面、沒有影片 URL 的草稿，封面只當圖片候選，絕不塞進 video_refs。
    const picked = libraryAssetMedia(asset)
    if (!picked) { setError('這個素材沒有可用位址'); return }
    push(picked.kind, picked.url, asset.name || '既有素材')
  }
  const loadBlocking = () => {
    if (!fetchBlocking) return
    setBlockNote(null)
    setClips(null)
    fetchBlocking(shotNo).then((list) => { if (list.length) setClips(list); else setBlockNote('尚無 Blender 白模產物或小工具匯出') }).catch(() => setBlockNote('讀取白模產物失敗，請稍後再試'))
  }
  const applyClip = (clip: BlockingClip) => {
    const res = placeBlockingClip(itemsRef.current, clip)
    setClips(null)
    if (!res.ok) { setError(res.reason ?? null); return }
    setError(null)
    onChange(res.items)
  }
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
      <p className="dc-strip-quota" data-testid={`media-quota-${shotNo}`}>{quotaLine(items)}
        {fetchLibraryAssets && <button type="button" className="dc-mini-btn" data-testid="library-pick" onClick={loadLibrary}>既有素材</button>}
      </p>
      {mediaRows(items).map((row) => (
        <div key={row.kind} className="dc-strip-row" data-kind={row.kind} data-testid={`media-row-${shotNo}-${row.kind}`}>
          <span className="dc-row-label">{row.label} {row.count}/{row.limit}
            {row.kind === 'video' && fetchBlocking && <button type="button" className="dc-mini-btn" data-testid="blocking-pick" onClick={loadBlocking}>帶入白模</button>}
          </span>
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
          {row.kind === 'video' && clips && <ul className="dc-blocking-list" aria-label={`鏡 ${shotNo} 白模產物`}>
            {clips.map((c) => <li key={c.url}><button type="button" className="dc-chip" data-testid="blocking-clip" title={c.url} onClick={() => applyClip(c)}>{c.name}</button></li>)}
          </ul>}
          {row.kind === 'video' && blockNote && <small className="dc-note" role="status" data-testid="blocking-note">{blockNote}</small>}
          {row.kind === 'video' && !clips && !blockNote && <small className="dc-row-hint">影片 1 可放 Blender 白模走位或小工具匯出</small>}
        </div>
      ))}
      {libAssets && <ul className="dc-library-list" aria-label={`鏡 ${shotNo} 既有素材`} data-testid="library-list">
        {libAssets.map((a) => <li key={a.key}>
          <button type="button" className="dc-chip" data-testid="library-asset" title={`${MEDIA_KIND_LABELS[a.media_kind] ?? a.media_kind} ${a.name ?? ''}`} onClick={() => applyLibraryAsset(a)}>
            ＋{MEDIA_KIND_LABELS[a.media_kind] ?? a.media_kind} {a.name || '素材'}
          </button>
        </li>)}
      </ul>}
      {libNote && <small className="dc-note" role="status" data-testid="library-note">{libNote}</small>}
      {items.some((it) => it.url.startsWith('blob:')) && <p className="dc-hint">未上傳的檔案僅供本機預覽。</p>}
      {error && <p className="dc-note is-error" role="alert">{error}</p>}
    </div>
  )
}
