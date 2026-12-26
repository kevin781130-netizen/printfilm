import { Settings2 } from 'lucide-react'
import { MODEL_CAPABILITIES, effectiveSelection, type ModelOverview } from '../../lib/modelOptions'

export type ModelPanelStatus = 'loading' | 'ready' | 'fallback' | 'saving'

type Props = {
  overview: ModelOverview
  status: ModelPanelStatus
  error: string | null
  onSelect: (capability: string, optionId: string) => void
}

const STATUS_TEXT: Record<ModelPanelStatus, string> = {
  loading: '載入模型清單中…',
  ready: '已連線後端，切換會寫入專案設定',
  fallback: '後端模型清單暫不可用，顯示預設清單；切換僅在本機預覽、未儲存',
  saving: '儲存中…',
}

/** 模型自選設定：六大能力的下拉切換；不可用的選項顯示但不可選。 */
export default function ModelSettingsPanel({ overview, status, error, onSelect }: Props) {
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
        {MODEL_CAPABILITIES.map((meta) => {
          const cap = overview.capabilities.find((item) => item.capability === meta.key)
          if (!cap) return null
          const eff = effectiveSelection(cap)
          return (
            <label key={meta.key} className="dc-label">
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
          )
        })}
      </div>
    </aside>
  )
}
