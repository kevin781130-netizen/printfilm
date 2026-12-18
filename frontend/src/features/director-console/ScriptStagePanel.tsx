import { useState } from 'react'
import { Clapperboard, Sparkles } from 'lucide-react'
import { parseDirectorScript, type DirectorShot } from '../../lib/directorConsole'

type Props = {
  value: string
  shots: DirectorShot[]
  onChangeScript: (raw: string) => void
  onChangeShots: (shots: DirectorShot[]) => void
}

/** 第一步：腳本輸入。每行一鏡，即時解析為分鏡草稿。 */
export default function ScriptStagePanel({ value, shots, onChangeScript, onChangeShots }: Props) {
  const [draft, setDraft] = useState(value)

  const apply = (raw: string) => {
    setDraft(raw)
    onChangeScript(raw)
    onChangeShots(parseDirectorScript(raw))
  }

  return (
    <section className="dc-grid" aria-label="腳本輸入">
      <div className="pf-card dc-script-card">
        <div className="pf-section-head">
          <h2><Clapperboard size={18} aria-hidden /> 腳本輸入</h2>
          <p>每行一個鏡頭；可用「#」開頭寫鏡頭標題。解析後的草稿會直接餵給右側分鏡。</p>
        </div>
        <label className="dc-label" htmlFor="dc-script">
          劇本／分鏡草稿
        </label>
        <textarea
          id="dc-script"
          className="dc-textarea"
          value={draft}
          rows={16}
          placeholder={'# 開場：台北夜空\n賽車駛過舊街,霓虹燈反射在車身上\n...'}
          onChange={(event) => apply(event.target.value)}
        />
        <p className="dc-hint">
          <Sparkles size={14} aria-hidden /> 目前 {shots.length} 個鏡頭草稿。此階段只佔用本機狀態，不會自動送出生成。
        </p>
      </div>
      <div className="pf-card dc-outline-card">
        <div className="pf-section-head">
          <h2>鏡頭大綱</h2>
          <p>依腳本行序自動編號。</p>
        </div>
        <ol className="dc-outline">
          {shots.length === 0 && <li className="dc-outline-empty">尚未有內容</li>}
          {shots.map((shot) => (
            <li key={shot.id}>
              <span className="dc-outline-no">{String(shot.shot_no).padStart(2, '0')}</span>
              <span className="dc-outline-text">{shot.narration}</span>
            </li>
          ))}
        </ol>
      </div>
    </section>
  )
}