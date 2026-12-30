import { MINIMAX_REF_DEFAULT, MINIMAX_REF_MAX, type RefMod } from '../../lib/directorWorkflow'

type Props = {
  refCap: number
  onRefCap: (cap: number) => void
  refmod: RefMod
  onRefmod: (value: RefMod) => void
  /** 目前會送出的角色鎖臉參考張數（來自三視圖或 status）。 */
  lockedRefCount: number
}

const CAPS = Array.from({ length: MINIMAX_REF_MAX }, (_, i) => i + 1)

/** 步驟 2 的參考設定：每鏡參考圖上限（1–15，預設 12）與 RefMod。 */
export default function CastLockPanel({ refCap, onRefCap, refmod, onRefmod, lockedRefCount }: Props) {
  return (
    <section className="pf-card dc-cast" aria-label="鎖臉參考設定" data-testid="cast-lock-panel">
      <div className="pf-section-head">
        <h2>鎖臉參考設定</h2>
        <p>每一鏡都會帶上角色參考圖，角色圖永遠排在最前面，不會被其他參考擠掉。</p>
      </div>
      <p className="dc-note" data-testid="locked-ref-count">目前可用的角色參考圖：{lockedRefCount} 張</p>
      <div className="dc-field-row">
        <label className="dc-field">
          <span className="dc-field-label">每鏡參考圖上限</span>
          <select value={refCap} onChange={(e) => onRefCap(Number(e.target.value))} data-testid="ref-cap">
            {CAPS.map((n) => (
              <option key={n} value={n}>{n} 張{n === MINIMAX_REF_DEFAULT ? '（預設）' : ''}</option>
            ))}
          </select>
        </label>
        <label className="dc-field">
          <span className="dc-field-label">RefMod 名稱（選填）</span>
          <input value={refmod.name} placeholder="已建好的 RefMod 名稱" onChange={(e) => onRefmod({ ...refmod, name: e.target.value })} data-testid="refmod-name" />
        </label>
        <label className="dc-field dc-field-narrow">
          <span className="dc-field-label">強度（0.1–2）</span>
          <input type="number" min={0.1} max={2} step={0.1} value={refmod.strength} onChange={(e) => onRefmod({ ...refmod, strength: Number(e.target.value) })} data-testid="refmod-strength" />
        </label>
      </div>
    </section>
  )
}
