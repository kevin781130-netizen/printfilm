import { Layers } from 'lucide-react'
import { setLoraWeight, toggleLora, type LoraPick } from '../../lib/directorV6'
import { shotLoraMode, type ShotLoraOverrides } from '../../lib/directorShotLora'

type Props = {
  shotId: string
  shotNo: number
  /** 後端 /loras 的影片可用清單。 */
  names: readonly string[]
  /** 模型頁的全域影片 LoRA（未自訂時這鏡跟隨它）。 */
  global: readonly LoraPick[]
  overrides: ShotLoraOverrides
  /** next 為 null＝恢復跟隨全域；陣列＝自訂（含空陣列＝這鏡不掛）。 */
  onChange: (id: string, next: LoraPick[] | null) => void
}

/** W4301 每鏡 LoRA：預設「跟隨全域」，可改為「自訂」脫離全域單獨調整；狀態以徽章清楚標示。 */
export default function ShotLora({ shotId, shotNo, names, global, overrides, onChange }: Props) {
  const mode = shotLoraMode(shotId, overrides)
  const custom = mode === 'custom'
  const picked: readonly LoraPick[] = custom ? overrides[shotId] : global
  const list = [...new Set([...names, ...picked.map((p) => p.name)])]
  return (
    <details className={custom ? 'dc-shot-lora is-custom' : 'dc-shot-lora'} data-testid="shot-lora" data-mode={mode}>
      <summary>
        <Layers size={14} aria-hidden /> LoRA
        <span className={custom ? 'dc-lora-badge is-custom' : 'dc-lora-badge'} data-testid="shot-lora-badge">
          {custom ? `自訂（${picked.length}）` : `跟隨全域（${picked.length}）`}
        </span>
      </summary>
      <div className="dc-shot-lora-body">
        {custom
          ? <p className="dc-hint">鏡 {shotNo} 使用自己的 LoRA，不受模型頁全域設定影響。</p>
          : <p className="dc-hint">鏡 {shotNo} 目前跟隨模型頁的全域 LoRA；要單獨微調請改為自訂。</p>}
        {!list.length && <p className="dc-hint">尚無可用影片 LoRA。</p>}
        {list.map((name) => {
          const on = picked.find((p) => p.name === name)
          return (
            <div key={name} className={on ? 'dc-lora-row is-on' : 'dc-lora-row'}>
              <label className="dc-lora-name">
                <input type="checkbox" disabled={!custom} checked={!!on} aria-label={`鏡 ${shotNo} ${name}`} onChange={() => onChange(shotId, toggleLora(picked, name))} />
                <span title={name}>{name}</span>
              </label>
              {on && (
                <label className="dc-lora-weight">
                  <input type="range" min={0} max={2} step={0.05} disabled={!custom} value={on.weight} aria-label={`鏡 ${shotNo} ${name} 強度`}
                    onChange={(e) => onChange(shotId, setLoraWeight(picked, name, Number(e.target.value)))} />
                  <output>{on.weight.toFixed(2)}</output>
                </label>
              )}
            </div>
          )
        })}
        {custom
          ? <button type="button" className="dc-chip" data-testid="shot-lora-follow" onClick={() => onChange(shotId, null)}>恢復跟隨全域</button>
          : <button type="button" className="dc-chip" data-testid="shot-lora-custom" onClick={() => onChange(shotId, global.map((l) => ({ ...l })))}>改為自訂此鏡</button>}
      </div>
    </details>
  )
}
