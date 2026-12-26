import { assessShotBlocking, type BlockingDecision } from '../../lib/shotBlocking'
import type { DirectorShot } from '../../lib/directorConsole'

type Props = {
  shots: DirectorShot[]
  decisions: Readonly<Record<string, BlockingDecision>>
  onDecide: (shotId: string, decision: BlockingDecision) => void
}

const LEVEL_TEXT = { recommended: 'WHITEBOX｜建議白模（強運鏡／大走位）', ambiguous: 'REVIEW｜不確定（預設使用白模，可交人複核）', skippable: 'SKIP｜可跳過（靜態／特寫對話）' } as const

/** Step 2 左側：逐鏡白模按需評估；使用者可逐鏡覆寫，不強迫每鏡都跑白模。 */
export default function ShotAssessmentPanel({ shots, decisions, onDecide }: Props) {
  const use = shots.filter((s) => decisions[s.id] === 'use').length
  return (
    <section className="pf-card dc-assess" aria-label="鏡頭白模評估" data-testid="shot-assessment">
      <div className="pf-section-head">
        <h2>鏡頭白模評估</h2>
        <p>依分鏡文字的運鏡關鍵詞自動建議；僅為啟發式判斷，可逐鏡覆寫。{use === 0 ? '目前全部鏡頭皆跳過白模，可直接進入下一步。' : `共 ${use} 鏡使用白模。`}</p>
      </div>
      <ul className="dc-assess-list">
        {shots.map((shot) => {
          const a = assessShotBlocking(shot)
          const d = decisions[shot.id] ?? 'use'
          return (
            <li key={shot.id} data-shot-id={shot.id} data-level={a.level} data-decision={d}>
              <strong>#{shot.shot_no}</strong> {shot.narration}
              <span className="dc-assess-level">{LEVEL_TEXT[a.level]}{a.reasons.length ? `：${a.reasons.join('、')}` : ''}</span>
              <span className="dc-assess-actions" role="group" aria-label={`鏡頭 ${shot.shot_no} 白模決定`}>
                <button type="button" className="pf-btn pf-btn-ghost" aria-pressed={d === 'use'} data-action="use" onClick={() => onDecide(shot.id, 'use')}>
                  使用白模
                </button>
                <button type="button" className="pf-btn pf-btn-ghost" aria-pressed={d === 'skip'} data-action="skip" onClick={() => onDecide(shot.id, 'skip')}>
                  跳過
                </button>
              </span>
            </li>
          )
        })}
      </ul>
    </section>
  )
}
