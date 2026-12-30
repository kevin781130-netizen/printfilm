import { Settings2 } from 'lucide-react'
import { MODEL_CAPABILITIES, effectiveSelection, selectedIdsOf, type ModelOverview } from '../../lib/modelOptions'

export type ModelPanelStatus = 'loading' | 'ready' | 'fallback' | 'saving'

type Props = {
  overview: ModelOverview
  status: ModelPanelStatus
  error: string | null
  onSelect: (capability: string, optionId: string) => void
  /** 勾選／取消主模型之外的額外模型（複選）。 */
  onToggleExtra: (capability: string, optionId: string) => void
}

const STATUS_TEXT: Record<ModelPanelStatus, string> = {
  loading: '載入模型清單中…',
  ready: '已連線後端，切換會寫入專案設定',
  fallback: '後端模型清單暫不可用，顯示預設清單；切換僅在本機預覽、未儲存',
  saving: '儲存中…',
}

/** 模型自選設定：六大能力各有一個主模型下拉，另可勾選多個額外模型；不可用的選項顯示但不可選。 */
export default function ModelSettingsPanel({ overview, status, error, onSelect, onToggleExtra }: Props) {
  return (
    <aside className="pf-card dc-models" aria-label="模型自選設定">
      <div className="pf-section-head">
        <h2>
          <Settings2 size={16} aria-hidden /> 模型自選設定
        </h2>
        <p data-model-status={status}>{STATUS_TEXT[status]}</p>
      </div>
      {error && (
        <p className="dc-hint" role="alert">
          {error}
        </p>
      )}
      <div className="dc-models-grid">
        {MODEL_CAPABILITIES.map((meta) => (
          <ModelCapabilityField key={meta.key} capKey={meta.key} overview={overview} status={status} onSelect={onSelect} onToggleExtra={onToggleExtra} />
        ))}
      </div>
    </aside>
  )
}

/** 單一能力：主模型下拉＋其他可用模型複選。V6 模型頁與舊面板共用。 */
export function ModelCapabilityField({ capKey, overview, status, onSelect, onToggleExtra, label }: {
  capKey: string; overview: ModelOverview; status: ModelPanelStatus
  onSelect: (capability: string, optionId: string) => void; onToggleExtra: (capability: string, optionId: string) => void; label?: string
}) {
  const found = MODEL_CAPABILITIES.find((m) => m.key === capKey)
  if (!found) return null
  const meta = { ...found, label: label ?? found.label }
  const cap = overview.capabilities.find((item) => item.capability === meta.key)
  if (!cap) return null
  const eff = effectiveSelection(cap)
  const extras = new Set(selectedIdsOf(cap))
  const busy = status === 'loading' || status === 'saving'
  return (
    <div key={meta.key} className="dc-model-cap">
    <label className="dc-label">
      {meta.label}
      <select
        value={eff.id ?? ''}
        disabled={status === 'loading' || status === 'saving'}
        onChange={(event) => onSelect(meta.key, event.target.value)}
        data-capability={meta.key}
      >
        {cap.options.map((opt) => (
  <option key={opt.id} value={opt.id} disabled={!opt.available}>
    {opt.name}
    {opt.available ? '' : `（${opt.note || '不可用'}）`}
  </option>
        ))}
      </select>
      {eff.isDefault && <small>預設</small>}
    </label>
    {cap.options.some((opt) => opt.available && opt.id !== eff.id) && (
      <fieldset className="dc-model-extra" disabled={busy}>
        <legend>同時使用（可複選）</legend>
        {cap.options
  .filter((opt) => opt.available && opt.id !== eff.id)
  .map((opt) => (
    <label key={opt.id} className="dc-model-extra-item">
      <input
        type="checkbox"
        data-capability-extra={meta.key}
        checked={extras.has(opt.id)}
        onChange={() => onToggleExtra(meta.key, opt.id)}
      />{' '}
      {opt.name}
    </label>
  ))}
      </fieldset>
    )}
    </div>
  )
}
