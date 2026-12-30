import { useEffect, useState } from 'react'
import { Clapperboard, Sparkles } from 'lucide-react'
import { parseDirectorScript, type DirectorShot } from '../../lib/directorConsole'

type Props = {
  value: string
  shots: DirectorShot[]
  dirty?: boolean
  backendLoaded?: boolean
  backendError?: boolean
  /** W4131 F1：鏡頭來自 director-workflow 成果（production 不可用時的替代來源）。 */
  statusShots?: boolean
  onChangeScript: (raw: string) => void
  onChangeShots: (shots: DirectorShot[]) => void
}

/** 第一步：腳本輸入。每行一鏡，即時解析為分鏡草稿。FE-1：後端鏡頭載入時回填編輯器，本機編輯標「未存檔」。 */
export default function ScriptStagePanel({ value, shots, dirty, backendLoaded, backendError, statusShots, onChangeScript, onChangeShots }: Props) {
  const [draft, setDraft] = useState(value)

  // 後端鏡頭載入後 value 會被回填，同步草稿以免顯示舊範例。
  useEffect(() => { setDraft(value) }, [value])

  const apply = (raw: string) => {
    setDraft(raw)
    onChangeScript(raw)
    onChangeShots(parseDirectorScript(raw))
  }

  return (
    <section className="dc-stack" aria-label="腳本輸入">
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
          <Sparkles size={14} aria-hidden /> 目前 {shots.length} 個鏡頭草稿{!backendLoaded && !statusShots ? '（範例）' : ''}。
          {backendLoaded ? ' 已載入後端 production 鏡頭。' : ''}
          {statusShots ? ' 後端 production 鏡頭不可用，改顯示 director-workflow 成果鏡頭。' : ''}
          {backendError && !statusShots ? ' 後端鏡頭載入失敗，顯示本機範例。' : ''}
          {dirty ? ' 未存檔：本機編輯尚未寫回後端。' : ''}
          {' '}此階段只佔用本機狀態，不會自動送出生成。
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