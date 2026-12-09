import { ArrowDown, ArrowUp } from 'lucide-react'
import { MAX_LORAS, moveLora, setLoraEnabled, setLoraWeight, toggleLora, type LoraChoice, type LoraSelection } from '../loraSelections'

/** 多 LoRA 選單：勾選加入、上下調整注入順序、逐一停用、調整權重；不相容項目標示原因且不可派發。 */
export function LoraPicker({ options, selections, onChange, onDone }: {
  options: LoraChoice[]; selections: LoraSelection[]; onChange: (next: LoraSelection[]) => void; onDone: () => void
}) {
  // 已選的依順序排在最上方，未選的在後面
  const ordered = [...selections.map((s) => options.find((o) => o.id === s.id)).filter((o): o is LoraChoice => !!o), ...options.filter((o) => !selections.some((s) => s.id === o.id))]
  const anyDispatchable = options.some((o) => o.dispatchable)
  return (
    <div className="pf-lora-picker">
      {ordered.map((option) => {
        const index = selections.findIndex((item) => item.id === option.id)
        const selected = index >= 0 ? selections[index] : undefined
        const enabled = selected?.enabled !== false
        return (
          <article key={option.id} data-testid={`lora-${option.id}`} className={selected && !enabled ? 'is-disabled' : undefined}>
            <label className="pf-lora-option">
              <input type="checkbox" checked={!!selected} disabled={!option.configurable && !selected} aria-label={`選用 ${option.name}`}
                onChange={(event) => onChange(toggleLora(selections, option.id, event.target.checked))} />
              <span><b>{selected ? `${index + 1}. ` : ''}{option.name}</b>
                <small>{option.dispatchable ? '已驗證可注入 Workflow' : option.configurable ? `可保存設定；尚不能派發（${option.dispatch_blocker || '未驗證'}）` : option.selection_blocker || '目前不可選用'}</small></span>
            </label>
            {selected ? (
              <div className="pf-lora-controls">
                <label className="pf-lora-weight">權重 <input type="range" min="0" max="2" step="0.05" value={selected.weight} disabled={!enabled} aria-label={`${option.name} 權重`}
                  onChange={(event) => onChange(setLoraWeight(selections, option.id, Number(event.target.value)))} /><output>{selected.weight.toFixed(2)}</output></label>
                <span className="pf-lora-actions">
                  <button type="button" aria-label={`${option.name} 往前`} disabled={index === 0} onClick={() => onChange(moveLora(selections, option.id, -1))}><ArrowUp size={13} /></button>
                  <button type="button" aria-label={`${option.name} 往後`} disabled={index === selections.length - 1} onClick={() => onChange(moveLora(selections, option.id, 1))}><ArrowDown size={13} /></button>
                  <label><input type="checkbox" checked={enabled} onChange={(event) => onChange(setLoraEnabled(selections, option.id, event.target.checked))} /> 啟用</label>
                </span>
              </div>
            ) : null}
          </article>
        )
      })}
      <p>{anyDispatchable ? `LoRA 依上方順序逐一注入本機 ComfyUI Workflow（最多 ${MAX_LORAS} 個）；權重為模型強度（0～2）。停用的項目保留設定但不注入。` : '目前模型的 Workflow 或 Runtime 尚未驗證可注入 LoRA；設定可保存，但不會派發生成任務。'}</p>
      <button type="button" onClick={onDone}>完成</button>
    </div>
  )
}
