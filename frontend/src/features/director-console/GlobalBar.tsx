import LocalFile, { type PickDirectorFile } from './LocalFile'
import type { ReactNode } from 'react'
import { ChevronDown, ChevronUp, Film, Layers, Music, X } from 'lucide-react'

type Props = {
  pick: PickDirectorFile
  noSubtitles: boolean
  onNoSubtitles: (v: boolean) => void
  musicUrl: string
  onMusicUrl: (v: string) => void
  musicName?: string
  onAssemble: () => void
  /** W4184：長劇背景批次出片（組裝成片左側）＋行內進度。 */
  onBatch?: () => void
  batchBusy?: boolean
  batchNote?: string | null
  batchError?: boolean
  /** W4453：批次取消（進行中才顯示；取消已送出後停用避免重複點）。 */
  onBatchCancel?: () => void
  batchCancelling?: boolean
  assembleStatus: 'idle' | 'loading' | 'failed' | 'done'
  /** W4241：卡點組裝降級等簡短提示（組裝成片旁）。 */
  assembleNote?: string | null
  canAssemble: boolean
  expanded: boolean
  onToggleExpanded: () => void
  /** 逐鏡確認進度，例如「已確認 3/5 鏡」。 */
  confirmLabel?: string
  confirmComplete?: boolean
  /** 展開區：逐鏡進度、成片播放器、批量與 GPU 面板。 */
  children: ReactNode
}

const fileName = (url: string) => decodeURIComponent(url.split('?')[0].split('/').pop() || url)

/** V5 極簡底部列：字幕二選一＋全片配樂（選填）＋確認進度＋組裝成片／成片預覽。聲音細節全在各鏡台詞區。 */
export default function GlobalBar(p: Props) {
  return (
    <footer className="dc-bar" aria-label="字幕、全片配樂與出片" data-testid="global-bar" data-expanded={p.expanded}>
      {p.expanded && <div className="dc-bar-panel" data-testid="bar-panel">{p.children}</div>}
      <div className="dc-bar-row">
        <div className="dc-bar-modes" role="group" aria-label="字幕選擇" data-testid="no-subtitles">
          <button type="button" aria-pressed={p.noSubtitles} onClick={() => p.onNoSubtitles(true)}>無字幕</button>
          <button type="button" aria-pressed={!p.noSubtitles} onClick={() => p.onNoSubtitles(false)}>有字幕</button>
        </div>
        <div className="dc-bgm" data-testid="bgm-pick">
          {p.musicUrl ? <>
            <Music size={15} aria-hidden /><span className="dc-bgm-name" title={p.musicName || fileName(p.musicUrl)}>全片配樂：{p.musicName || fileName(p.musicUrl)}</span>
            <button type="button" className="dc-tile-x is-inline" aria-label="清除全片配樂" onClick={() => p.onMusicUrl('')}><X size={12} aria-hidden /></button>
          </> : <LocalFile kind="audio" label="全片配樂（選填）" pick={p.pick} onUrl={(url) => p.onMusicUrl(url)}><Music size={15} aria-hidden />&nbsp;全片配樂（選填）</LocalFile>}
        </div>
        <div className="dc-bar-actions">
          {p.confirmLabel && <span className={p.confirmComplete ? 'dc-confirm-progress is-ok' : 'dc-confirm-progress'} data-testid="confirm-progress" title={p.confirmComplete ? '全部鏡頭已確認，可以組裝' : '建議逐鏡確認後再組裝'}>{p.confirmLabel}</span>}
          {p.batchNote && <span className={p.batchError ? 'dc-batch-note is-error' : 'dc-batch-note'} role="status" data-testid="batch-note">{p.batchNote}</span>}
          {p.assembleNote && <span className="dc-batch-note" role="status" data-testid="assemble-note">{p.assembleNote}</span>}
          {p.batchBusy && p.onBatchCancel && <button type="button" className="pf-btn pf-btn-ghost" onClick={p.onBatchCancel} disabled={p.batchCancelling} data-testid="batch-cancel"><X size={16} aria-hidden /> {p.batchCancelling ? '取消中…' : '取消批次'}</button>}
          {p.onBatch && <button type="button" className="pf-btn pf-btn-ghost" onClick={p.onBatch} disabled={p.batchBusy} data-testid="batch-render"><Layers size={16} aria-hidden /> {p.batchBusy ? '批次出片中…' : '背景批次出片'}</button>}
          <button type="button" className="pf-btn pf-btn-lime" onClick={p.onAssemble} disabled={!p.canAssemble || p.assembleStatus === 'loading'} data-testid="assemble"><Film size={16} aria-hidden /> {p.assembleStatus === 'loading' ? '組裝中…' : '組裝成片'}</button>
          <button type="button" className="pf-btn pf-btn-ghost" aria-expanded={p.expanded} onClick={p.onToggleExpanded} data-testid="bar-toggle">
            {p.expanded ? <>收起 <ChevronDown size={16} aria-hidden /></> : <>成片預覽 <ChevronUp size={16} aria-hidden /></>}
          </button>
        </div>
      </div>
    </footer>
  )
}
