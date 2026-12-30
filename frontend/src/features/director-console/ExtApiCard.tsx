import { useState } from 'react'
import { EXT_API_DEFAULT, loadExtApi, saveExtApi, type ExtApi } from '../../lib/directorV12'

const store = () => { try { return typeof localStorage === 'undefined' ? null : localStorage } catch { return null } }

/** W4184：外部影片 API 預留（Seedance／可靈等）。只存本機 localStorage、預設停用，絕不送 Printfilm 後端。 */
export default function ExtApiCard() {
  const [v, setV] = useState<ExtApi>(() => loadExtApi(store()) ?? EXT_API_DEFAULT)
  const set = (patch: Partial<ExtApi>) => setV((cur) => { const next = { ...cur, ...patch }; saveExtApi(store(), next); return next })
  return (
    <details className="pf-card dc-model-card dc-ext-api" data-testid="ext-api">
      <summary>外部影片 API 預留（選填・本機保存）</summary>
      <p className="dc-note">僅本機保存，預設停用；API Key 只存在這台電腦的瀏覽器，不會上傳。</p>
      <label className="dc-ext-toggle"><input type="checkbox" data-testid="ext-api-enabled" checked={v.enabled} onChange={(e) => set({ enabled: e.target.checked })} /> 啟用（目前僅保存設定，尚未接入出片）</label>
      <div className="dc-ext-grid">
        <label className="dc-field">供應商<input data-testid="ext-api-provider" placeholder="例如：Seedance、可靈" value={v.provider} maxLength={40} onChange={(e) => set({ provider: e.target.value })} /></label>
        <label className="dc-field">Base URL<input data-testid="ext-api-base" placeholder="https://…" value={v.baseUrl} maxLength={300} onChange={(e) => set({ baseUrl: e.target.value })} /></label>
        <label className="dc-field">API Key<input data-testid="ext-api-key" type="password" autoComplete="off" value={v.apiKey} maxLength={300} onChange={(e) => set({ apiKey: e.target.value })} /></label>
      </div>
    </details>
  )
}
