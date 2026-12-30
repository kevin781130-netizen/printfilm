import { Check, Clock3, Image as ImageIcon, RefreshCw } from 'lucide-react'
import {
  formatDuration,
  totalDuration,
  type DirectorShot,
} from '../../lib/directorConsole'
import type { BeatTable } from '../../lib/shotGrammar'
import BeatTablePanel from './BeatTablePanel'
import ShotGrammarFields from './ShotGrammarFields'

type Props = {
  shots: DirectorShot[]
  dirty?: boolean
  onToggle: (id: string) => void
  onDuration: (id: string, durationSec: number) => void
  /** H3-1：節拍表與鏡位三維（缺省＝尚未建表，不顯示成已完成）。 */
  beats?: BeatTable
  onGrammar?: (id: string, patch: Partial<Pick<DirectorShot, 'shotSize' | 'cameraAngle' | 'cameraMovement' | 'beatId'>>) => void
}

/** 第二步：分鏡選擇。沿用既有分鏡卡的視覺語言（縮圖佔位＋時長＋勾選）。FE-1：本機編輯標「未存檔」。 */
const NOT_BUILT: BeatTable = { status: 'not_built', revision: 0, beats: [] }

export default function StoryboardStagePanel({ shots, dirty, onToggle, onDuration, beats = NOT_BUILT, onGrammar }: Props) {
  return (
    <section className="dc-stack" aria-label="分鏡選擇">
      <div className="pf-card dc-storyboard">
        <div className="pf-section-head">
          <h2><ImageIcon size={18} aria-hidden /> 分鏡選擇</h2>
          <p>勾選進入本次成片的鏡頭；時長影響後續配樂與對嘴排程。</p>
        </div>
        <ul className="dc-shot-list">
          {shots.map((shot) => (
            <li key={shot.id} className={shot.selected ? 'is-selected' : undefined}>
              <button
                type="button"
                className="dc-shot-thumb"
                aria-pressed={shot.selected}
                aria-label={`鏡頭 ${shot.shot_no} ${shot.selected ? '已選取' : '未選取'}`}
                onClick={() => onToggle(shot.id)}
              >
                {shot.selected ? <Check size={16} aria-hidden /> : <ImageIcon size={16} aria-hidden />}
              </button>
              <div className="dc-shot-body">
                <div className="dc-shot-title">
                  <span className="dc-shot-no">鏡 {String(shot.shot_no).padStart(2, '0')}</span>
                  <span className="dc-shot-text">{shot.narration}</span>
                </div>
                {shot.videoUrl && (
                  <video
                    className="dc-shot-video"
                    src={shot.videoUrl}
                    controls
                    preload="metadata"
                    aria-label={`鏡 ${shot.shot_no} 成果預覽`}
                  />
                )}
                <label className="dc-shot-duration">
                  <Clock3 size={14} aria-hidden />
                  <input
                    type="range"
                    min={2}
                    max={15}
                    step={1}
                    value={shot.durationSec}
                    onChange={(event) => onDuration(shot.id, Number(event.target.value))}
                  />
                  <span>{shot.durationSec}s</span>
                </label>
                {onGrammar && <ShotGrammarFields shot={shot} beats={beats} onChange={onGrammar} />}
              </div>
            </li>
          ))}
          {shots.length === 0 && <li className="dc-outline-empty">先回到腳本步驟建立鏡頭。</li>}
        </ul>
      </div>
      <BeatTablePanel beats={beats} shots={shots} />
      <div className="pf-card dc-summary">
        <div className="pf-section-head">
          <h2>選取摘要</h2>
          <p>三視圖與成片會沿用這份選取。</p>
        </div>
        <dl className="dc-stats">
          <div>
            <dt>已選鏡頭</dt>
            <dd>{shots.filter((shot) => shot.selected).length}</dd>
          </div>
          <div>
            <dt>總時長</dt>
            <dd>{formatDuration(totalDuration(shots.filter((shot) => shot.selected)))}</dd>
          </div>
        </dl>
        <p className="dc-hint">
          <RefreshCw size={14} aria-hidden /> 角色一致性請在右側「三視圖」步驟鎖定；9 張參考圖上限沿用既有媒體規則。
          {dirty ? ' 未存檔：勾選、時長與鏡位/節拍調整尚未寫回後端。' : ''}
        </p>
      </div>
    </section>
  )
}