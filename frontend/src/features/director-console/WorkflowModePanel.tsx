import { MINIMAX_REF_DEFAULT, MINIMAX_REF_MAX, OUTPUT_MODES, type OutputMode, type WorkflowStageKey, workflowStages, type WorkflowProgress } from '../../lib/directorWorkflow'

type Props = {
  mode: OutputMode
  onMode: (mode: OutputMode) => void
  refCap: number
  onRefCap: (cap: number) => void
  progress: WorkflowProgress
  onApplyRhythm: () => void
}

const STATE_MARK = { done: '✓', current: '▶', todo: '·' } as const

/** 導演台工作流面板：模式切換（短劇／MV）、五段進度、每鏡參考上限（MiniMax 12–15）。 */
export default function WorkflowModePanel({ mode, onMode, refCap, onRefCap, progress, onApplyRhythm }: Props) {
  const spec = OUTPUT_MODES[mode]
  const stages = workflowStages(progress)
  return (
    <section className="pf-card dc-workflow" aria-label="導演台工作流" data-testid="workflow-panel">
      <div className="pf-section-head">
        <h2>導演台工作流</h2>
        <p>{spec.hint}</p>
      </div>
      <div role="radiogroup" aria-label="產出模式" className="dc-model-bar">
        {(Object.keys(OUTPUT_MODES) as OutputMode[]).map((key) => (
          <label key={key}>
            <input type="radio" name="dc-output-mode" value={key} checked={mode === key} onChange={() => onMode(key)} data-testid={`mode-${key}`} /> {OUTPUT_MODES[key].label}
          </label>
        ))}
        <button type="button" className="pf-btn pf-btn-ghost" onClick={onApplyRhythm} data-testid="apply-rhythm">
          套用 {spec.minSec}–{spec.maxSec} 秒節奏
        </button>
      </div>
      <ol className="dc-card-list" aria-label="工作流階段">
        {stages.map((stage) => (
          <li key={stage.key} data-stage={stage.key satisfies WorkflowStageKey} data-state={stage.state} aria-current={stage.state === 'current' ? 'step' : undefined}>
            {STATE_MARK[stage.state]} {stage.label}
          </li>
        ))}
      </ol>
      <label className="dc-hint">
        每鏡參考圖上限（角色鎖臉圖優先）{' '}
        <select value={refCap} onChange={(e) => onRefCap(Number(e.target.value))} data-testid="ref-cap">
          {[MINIMAX_REF_DEFAULT, 13, 14, MINIMAX_REF_MAX].map((n) => (
            <option key={n} value={n}>{n} 張</option>
          ))}
        </select>
      </label>
    </section>
  )
}
