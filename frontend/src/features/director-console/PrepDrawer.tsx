import { useState, type ReactNode } from 'react'
import { ChevronDown, ChevronUp, Link2 } from 'lucide-react'

type Props = {
  musicVideo?: boolean
  open: boolean
  onToggle: () => void
  summary: string
  script: string
  onScript: (raw: string) => void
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
  /** W4176：場景 1–3 定稿（與角色共用左欄，雙頁籤切換）。 */
  scenes?: ReactNode
  /** W4237 MV V2：極簡模式——無角色／場景雙頁籤、無腳本文字框，左欄只有 2 格視覺錨點。 */
  minimal?: boolean
}

/** 頂部「開拍前置」：角色鎖臉列＋腳本，定案後折成單行摘要。進階項目全部收在頁首「進階」。 */
export default function PrepDrawer({ open, onToggle, summary, script, onScript, onFit, canFit, fitMessage, confirmed, onConfirm, canConfirm, cast, musicVideo, generator, scenes, minimal }: Props) {
  const [tab, setTab] = useState<'cast' | 'scenes'>('cast')
  const onScenes = !!scenes && tab === 'scenes'
  if (minimal) {
    return (
      <section className="pf-card dc-prep" aria-label="開拍前置區" data-testid="prep-drawer" data-open={open}>
        <div className="dc-prep-bar">
          <h2>視覺錨點</h2>
          <p className="dc-prep-summary" data-testid="prep-summary">{summary}{confirmed ? ' ｜ 已定案' : ''}</p>
          <button type="button" className="pf-btn pf-btn-ghost" aria-expanded={open} aria-controls="dc-prep-body" onClick={onToggle} data-testid="prep-toggle">
            {open ? <>收合 <ChevronUp size={16} aria-hidden /></> : <>展開 <ChevronDown size={16} aria-hidden /></>}
          </button>
        </div>
        <div id="dc-prep-body" className="dc-prep-body" hidden={!open}>
          <div className="dc-prep-cast" data-testid="prep-cast">{cast}</div>
        </div>
      </section>
    )
  }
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
            {scenes ? (
              <div className="dc-prep-tabs" role="tablist" aria-label="角色與場景定稿">
                <button type="button" role="tab" aria-selected={!onScenes} className={!onScenes ? 'is-active' : undefined} data-testid="tab-cast" onClick={() => setTab('cast')}>{musicVideo ? '歌手 1–3' : '角色 1–3'}</button>
                <button type="button" role="tab" aria-selected={onScenes} className={onScenes ? 'is-active' : undefined} data-testid="tab-scenes" onClick={() => setTab('scenes')}>場景 1–3</button>
              </div>
            ) : <h3>{musicVideo ? "歌手鎖臉（最多 3 位）" : "角色鎖臉（最多 3 位）"}</h3>}
            {onScenes ? scenes : <>
              {cast}
              <button type="button" className="dc-fit-btn" onClick={onFit} disabled={!canFit} data-testid="fit-all"><Link2 size={18} aria-hidden /> 一鍵貼合全鏡</button>
              {fitMessage && <p className="dc-note" role="status" data-testid="fit-message">{fitMessage}</p>}
            </>}
          </div>
          <div className="dc-prep-script">
            <h3>{musicVideo ? "畫面與演出分鏡" : "構想／腳本"}</h3>
            <textarea id="dc-script" className="dc-textarea" rows={6} aria-label="構想或腳本" value={script} onChange={(e) => onScript(e.target.value)} placeholder={'一句構想，或每行一鏡的腳本，例如：\n雨夜便利店，店員與熟客重逢'} />
            {generator}
            <div className="dc-actions">
              <button type="button" className="pf-btn pf-btn-ghost" onClick={onConfirm} disabled={!canConfirm} data-testid="confirm-prep">定案並折疊</button>
            </div>
          </div>
        </div>
      </div>
    </section>
  )
}
