import { useRef, useState } from 'react'
import { importSceneGlb } from '../../api/blocking'
import type { BlockingStage } from '../../api/blocking'
import { Clapperboard, RefreshCw } from 'lucide-react'
import type { DirectorShot, WhiteboxMode } from '../../lib/directorConsole'

type Props = {
  projectId?: number
  shots: DirectorShot[]
  stages?: BlockingStage[]
  canGenerate?: boolean
  /** 白模走位影片網址；後端尚無白模 API 時為 null，面板如實顯示缺口。 */
  previewUrl: string | null
  confirmed: boolean
  confirmedMode: WhiteboxMode | null
  onOpenLive?: (shot: DirectorShot) => Promise<void>
  onRegenerate: () => void
  onConfirm: () => void
  onConfirmSkip: () => void
  /** 預覽請求狀態；error 時 errorText 為可顯示訊息（不含本機路徑）。 */
  status?: 'idle' | 'loading' | 'error'
  errorText?: string | null
  /** 預覽是否與目前分鏡一致；不一致（過期）時不得確認。預設 true 以相容舊呼叫。 */
  previewCurrent?: boolean
}

/** Step 2：Blender 白模走位預演。顯示白模預覽與各鏡運鏡摘要；確認前不得進入成片生成。 */
export default function WhiteboxPreviewPanel({ projectId, shots, previewUrl, confirmed, confirmedMode, onRegenerate, onOpenLive, onConfirm, onConfirmSkip, status = 'idle', errorText = null, previewCurrent = false, stages = [], canGenerate = true }: Props) {
  const glbInput = useRef<HTMLInputElement>(null)
  const [glbBusy, setGlbBusy] = useState(false)
  const [glbStatus, setGlbStatus] = useState('')
  const uploadGlb = async (file: File) => {
    if (projectId == null) return
    setGlbBusy(true)
    setGlbStatus('')
    try {
      const result = await importSceneGlb(projectId, file)
      if (!result.ok || !result.validation) throw new Error('匯入回應不完整')
      const { sha256, size_bytes } = result.validation
      setGlbStatus(`OK · ${size_bytes} bytes · SHA-256 ${sha256}`)
    } catch {
      setGlbStatus('GLB 匯入失敗')
    } finally {
      setGlbBusy(false)
    }
  }
  const [engine, setEngine] = useState<'blender' | 'live'>('blender')
  const [shotId, setShotId] = useState('')
  const [opening, setOpening] = useState(false)
  const [liveError, setLiveError] = useState('')
  const selected = shots.find((shot) => shot.id === shotId) ?? shots[0]
  return (
    <section className="pf-card dc-whitebox" aria-label="白模走位預演">
      <div className="pf-section-head">
        <h2>白模走位預演</h2>
        <p>用 Blender 白模確認人物走位、構圖與運鏡節奏；白模只控制走位與運鏡，不代表最終材質。</p>
      </div>
      <div className="dc-whitebox-actions" role="group" aria-label="白模引擎">
        <button type="button" className={engine === 'blender' ? 'pf-btn pf-btn-lime' : 'pf-btn pf-btn-ghost'} aria-pressed={engine === 'blender'} onClick={() => setEngine('blender')}>Blender</button>
        <button type="button" className={engine === 'live' ? 'pf-btn pf-btn-lime' : 'pf-btn pf-btn-ghost'} aria-pressed={engine === 'live'} onClick={() => setEngine('live')}>用小工具</button>
      </div>
      {projectId != null && (
        <div className="dc-whitebox-actions">
          <input ref={glbInput} type="file" accept=".glb" hidden onChange={(event) => {
            const file = event.currentTarget.files?.[0]
            event.currentTarget.value = ''
            if (file) void uploadGlb(file)
          }} />
          <button type="button" className="pf-btn pf-btn-ghost" disabled={glbBusy}
            onClick={() => glbInput.current?.click()}>{glbBusy ? '匯入中…' : '匯入 GLB'}</button>
          {glbStatus && <p role="status" className="dc-hint" style={{ overflowWrap: 'anywhere' }}>{glbStatus}</p>}
        </div>
      )}
      {engine === 'live' ? (
        <div className="dc-whitebox-actions">
          <select aria-label="小工具分鏡" value={selected?.id ?? ''} onChange={(event) => setShotId(event.target.value)}>
            {!selected && <option value="">沒有已選鏡頭</option>}
            {shots.map((shot) => <option key={shot.id} value={shot.id}>鏡 {shot.shot_no}</option>)}
          </select>
          <button type="button" className="pf-btn pf-btn-lime" disabled={!selected || !onOpenLive || opening} onClick={() => {
            if (!selected || !onOpenLive) return
            setOpening(true)
            setLiveError('')
            void onOpenLive(selected).catch((error: unknown) => {
              setLiveError(error instanceof Error ? error.message : '開啟小工具失敗')
            }).finally(() => setOpening(false))
          }}>開啟小工具</button>
          <p className="dc-hint">匯出後，回分鏡的「帶入白模」選取影片。</p>
          {liveError && <p role="alert" className="dc-hint dc-error">{liveError}</p>}
        </div>
      ) : <>
      <p className="dc-hint">依已選分鏡生成逐鏡站位與機位，送出前會先儲存工作台。</p>
      {status === 'error' && errorText ? <p className="dc-hint dc-error" role="alert">{errorText}</p> : null}
      {status === 'loading' ? <p className="dc-hint" role="status">白模預演生成中（CPU 渲染，請稍候）…</p> : null}
      {previewUrl && !previewCurrent ? <p className="dc-hint" role="status">分鏡已變更，下方預覽已過期；請重新生成後再確認。</p> : null}
      {previewUrl ? (
        <video className="dc-whitebox-video" src={previewUrl} controls preload="metadata" aria-label="白模走位預覽" />
      ) : (
        <p className="dc-hint" role="status">
          <Clapperboard size={16} aria-hidden /> 目前沒有白模走位影片，請按「生成白模預演」；下方先顯示分鏡運鏡摘要。
        </p>
      )}
      <ol className="dc-whitebox-shots" aria-label="分鏡運鏡摘要">
        {shots.map((shot) => {
          const stage = stages.find(({ shot_id }) => shot_id === shot.id)
          return (
          <li key={shot.id}>
            <strong>#{shot.shot_no}</strong> {shot.narration}
            {shot.visual ? <span> — {shot.visual}</span> : null} <em>{shot.durationSec}s</em>
            {stage && previewCurrent && <small>｜{stage.shot_size} · {stage.lens_mm} mm · 幀 {stage.start_frame}–{stage.end_frame}｜走位 {stage.characters.join('、')}{stage.focus ? `｜焦點 ${stage.focus}` : ''}</small>}
          </li>
        )})}
      </ol>
      {previewUrl && previewCurrent && status === 'idle' && (
        <p className="dc-hint">確認前請看片檢查腳底有無滑步、人物與道具有無穿模，以及走路時是否對側擺臂。</p>
      )}
      <div className="dc-whitebox-actions">
        <button type="button" className="pf-btn pf-btn-ghost" disabled={!canGenerate || status === 'loading'} onClick={onRegenerate}>
          <RefreshCw size={16} aria-hidden /> {previewUrl ? '重新生成白模' : '生成白模預演'}
        </button>
        <button type="button" className="pf-btn pf-btn-lime" disabled={!previewUrl || !previewCurrent || status === 'loading'} onClick={onConfirm}>
          確認白模走位
        </button>
        <button type="button" className="pf-btn pf-btn-ghost" onClick={onConfirmSkip}>
          此專案不使用白模（改用文字運鏡）
        </button>
      </div>
      <p className={confirmed ? 'dc-lock-state is-locked' : 'dc-lock-state'} role="status">
        {confirmed ? '已確認白模走位' : confirmedMode === 'skipped' ? '使用文字運鏡，白模仍未確認' : '尚未確認白模走位'}
      </p>
      </>}
    </section>
  )
}
