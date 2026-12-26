import { Play } from 'lucide-react'

type Props = {
  shotCount: number
  enabled: boolean
  running: boolean
  message: string | null
  onStart: () => void
}

/** Step 3：唯一的批量生成入口；只有 Step 1 與 Step 2 皆確認才可點擊，絕不自動啟動。 */
export default function BatchGeneratePanel({ shotCount, enabled, running, message, onStart }: Props) {
  return (
    <section className="pf-card dc-batch" aria-label="批量生成">
      <div className="pf-section-head">
        <h2>視覺參考成片生成</h2>
        <p>共 {shotCount} 鏡；按下按鈕才會開始，系統不會自動送出生成。</p>
      </div>
      <button type="button" className="pf-btn pf-btn-lime" disabled={!enabled} onClick={onStart} data-testid="batch-start">
        <Play size={16} aria-hidden /> {running ? '生成進行中…' : '確認無誤，開始批量生成影片'}
      </button>
      {message && (
        <p className="dc-hint" role="status">
          {message}
        </p>
      )}
    </section>
  )
}
