import type { DirectorPlanResult } from '../../api/directorWorkflow'
import { MINIMAX_REF_DEFAULT, MINIMAX_REF_MAX, OUTPUT_MODES, type OutputMode, type WorkflowStageKey, workflowStages, type WorkflowProgress } from '../../lib/directorWorkflow'

type Props = {
  mode: OutputMode
  onMode: (mode: OutputMode) => void
  refCap: number
  onRefCap: (cap: number) => void
  progress: WorkflowProgress
  onApplyRhythm: () => void
  onPlan: () => void
  planStatus: 'idle' | 'loading' | 'failed'
  plan: DirectorPlanResult | null
  refmod: { name: string; strength: number }
  onRefmod: (value: { name: string; strength: number }) => void
  musicUrl: string
  onMusicUrl: (value: string) => void
  onAssemble: () => void
  assembleStatus: 'idle' | 'loading' | 'failed' | 'done'
  canAssemble: boolean
  /** W4131 F2：既有組裝成片位址（/static/…）；無成片為 null。 */
  assembledUrl: string | null
  /** W4131 F2：成片是否過期（組裝後又有新鏡生成）。 */
  assembledStale: boolean
}

const STATE_MARK = { done: '✓', current: '▶', todo: '·' } as const

/** 導演台工作流面板：模式切換（短劇／MV）、五段進度、每鏡參考上限（MiniMax 12–15）。 */
export default function WorkflowModePanel({ mode, onMode, refCap, onRefCap, progress, onApplyRhythm, onPlan, planStatus, plan, refmod, onRefmod, musicUrl, onMusicUrl, onAssemble, assembleStatus, canAssemble, assembledUrl, assembledStale }: Props) {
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
      <div className="dc-model-bar">
        <label className="dc-hint">
          RefMod（選填）{' '}
          <input value={refmod.name} placeholder="已建好的 RefMod 名稱" onChange={(e) => onRefmod({ ...refmod, name: e.target.value })} data-testid="refmod-name" />
        </label>
        <input type="number" min={0.1} max={2} step={0.1} value={refmod.strength} onChange={(e) => onRefmod({ ...refmod, strength: Number(e.target.value) })} aria-label="RefMod 強度" data-testid="refmod-strength" />
      </div>
      <div className="dc-model-bar">
        <button type="button" className="pf-btn pf-btn-ghost" onClick={onPlan} disabled={planStatus === 'loading'} data-testid="plan-shots">
          {planStatus === 'loading' ? '規劃中…' : '預覽每鏡出片請求（不用 GPU）'}
        </button>
      </div>
      <div className="dc-model-bar">
        <label className="dc-hint">
          配樂（選填，/static/ 位址）{' '}
          <input value={musicUrl} placeholder="/static/...mp3" onChange={(e) => onMusicUrl(e.target.value)} data-testid="music-url" />
        </label>
        <button type="button" className="pf-btn pf-btn-ghost" onClick={onAssemble} disabled={!canAssemble || assembleStatus === 'loading'} data-testid="assemble">
          {assembleStatus === 'loading' ? '組裝中…' : `組裝成片（${spec.music === 'lead' ? '音樂主導' : '配樂墊底'}）`}
        </button>
      </div>
      {assembledUrl && (
        <div className="dc-model-bar">
          <a className="pf-btn pf-btn-ghost" href={assembledUrl} target="_blank" rel="noreferrer" data-testid="play-assembled">
            播放成片{assembledStale ? '（過期）' : ''}
          </a>
          {assembledStale && <span className="dc-hint" role="status">成片已過期：組裝後又有鏡頭更新，請重新組裝。</span>}
        </div>
      )}
      {assembleStatus === 'failed' && <p className="dc-hint" role="alert">組裝失敗：確認每一鏡都已生成，配樂位址是否正確。</p>}
      {planStatus === 'failed' && <p className="dc-hint" role="alert">規劃失敗：請確認已選模型與鏡頭，或後端是否可用。</p>}
      {plan && (
        <p className="dc-hint" role="status" data-testid="plan-summary">
          {plan.shots.length} 鏡 · 配樂{plan.music === 'lead' ? '主導' : '墊底'} · 模型 {plan.models.join('、')} · 超出參考上限被略過 {plan.shots.reduce((n, s) => n + s.dropped_refs, 0)} 張
        </p>
      )}
    </section>
  )
}
