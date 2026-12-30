import type { DirectorPlanResult } from '../../api/directorWorkflow'
import { OUTPUT_MODES, type OutputMode, type WorkflowStageKey, workflowStages, type WorkflowProgress } from '../../lib/directorWorkflow'

type Props = {
  mode: OutputMode
  progress: WorkflowProgress
  onApplyRhythm: () => void
  onPlan: () => void
  planStatus: 'idle' | 'loading' | 'failed'
  plan: DirectorPlanResult | null
  onAssemble: () => void
  assembleStatus: 'idle' | 'loading' | 'failed' | 'done'
  canAssemble: boolean
  assembledUrl?: string | null
  assembledStale?: boolean
  /** 各鏡目前狀態（鏡號 → 是否已有成果），用於逐鏡清單。 */
  shotRows?: { shotNo: number; title: string; ready: boolean }[]
  /** W4144：動作按鈕已移到底部全局出片列，這裡只留進度與成片播放器。 */
  hideActions?: boolean
}

const STATE_MARK = { done: '✓', current: '▶', todo: '·' } as const
const STATE_TEXT = { done: '完成', current: '進行中', todo: '待處理' } as const

/** 步驟 4：出片進度、乾跑預覽、逐鏡狀態、組裝與內嵌成片播放器。 */
export default function WorkflowModePanel({ mode, progress, onApplyRhythm, onPlan, planStatus, plan, onAssemble, assembleStatus, canAssemble, assembledUrl, assembledStale, shotRows, hideActions }: Props) {
  const spec = OUTPUT_MODES[mode]
  const stages = workflowStages(progress)
  return (
    <section className="pf-card dc-workflow" aria-label="導演台工作流" data-testid="workflow-panel">
      <div className="pf-section-head">
        <h2>出片進度</h2>
        <p>{spec.label}：{spec.hint}</p>
      </div>
      <ol className="dc-stage-list" aria-label="工作流階段">
        {stages.map((stage) => (
          <li key={stage.key} data-stage={stage.key satisfies WorkflowStageKey} data-state={stage.state} aria-current={stage.state === 'current' ? 'step' : undefined}>
            <span className="dc-stage-mark" aria-hidden>{STATE_MARK[stage.state]}</span>
            <span className="dc-stage-name">{stage.label}</span>
            <span className="dc-stage-state">{STATE_TEXT[stage.state]}</span>
          </li>
        ))}
      </ol>
      {shotRows && shotRows.length > 0 && (
        <ul className="dc-shot-status" aria-label="每鏡狀態" data-testid="shot-status">
          {shotRows.map((row) => (
            <li key={row.shotNo} data-ready={row.ready}>
              <span className="dc-shot-status-no">鏡 {String(row.shotNo).padStart(2, '0')}</span>
              <span className="dc-shot-status-title">{row.title}</span>
              <span className={row.ready ? 'dc-pill is-ok' : 'dc-pill'}>{row.ready ? '已生成' : '待生成'}</span>
            </li>
          ))}
        </ul>
      )}
      {!hideActions && (
        <div className="dc-actions">
          <button type="button" className="pf-btn pf-btn-ghost" onClick={onApplyRhythm} data-testid="apply-rhythm">
            套用 {spec.minSec}–{spec.maxSec} 秒節奏
          </button>
          <button type="button" className="pf-btn pf-btn-ghost" onClick={onPlan} disabled={planStatus === 'loading'} data-testid="plan-shots">
            {planStatus === 'loading' ? '規劃中…' : '乾跑預覽每鏡請求（不用 GPU）'}
          </button>
          <button type="button" className="pf-btn pf-btn-lime" onClick={onAssemble} disabled={!canAssemble || assembleStatus === 'loading'} data-testid="assemble">
            {assembleStatus === 'loading' ? '組裝中…' : '組裝成片'}
          </button>
        </div>
      )}
      {!canAssemble && assembleStatus !== 'loading' && <p className="dc-note">要等每一個選用的鏡頭都生成後才能組裝。</p>}
      {assembleStatus === 'failed' && <p className="dc-note is-error" role="alert">組裝失敗：確認每一鏡都已生成，配樂位址是否正確。</p>}
      {planStatus === 'failed' && <p className="dc-note is-error" role="alert">規劃失敗：請確認已選模型與鏡頭，或後端是否可用。</p>}
      {plan && (
        <p className="dc-note" role="status" data-testid="plan-summary">
          {plan.shots.length} 鏡 · 配樂{plan.music === 'lead' ? '主導' : '墊底'} · 模型 {plan.models.join('、')} · 超出參考上限被略過 {plan.shots.reduce((n, s) => n + s.dropped_refs, 0)} 張
        </p>
      )}
      {assembledUrl && (
        <div className="dc-player" data-testid="assembled-player">
          <h3>成片預覽{assembledStale ? '（過期）' : ''}</h3>
          {assembledStale && <p className="dc-note is-error" role="status">成片已過期：組裝後又有鏡頭更新，請重新組裝。</p>}
          <video src={assembledUrl} controls preload="metadata" aria-label="成片預覽" />
          <div className="dc-actions">
            <a className="pf-btn pf-btn-ghost" href={assembledUrl} target="_blank" rel="noreferrer" data-testid="play-assembled">
              播放成片{assembledStale ? '（過期）' : ''}
            </a>
            <a className="pf-btn pf-btn-ghost" href={assembledUrl} download data-testid="download-assembled">下載成片</a>
          </div>
        </div>
      )}
    </section>
  )
}
