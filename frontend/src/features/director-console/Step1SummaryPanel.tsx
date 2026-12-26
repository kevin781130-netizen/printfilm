import { formatDuration, totalDuration, type DirectorShot } from '../../lib/directorConsole'

type Props = {
  shots: DirectorShot[]
  confirmedFingerprintMatches: boolean
  characterCount: number
  lockedCount: number
}

/** Step 1 右側預覽：腳本摘要＋分鏡卡片（唯讀）＋三視圖鎖定進度；確認鈕在下方閘門面板。 */
export default function Step1SummaryPanel({ shots, confirmedFingerprintMatches, characterCount, lockedCount }: Props) {
  return (
    <section className="pf-card dc-summary" aria-label="腳本與分鏡預覽" data-testid="step1-summary">
      <div className="pf-section-head">
        <h2>腳本與分鏡預覽</h2>
        <p>
          共 {shots.length} 鏡 · 總長 {formatDuration(totalDuration(shots))} ·{' '}
          {confirmedFingerprintMatches ? '腳本與分鏡已確認' : '腳本與分鏡尚未確認'}
        </p>
      </div>
      <ol className="dc-card-list" aria-label="分鏡卡片">
        {shots.map((shot) => (
          <li key={shot.id} className={shot.selected ? 'dc-shot-card' : 'dc-shot-card is-off'} data-shot-id={shot.id}>
            <strong>#{shot.shot_no}</strong> <span>{shot.narration}</span>
            {shot.visual ? <em> — {shot.visual}</em> : null} <small>{shot.durationSec}s{shot.selected ? '' : '（未選用）'}</small>
          </li>
        ))}
      </ol>
      <p className="dc-hint" role="status" data-testid="turnaround-progress">
        {characterCount === 0 ? '三視圖：尚未載入角色' : `三視圖：已鎖定 ${lockedCount} / ${characterCount} 個角色`}
      </p>
    </section>
  )
}
