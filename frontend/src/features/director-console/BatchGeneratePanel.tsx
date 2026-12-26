import { Play } from 'lucide-react'

type Props = {
  shotCount: number
  enabled: boolean
  running: boolean
  message: string | null
  /** 本次確認內容已建立過任務；未改動前不可重複建立。 */
  done?: boolean
  onStart: () => void
}

/** Step 3：唯一的批量生成入口；只有 Step 1 與 Step 2 皆確認才可點擊，絕不自動啟動。 */
export default function BatchGeneratePanel({ shotCount, enabled, running, message, done = false, onStart }: Props) {
  return (
    <section className="pf-card dc-batch" aria-label="批量生成">
      <div className="pf-section-head">
        <h2>視覺參考成片生成</h2>
        <p>共 {shotCount} 鏡；按下按鈕只會建立批量任務並排隊等待 GPU 核准，系統不會自動開始生成。</p>
      </div>
      <button type="button" className="pf-btn pf-btn-lime" disabled={!enabled || done} onClick={onStart} data-testid="batch-start">
        <Play size={16} aria-hidden /> {running ? '建立任務中…' : done ? '已建立批量生成任務' : '確認無誤，建立批量生成任務'}
      </button>
      {message && (
        <p className="dc-hint" role="status">
          {message}
        </p>
      )}
    </section>
  )
}
