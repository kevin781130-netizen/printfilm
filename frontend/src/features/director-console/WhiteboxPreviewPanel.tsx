import { Clapperboard, RefreshCw } from 'lucide-react'
import type { DirectorShot, WhiteboxMode } from '../../lib/directorConsole'

type Props = {
  shots: DirectorShot[]
  /** 白模走位影片網址；後端尚無白模 API 時為 null，面板如實顯示缺口。 */
  previewUrl: string | null
  confirmed: boolean
  confirmedMode: WhiteboxMode | null
  onRegenerate: () => void
  onConfirm: () => void
  onConfirmSkip: () => void
}

/** Step 2：Blender 白模走位預演。顯示白模預覽與各鏡運鏡摘要；確認前不得進入成片生成。 */
export default function WhiteboxPreviewPanel({ shots, previewUrl, confirmed, confirmedMode, onRegenerate, onConfirm, onConfirmSkip }: Props) {
  return (
    <section className="pf-card dc-whitebox" aria-label="白模走位預演">
      <div className="pf-section-head">
        <h2>白模走位預演</h2>
        <p>用 Blender 白模確認人物走位、構圖與運鏡節奏；白模只控制走位與運鏡，不代表最終材質。</p>
      </div>
      {previewUrl ? (
        <video className="dc-whitebox-video" src={previewUrl} controls preload="metadata" aria-label="白模走位預覽" />
      ) : (
        <p className="dc-hint" role="status">
          <Clapperboard size={16} aria-hidden /> 目前沒有白模走位影片（後端白模生成尚未提供），下方只顯示分鏡運鏡摘要。
        </p>
      )}
      <ol className="dc-whitebox-shots" aria-label="分鏡運鏡摘要">
        {shots.map((shot) => (
          <li key={shot.id}>
            <strong>#{shot.shot_no}</strong> {shot.narration}
            {shot.visual ? <span> — {shot.visual}</span> : null} <em>{shot.durationSec}s</em>
          </li>
        ))}
      </ol>
      <div className="dc-whitebox-actions">
        <button type="button" className="pf-btn pf-btn-ghost" onClick={onRegenerate}>
          <RefreshCw size={16} aria-hidden /> 重新生成白模
        </button>
        <button type="button" className="pf-btn pf-btn-lime" disabled={!previewUrl} onClick={onConfirm}>
          確認白模走位
        </button>
        <button type="button" className="pf-btn pf-btn-ghost" onClick={onConfirmSkip}>
          此專案不使用白模（改用文字運鏡）
        </button>
      </div>
      <p className={confirmed ? 'dc-lock-state is-locked' : 'dc-lock-state'} role="status">
        {confirmed ? (confirmedMode === 'skipped' ? '已確認：不使用白模，以文字運鏡生成' : '已確認白模走位') : '尚未確認白模走位'}
      </p>
    </section>
  )
}
