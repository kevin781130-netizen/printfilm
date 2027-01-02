import { AlertCircle, Check, Cpu, Film, Image as ImageIcon, Loader2, Mic, RotateCw, type LucideIcon } from 'lucide-react'
import { SAVE_STATE_LABEL, type ModuleSaveState } from '../../lib/modelModuleSave'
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
  loraStatus?: "saving" | "saved" | "error" | "dirty"
  onSaveModule?: (capability: string) => void
  moduleStatus?: (capability: string) => ModuleSaveState
  /** W4364：該模組上次儲存失敗的完整說明（哪一步、HTTP 狀態、後端原因）。 */
  moduleError?: (capability: string) => string | null
  /** 任一模組儲存中：其他模組按鈕先鎖住，避免同時送出造成 revision 衝突。 */
  savingAny?: boolean
}

const UNAVAILABLE_TIP = '後端模型清單不可用（專案不存在或後端未連線），目前無法儲存。'

/** 模組標題列：標題｜狀態徽章｜儲存鈕；失敗時下方一行顯示真實原因，按鈕變「重試」。 */
function ModuleBar({ k, title, Icon, sub, state, error, savingAny, onSave }: { k: string; title: string; Icon?: LucideIcon; sub?: boolean; state: ModuleSaveState; error: string | null; savingAny: boolean; onSave?: (k: string) => void }) {
  const Title = sub ? 'h3' : 'h2'
  const busy = state === 'saving'
  return <>
    <div className={sub ? 'dc-module-bar is-sub' : 'dc-module-bar'} data-testid={`model-module-${k}`} data-state={state}>
      <Title className="dc-module-title">{Icon && <Icon size={sub ? 15 : 18} aria-hidden />}{title}</Title>
      <span className={`dc-save-pill is-${state}`} role="status" aria-live="polite" data-testid={`model-save-status-${k}`} title={state === 'unavailable' ? UNAVAILABLE_TIP : undefined}>
        {busy ? <Loader2 size={12} className="dc-spin" aria-hidden /> : state === 'saved' ? <Check size={12} aria-hidden /> : state === 'error' ? <AlertCircle size={12} aria-hidden /> : <i aria-hidden />}
        {SAVE_STATE_LABEL[state]}
      </span>
      {onSave && <button type="button" className={`dc-save-btn is-${state}`} data-testid={`save-model-${k}`}
        disabled={state === 'unavailable' || state === 'saved' || savingAny} title={state === 'unavailable' ? UNAVAILABLE_TIP : undefined}
        onClick={() => onSave(k)}>
        {state === 'error' ? <><RotateCw size={13} aria-hidden /> 重試</> : busy ? '儲存中…' : '儲存此模組'}
      </button>}
    </div>
    {state === 'error' && error && <p className="dc-module-error" role="alert" data-testid={`model-save-error-${k}`}>{error}</p>}
  </>
}

function LoraPicker({ kind, names, picked, status, disabled, onChange }: { kind: 'image' | 'video'; names: string[]; picked: LoraPick[]; disabled?: boolean; status: LoraState['status']; onChange: (l: LoraPick[]) => void }) {
  const label = kind === 'image' ? '影像 LoRA' : '影片 LoRA'
  return (
    <fieldset disabled={disabled} className="dc-lora" data-testid={`lora-${kind}`}>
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
export default function ModelsPage({ overview, status, error, onSelect, onToggleExtra, settings, onSettings, loras, loraStatus, onSaveModule, moduleStatus, moduleError, savingAny = false }: Props) {
  const field = (capKey: string, label?: string) => <ModelCapabilityField capKey={capKey} overview={overview} status={status} onSelect={onSelect} onToggleExtra={onToggleExtra} label={label} />
  const fallbackState: ModuleSaveState = status === 'ready' || status === 'saving' ? 'unset' : 'unavailable'
  const bar = (k: string, title: string, Icon?: LucideIcon, sub = false) => <ModuleBar k={k} title={title} Icon={Icon} sub={sub}
    state={moduleStatus?.(k) ?? fallbackState} error={moduleError?.(k) ?? null} savingAny={savingAny} onSave={onSaveModule} />
  return (
    <section className="dc-models-page" aria-label="模型自選設定" data-testid="models-page">
      <p className="dc-models-note" data-model-status={status}>
        {status === 'ready' || status === 'saving' ? '已連線後端，每個模組各自儲存。' : status === 'loading' ? '載入模型清單中…' : '後端模型清單暫不可用，顯示預設清單；切換僅在本機生效。'}
        {' '}影片 LoRA 依專案已儲存設定派發。影像 LoRA 可儲存，目前影像請求未接線。
      </p>
      {error && <p className="dc-hint" role="alert">{error}</p>}
      <div className="dc-models-cards">
        <article className="dc-model-card" data-testid="strata-settings">
          {bar('llm', '本地文字模型（Strata / LM Studio / OpenAI 相容）', Cpu)}
          <label className="dc-field">本機 API 位址
            <input data-testid="strata-url" value={settings.textBaseUrl} onChange={(e) => onSettings({ ...settings, textBaseUrl: e.target.value })} placeholder="http://127.0.0.1:1234/v1" />
          </label>
          <label className="dc-field">模型名稱
            <input data-testid="strata-model" value={settings.textModel} onChange={(e) => onSettings({ ...settings, textModel: e.target.value })} placeholder="留空＝使用本地伺服器目前載入的模型" />
          </label>
          <p className="dc-hint">本機 API 位址保留於瀏覽器。</p>
          {field('llm', '後端腳本 LLM')}
        </article>
        <article className="dc-model-card">
          {bar('image', '影像模型', ImageIcon)}
          {field('image', '影像（三視圖）')}
          <LoraPicker disabled={loraStatus === 'saving' && !!onSaveModule} kind="image" names={loras.image} picked={settings.imageLoras} status={loras.status} onChange={(imageLoras) => onSettings({ ...settings, imageLoras })} />
        </article>
        <article className="dc-model-card">
          {bar('video', '影片模型（可複選）', Film)}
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
          <LoraPicker disabled={loraStatus === 'saving' && !!onSaveModule} kind="video" names={loras.video} picked={settings.videoLoras} status={loras.status} onChange={(videoLoras) => onSettings({ ...settings, videoLoras })} />
        </article>
        <article className="dc-model-card">
          <h2 className="dc-module-group"><Mic size={18} aria-hidden /> 語音與配樂</h2>
          <div className="dc-module-sub">
            {bar('tts', '語音 TTS', undefined, true)}
            {field('tts', '選擇模型')}
          </div>
          <div className="dc-module-sub">
            {bar('music', '配樂', undefined, true)}
            {field('music', '選擇模型')}
            <p className="dc-hint">可儲存；導演台尚未接配樂生成。</p>
          </div>
          <div className="dc-module-sub">
            {bar('upscale', '超分', undefined, true)}
            {field('upscale', '選擇模型')}
            <p className="dc-hint">可儲存；導演台尚未接超分生成。</p>
          </div>
        </article>
        <SkillCard />
        <ExtApiCard />
      </div>
    </section>
  )
}
