import { Cpu, Film, Image as ImageIcon, Mic } from 'lucide-react'
import type { ModelOverview } from '../../lib/modelOptions'
import { loraPurpose, setLoraWeight, toggleLora, type DirectorSettings, type LoraPick } from '../../lib/directorV6'
import { DRAMA_RES_OPTIONS, type DramaAspectRatio, type DramaResolution } from '../../lib/dramaProjectOutputSettings'
import SkillCard from './SkillCard'
import ExtApiCard from './ExtApiCard'
import { ModelCapabilityField, type ModelPanelStatus } from './ModelSettingsPanel'

type LoraState = { image: string[]; video: string[]; status: 'loading' | 'ready' | 'error' }

type Props = {
  overview: ModelOverview
  status: ModelPanelStatus
  error: string | null
  onSelect: (capability: string, optionId: string) => void
  onToggleExtra: (capability: string, optionId: string) => void
  settings: DirectorSettings
  onSettings: (next: DirectorSettings) => void
  loras: LoraState
}

function LoraPicker({ kind, names, picked, status, onChange }: { kind: 'image' | 'video'; names: string[]; picked: LoraPick[]; status: LoraState['status']; onChange: (l: LoraPick[]) => void }) {
  const label = kind === 'image' ? '影像 LoRA' : '影片 LoRA'
  return (
    <fieldset className="dc-lora" data-testid={`lora-${kind}`}>
      <legend>{label}（預設不掛）</legend>
      {status === 'loading' && <p className="dc-hint">載入 LoRA 清單中…</p>}
      {status !== 'loading' && !names.length && <p className="dc-hint">尚無可用{label}。{status === 'error' ? '後端 /loras 未回應，' : ''}放入 LoRA 檔後重新整理即可。</p>}
      {names.map((name) => {
        const on = picked.find((p) => p.name === name)
        const purpose = loraPurpose(name)
        return (
          <div key={name} className={on ? 'dc-lora-row is-on' : 'dc-lora-row'}>
            <label className="dc-lora-name"><input type="checkbox" checked={!!on} onChange={() => onChange(toggleLora(picked, name))} /> <span title={name}>{name}{purpose ? `（${purpose}）` : ''}</span></label>
            {on && <label className="dc-lora-weight">
              <input type="range" min={0} max={2} step={0.05} value={on.weight} aria-label={`${name} 強度`} onChange={(e) => onChange(setLoraWeight(picked, name, Number(e.target.value)))} />
              <output>{on.weight.toFixed(2)}</output>
            </label>}
          </div>
        )
      })}
    </fieldset>
  )
}

/** V6 模型自選設定獨立頁：四張寬敞卡片，文字（Strata）／影像＋LoRA／影片＋LoRA／語音與配樂。 */
export default function ModelsPage({ overview, status, error, onSelect, onToggleExtra, settings, onSettings, loras }: Props) {
  const field = (capKey: string, label?: string) => <ModelCapabilityField capKey={capKey} overview={overview} status={status} onSelect={onSelect} onToggleExtra={onToggleExtra} label={label} />
  return (
    <section className="dc-models-page" aria-label="模型自選設定" data-testid="models-page">
      <p className="dc-models-note" data-model-status={status}>
        {status === 'ready' ? '已連線後端，切換會寫入專案設定。' : status === 'loading' ? '載入模型清單中…' : '後端模型清單暫不可用，顯示預設清單；切換僅在本機生效。'}
        {' '}LoRA 與本地文字模型設定存在本機瀏覽器，出片時一併送出。
      </p>
      {error && <p className="dc-hint" role="alert">{error}</p>}
      <div className="dc-models-cards">
        <article className="dc-model-card" data-testid="strata-settings">
          <h2><Cpu size={18} aria-hidden /> 本地文字模型（Strata / LM Studio / OpenAI 相容）</h2>
          <label className="dc-field">本機 API 位址
            <input data-testid="strata-url" value={settings.textBaseUrl} onChange={(e) => onSettings({ ...settings, textBaseUrl: e.target.value })} placeholder="http://127.0.0.1:1234/v1" />
          </label>
          <label className="dc-field">模型名稱
            <input data-testid="strata-model" value={settings.textModel} onChange={(e) => onSettings({ ...settings, textModel: e.target.value })} placeholder="留空＝使用本地伺服器目前載入的模型" />
          </label>
          {field('llm', '後端腳本 LLM')}
        </article>
        <article className="dc-model-card">
          <h2><ImageIcon size={18} aria-hidden /> 影像模型</h2>
          {field('image', '影像（三視圖）')}
          <LoraPicker kind="image" names={loras.image} picked={settings.imageLoras} status={loras.status} onChange={(imageLoras) => onSettings({ ...settings, imageLoras })} />
        </article>
        <article className="dc-model-card">
          <h2><Film size={18} aria-hidden /> 影片模型（可複選）</h2>
          {field('video', '主影片模型')}
          {/* W4219 漫劇 P1：輸出畫幅與解析度（複用漫劇純函式；隨 DirectorSettings 持久化，重整不遺失）。 */}
          <div className="dc-adv-actions">
            <label className="dc-field">輸出畫幅
              <select data-testid="output-ratio" value={settings.aspectRatio} aria-label="輸出畫幅"
                onChange={(e) => onSettings({ ...settings, aspectRatio: e.target.value as DramaAspectRatio })}>
                <option value="9:16">9:16 豎屏短劇</option>
                <option value="16:9">16:9 橫屏</option>
                <option value="1:1">1:1 方屏</option>
              </select>
            </label>
            <label className="dc-field">解析度
              <select data-testid="output-resolution" value={settings.resolution} aria-label="解析度"
                onChange={(e) => onSettings({ ...settings, resolution: e.target.value as DramaResolution })}>
                {DRAMA_RES_OPTIONS.map((res) => <option key={res} value={res}>{res}</option>)}
              </select>
            </label>
          </div>
          <LoraPicker kind="video" names={loras.video} picked={settings.videoLoras} status={loras.status} onChange={(videoLoras) => onSettings({ ...settings, videoLoras })} />
        </article>
        <article className="dc-model-card">
          <h2><Mic size={18} aria-hidden /> 語音與配樂</h2>
          {field('tts', '語音 TTS')}
          {field('music', '配樂')}
          {field('upscale', '超分')}
        </article>
        <SkillCard />
        <ExtApiCard />
      </div>
    </section>
  )
}
