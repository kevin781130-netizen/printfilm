import { formatDuration, totalDuration, type DirectorShot } from '../../lib/directorConsole'
import type { ModelOverview } from '../../lib/modelOptions'
import { effectiveSelection } from '../../lib/modelOptions'

type Props = {
  shots: DirectorShot[]
  whiteboxMode: 'approved' | 'skipped' | 'pending'
  whiteboxShotCount: number
  burnSubtitles: boolean
  models: ModelOverview
}

/** Step 3 右側：最終摘要（建立任務前最後一次檢視）。 */
export default function BatchSummaryPanel({ shots, whiteboxMode, whiteboxShotCount, burnSubtitles, models }: Props) {
  return (
    <section className="pf-card dc-final-summary" aria-label="最終摘要" data-testid="batch-summary">
      <div className="pf-section-head">
        <h2>最終摘要</h2>
        <p>建立任務後仍須經使用者核准 GPU 才會開始生成。</p>
      </div>
      <dl className="dc-summary-list">
        <dt>鏡頭</dt>
        <dd>{shots.length} 鏡 · 總長 {formatDuration(totalDuration(shots))}</dd>
        <dt>白模</dt>
        <dd data-testid="summary-whitebox">{whiteboxMode === 'approved' ? `已確認（${whiteboxShotCount} 鏡使用白模）` : whiteboxMode === 'skipped' ? '不使用白模（文字運鏡）' : '白模尚未確認'}</dd>
        <dt>字幕</dt>
        <dd data-testid="summary-subtitle">{burnSubtitles ? '本層自動上字幕' : '無字幕純淨片（交給 CutPilot）'}</dd>
        {models.capabilities.map((cap) => (
          <div key={cap.capability} className="dc-summary-row">
            <dt>{cap.capability}</dt>
            <dd>{effectiveSelection(cap).id ?? '—'}</dd>
          </div>
        ))}
      </dl>
    </section>
  )
}
