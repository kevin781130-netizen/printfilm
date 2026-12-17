import { useState } from 'react'
import { Scan } from 'lucide-react'
import { TURNAROUND_VIEWS, type TurnaroundView } from '../../lib/directorConsole'

type Props = {
  locked: boolean
  onToggleLock: () => void
}

/** 第三步：三視圖預覽。先以佔位框呈現三個視角，錨定後才供成片步驟取用。 */
export default function TurnaroundPreviewPanel({ locked, onToggleLock }: Props) {
  const [active, setActive] = useState<TurnaroundView['key']>('threeQuarter')
  const current = TURNAROUND_VIEWS.find((view) => view.key === active) ?? TURNAROUND_VIEWS[2]

  return (
    <section className="dc-grid" aria-label="三視圖預覽">
      <div className="pf-card dc-turnaround">
        <div className="pf-section-head">
          <h2><Scan size={18} aria-hidden /> 三視圖預覽</h2>
          <p>角色外觀錨點：正面／側面／四分之三。正式生成時以 9 圖參考上限掛載。</p>
        </div>
        <div className="dc-viewer" data-view={current.key}>
          <div className="dc-viewer-stage" role="img" aria-label={`${current.label}佔位預覽`}>
            <span className="dc-viewer-badge">{current.label}</span>
          </div>
          <p className="dc-viewer-hint">{current.hint}</p>
        </div>
        <div className="dc-tabs" role="tablist" aria-label="視角切換">
          {TURNAROUND_VIEWS.map((view) => (
            <button
              key={view.key}
              type="button"
              role="tab"
              aria-selected={view.key === active}
              className={view.key === active ? 'is-active' : undefined}
              onClick={() => setActive(view.key)}
            >
              {view.label}
            </button>
          ))}
        </div>
      </div>
      <div className="pf-card dc-lock">
        <div className="pf-section-head">
          <h2>錨定狀態</h2>
          <p>未鎖定時成片按一般參考圖流程走，可隨時回來補釘。</p>
        </div>
        <p className={locked ? 'dc-lock-state is-locked' : 'dc-lock-state'}>
          {locked ? '已鎖定角色外觀（三視圖錨點生效）' : '尚未鎖定（沿用自由參考圖）'}
        </p>
        <button type="button" className="pf-btn pf-btn-lime" onClick={onToggleLock}>
          {locked ? '解除鎖定' : '鎖定目前外觀'}
        </button>
        <p className="dc-hint">鎖定只影響本地預覽狀態；實際寫入由後端 memory／ref slots 工具負責。</p>
      </div>
    </section>
  )
}