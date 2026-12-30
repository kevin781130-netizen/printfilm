import type { ReactNode } from 'react'
import { ChevronDown, ChevronUp, Clapperboard, Link2, Sparkles, Users } from 'lucide-react'

type Props = {
  open: boolean
  onToggle: () => void
  summary: string
  script: string
  onScript: (raw: string) => void
  onSplit: () => void
  characterRefs: string[]
  onFit: () => void
  fitMessage: string | null
  confirmed: boolean
  onConfirm: () => void
  canConfirm: boolean
  /** 既有三視圖生成／鎖定面板與 RefMod 設定（常駐掛載，折疊時只是隱藏）。 */
  advanced: ReactNode
  /** 閘門狀態（三視圖是否已鎖定等），折疊後仍在 DOM 內供測試與讀屏。 */
  gate?: ReactNode
}

function refLabel(url: string, index: number): string {
  if (/char_head|head/i.test(url)) return '頭肩鎖臉'
  if (/char_sheet|sheet|turnaround/i.test(url)) return '三視圖'
  return `角色圖 ${index + 1}`
}

/** 頂部可折疊「開拍前置抽屜」：角色三視圖鎖臉在前＋一鍵貼合全鏡；腳本輸入在旁；定案後折成單行摘要。 */
export default function PrepDrawer({ open, onToggle, summary, script, onScript, onSplit, characterRefs, onFit, fitMessage, confirmed, onConfirm, canConfirm, advanced, gate }: Props) {
  return (
    <section className="pf-card dc-prep" aria-label="開拍前置區" data-testid="prep-drawer" data-open={open}>
      <div className="dc-prep-bar">
        <h2>開拍前置</h2>
        <p className="dc-prep-summary" data-testid="prep-summary">{summary}{confirmed ? ' ｜ 已定案' : ''}</p>
        <button type="button" className="pf-btn pf-btn-ghost" aria-expanded={open} aria-controls="dc-prep-body" onClick={onToggle} data-testid="prep-toggle">
          {open ? <>收合為摘要 <ChevronUp size={16} aria-hidden /></> : <>展開 <ChevronDown size={16} aria-hidden /></>}
        </button>
      </div>
      <div id="dc-prep-body" className="dc-prep-body" hidden={!open}>
        <div className="dc-prep-grid">
          <div className="dc-prep-cast" data-testid="prep-cast">
            <h3><Users size={16} aria-hidden /> 1. 角色三視圖鎖臉</h3>
            <p className="dc-hint">先定妝再開拍：全身三視圖 2304×1536＋頭肩特寫 1024×1024。</p>
            {characterRefs.length > 0 ? (
              <ul className="dc-ref-thumbs" aria-label="已鎖定角色參考圖" data-testid="cast-thumbs">
                {characterRefs.map((url, i) => (
                  <li key={url}><img src={url} alt={refLabel(url, i)} loading="lazy" /><span>{refLabel(url, i)}</span></li>
                ))}
              </ul>
            ) : (
              <p className="dc-note" data-testid="cast-empty">這個專案還沒有鎖定的角色參考圖。可在下方「三視圖生成與鎖定」建立，或先直接寫腳本。</p>
            )}
            <button type="button" className="dc-fit-btn" onClick={onFit} disabled={characterRefs.length === 0} data-testid="fit-all">
              <Link2 size={18} aria-hidden /> 一鍵貼合全鏡（鎖入第 1～3 格）
            </button>
            {fitMessage && <p className="dc-note" role="status" data-testid="fit-message">{fitMessage}</p>}
            <details className="dc-adv">
              <summary>三視圖生成與鎖定、RefMod 與參考上限</summary>
              <div className="dc-adv-body">{advanced}</div>
            </details>
          </div>
          <div className="dc-prep-script">
            <h3><Clapperboard size={16} aria-hidden /> 2. 腳本輸入</h3>
            <p className="dc-hint">每行一鏡；貼上後自動預填每鏡的鏡頭大小、機位、運鏡與節拍作為範例。</p>
            <label className="dc-label" htmlFor="dc-script">劇本／分鏡草稿</label>
            <textarea id="dc-script" className="dc-textarea" rows={7} value={script} onChange={(e) => onScript(e.target.value)} placeholder={'開場：台北夜空\n賽車駛過舊街,霓虹燈反射在車身上'} />
            <div className="dc-actions">
              <button type="button" className="pf-btn pf-btn-ghost" onClick={onSplit} data-testid="auto-split"><Sparkles size={14} aria-hidden /> 自動拆鏡並預填鏡頭參數</button>
              <button type="button" className="pf-btn pf-btn-lime" onClick={onConfirm} disabled={!canConfirm} data-testid="confirm-prep">定案並折疊</button>
            </div>
          </div>
        </div>
        {gate}
      </div>
    </section>
  )
}
