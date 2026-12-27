import { BookOpen } from 'lucide-react'
import type { DirectorShot } from '../../lib/directorConsole'
import { beatTraceReport, type BeatTable } from '../../lib/shotGrammar'

type Props = { beats: BeatTable; shots: DirectorShot[] }

/** H3-1：節拍表唯讀顯示＋可回溯檢查。未建表／損壞時明確標示，不顯示成「0 個節拍已完成」。 */
export default function BeatTablePanel({ beats, shots }: Props) {
  const trace = beatTraceReport(shots, beats)
  return (
    <div className="pf-card dc-beat-table">
      <div className="pf-section-head">
        <h2><BookOpen size={18} aria-hidden /> 節拍表</h2>
        <p>分鏡前的敘事節拍；每鏡須標好鏡位三維並回溯到所屬節拍。</p>
      </div>
      {beats.status === 'not_built' && <p className="dc-hint" role="status">尚未建立節拍表（分鏡尚無法回溯節拍）。</p>}
      {beats.status === 'invalid' && <p className="dc-hint" role="alert">節拍表資料損壞，請重新建立。</p>}
      {beats.status === 'ready' && (
        <ol className="dc-beat-list">
          {beats.beats.map((beat) => (
            <li key={beat.beat_id}>
              <strong>{beat.sequence}. {beat.summary}</strong>
              <span> · {beat.scene} · {beat.duration_sec}s · {beat.function} · {beat.emotion}</span>
            </li>
          ))}
        </ol>
      )}
      <p className="dc-hint" role="status">
        {trace.allTraceable
          ? '所有鏡頭皆可回溯節拍且三維齊全。'
          : `尚有 ${trace.untraceable.length}/${trace.total} 鏡未達標（需三維齊全並綁定節拍）。`}
      </p>
    </div>
  )
}
