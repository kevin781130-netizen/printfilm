import type { ReactNode } from 'react'
import { ChevronDown, ChevronUp, Link2, Sparkles } from 'lucide-react'

type Props = {
  musicVideo?: boolean
  open: boolean
  onToggle: () => void
  summary: string
  script: string
  onScript: (raw: string) => void
  onSplit: () => void
  onDemo: () => void
  onFit: () => void
  canFit: boolean
  fitMessage: string | null
  confirmed: boolean
  onConfirm: () => void
  canConfirm: boolean
  /** 角色列（最多 3 位）。 */
  cast: ReactNode
  /** W4157：Strata 一鍵生稿列（只在短劇頁）。 */
  generator?: ReactNode
}

/** 頂部「開拍前置」：角色鎖臉列＋腳本，定案後折成單行摘要。進階項目全部收在頁首「進階」。 */
export default function PrepDrawer({ open, onToggle, summary, script, onScript, onSplit, onDemo, onFit, canFit, fitMessage, confirmed, onConfirm, canConfirm, cast, musicVideo, generator }: Props) {
  return (
    <section className="pf-card dc-prep" aria-label="開拍前置區" data-testid="prep-drawer" data-open={open}>
      <div className="dc-prep-bar">
        <h2>開拍前置</h2>
        <p className="dc-prep-summary" data-testid="prep-summary">{summary}{confirmed ? ' ｜ 已定案' : ''}</p>
        <button type="button" className="pf-btn pf-btn-ghost" aria-expanded={open} aria-controls="dc-prep-body" onClick={onToggle} data-testid="prep-toggle">
          {open ? <>收合 <ChevronUp size={16} aria-hidden /></> : <>展開 <ChevronDown size={16} aria-hidden /></>}
        </button>
      </div>
      <div id="dc-prep-body" className="dc-prep-body" hidden={!open}>
        <div className="dc-prep-grid">
          <div className="dc-prep-cast" data-testid="prep-cast">
            <h3>{musicVideo ? "歌手鎖臉（最多 3 位）" : "角色鎖臉（最多 3 位）"}</h3>
            {cast}
            <button type="button" className="dc-fit-btn" onClick={onFit} disabled={!canFit} data-testid="fit-all"><Link2 size={18} aria-hidden /> 一鍵貼合全鏡</button>
            {fitMessage && <p className="dc-note" role="status" data-testid="fit-message">{fitMessage}</p>}
          </div>
          <div className="dc-prep-script">
            <h3>{musicVideo ? "畫面與演出分鏡" : "劇情對話腳本"}</h3>
            {generator}
            <textarea id="dc-script" className="dc-textarea" rows={6} aria-label="劇本／分鏡草稿" value={script} onChange={(e) => onScript(e.target.value)} placeholder={'每行一鏡，例如：\n近景：店員抬頭微笑，鏡頭緩緩推近'} />
            <div className="dc-actions">
              <button type="button" className="pf-btn pf-btn-ghost" onClick={onSplit} data-testid="auto-split"><Sparkles size={14} aria-hidden /> 自動拆鏡並預填參數</button>
              <button type="button" className="pf-btn pf-btn-ghost" onClick={onDemo} data-testid="load-demo">載入《深夜便利店》示範</button>
              <button type="button" className="pf-btn pf-btn-lime" onClick={onConfirm} disabled={!canConfirm} data-testid="confirm-prep">定案並折疊</button>
            </div>
          </div>
        </div>
      </div>
    </section>
  )
}
