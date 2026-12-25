import { useEffect, useMemo, useRef, useState } from 'react'
import { AlertTriangle, RefreshCw, RotateCw, Scan, ShieldCheck } from 'lucide-react'
import {
  BACKEND_NO_TURNAROUND_API,
  NO_CHARACTER_ASSET,
  TURNAROUND_VIEW_KEYS,
  approvalReducer,
  createLoadGuard,
  describeEstimateGap,
  idleApproval,
  type ApprovalAction,
  type ApprovalState,
  type TurnaroundLoadResult,
} from './turnaroundContract'
import { estimateRegeneration, loadTurnaround } from './turnaroundApi'

type Props = {
  projectId: number | null
  locked: boolean
  onToggleLock: () => void
}

const LOAD_TIMEOUT_MS = 15_000
const REGEN_DURATION_SEC = 5
/** 圖像重生目前沒有可用的模型 ID（後端估價亦不支援 t2i）；不得虛造模型。 */
const REGEN_MODEL_ID = ''

const GAP_TEXT: Record<string, string> = {
  [BACKEND_NO_TURNAROUND_API]:
    '後端目前沒有可回傳三視圖／視圖圖的 API；本頁只顯示可用的角色資產，不虛構正面／側面／背面。',
  [NO_CHARACTER_ASSET]: '此專案尚無角色素材，無法顯示三視圖。',
}

function reasonText(slot: { reason: string | null }): string {
  return slot.reason ?? '後端未提供此視圖'
}

export default function TurnaroundPreviewPanel({ projectId, locked, onToggleLock }: Props) {
  const [result, setResult] = useState<TurnaroundLoadResult | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [selectedAssetId, setSelectedAssetId] = useState<string | null>(null)
  const [approvals, setApprovals] = useState<Record<string, ApprovalState>>({})
  const [confirmed, setConfirmed] = useState(false)
  const [broken, setBroken] = useState<Record<string, boolean>>({})
  // 最新請求守衛：只接受最新一次 load 的結果，舊請求晚到不得覆蓋新專案。
  const loadGuard = useRef(createLoadGuard())

  const load = async (id: number) => {
    const token = loadGuard.current.next()
    setLoading(true)
    setError(null)
    try {
      const next = await loadTurnaround(id)
      if (!loadGuard.current.isCurrent(token)) return
      if (!next.characters.some((character) => character.assetId === selectedAssetId)) {
        setSelectedAssetId(next.characters[0]?.assetId ?? null)
      }
      setResult(next)
    } catch (cause) {
      if (!loadGuard.current.isCurrent(token)) return
      setError(cause instanceof Error ? cause.message : '三視圖讀取失敗')
    } finally {
      if (loadGuard.current.isCurrent(token)) setLoading(false)
    }
  }

  useEffect(() => {
    if (!projectId) {
      setResult(null)
      setError('請選擇專案')
      setLoading(false)
      return
    }
    setSelectedAssetId(null)
    setApprovals({})
    setBroken({})
    setConfirmed(false)
    const timer = setTimeout(() => {
      setLoading(false)
      setError('三視圖讀取逾時（15 秒）')
    }, LOAD_TIMEOUT_MS)
    void load(projectId).finally(() => clearTimeout(timer))
    return () => {
      loadGuard.current.invalidate() // 失效在途請求，舊結果不得寫入
      clearTimeout(timer)
    }
    // selectedAssetId 只在首次載入時用於保留選取；切換專案會重置，故不列入依賴。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId])

  const characters = result?.characters ?? []
  const active = useMemo(
    () => characters.find((character) => character.assetId === selectedAssetId) ?? characters[0] ?? null,
    [characters, selectedAssetId],
  )
  const approval: ApprovalState = active ? approvals[active.assetId] ?? idleApproval() : idleApproval()
  const canRotate = Boolean(active?.imageUrl) && !broken[`${active?.assetId ?? ''}:image`]
  const busy = approval.phase === 'approving' || approval.phase === 'regenerating'

  const dispatch = (action: ApprovalAction) => {
    if (!active) return
    setApprovals((current) => ({
      ...current,
      [active.assetId]: approvalReducer(current[active.assetId] ?? idleApproval(), action),
    }))
  }

  const onApprove = () => {
    setConfirmed(false)
    dispatch({ type: 'APPROVE' })
  }

  const onRegenerate = async () => {
    // 先經 estimateRegeneration 決策（唯一會打 /api/tools/estimate 的入口）；
    // 本頁沒有可用的 modelId 來源，圖像重生後端亦不支援估價，因此一律
    // 落入缺口文字（describeEstimateGap），不虛造模型、不送出生成請求。
    await estimateRegeneration({ kind: 'image', modelId: REGEN_MODEL_ID, durationSec: REGEN_DURATION_SEC })
    dispatch({
      type: 'START_REGENERATE',
      kind: 'image',
      modelId: REGEN_MODEL_ID,
      durationSec: REGEN_DURATION_SEC,
    })
  }

  const onRotate = () => dispatch({ type: 'TOGGLE_ROTATE', allowed: canRotate })

  const markBroken = (assetId: string, view: string) => {
    setBroken((current) => ({ ...current, [`${assetId}:${view}`]: true }))
  }

  return (
    <section className="dc-grid" aria-label="三視圖預覽">
      <div className="pf-card dc-turnaround">
        <div className="pf-section-head">
          <h2><Scan size={18} aria-hidden /> 三視圖預覽</h2>
          <p>角色正面／側面／背面；以後端資料為準，缺圖不虛構，正式生成以 9 圖參考上限掛載。</p>
        </div>

        {loading && <p className="dc-hint" role="status">載入中…</p>}

        {error && (
          <div className="dc-gap" role="alert">
            <AlertTriangle size={16} aria-hidden />
            <span>{error}</span>
            <button type="button" className="pf-btn pf-btn-sm" onClick={() => projectId && void load(projectId)}>
              <RefreshCw size={14} aria-hidden /> 重試
            </button>
          </div>
        )}

        {!loading && !error && result && (
          <>
            {result.gap && (
              <div className="dc-gap" role="status">
                <AlertTriangle size={16} aria-hidden />
                <span>{GAP_TEXT[result.gap] ?? '後端資料不足。'}</span>
              </div>
            )}

            {result.status === 'empty' && <p className="dc-hint">{GAP_TEXT[NO_CHARACTER_ASSET]}</p>}

            {active && (
              <>
                <div className="dc-character-picker" role="group" aria-label="角色">
                  {characters.map((character) => (
                    <button
                      key={character.assetId}
                      type="button"
                      aria-pressed={active.assetId === character.assetId}
                      className={active.assetId === character.assetId ? 'is-active' : undefined}
                      onClick={() => setSelectedAssetId(character.assetId)}
                    >
                      {character.name}
                    </button>
                  ))}
                </div>

                <div className="dc-turnaround-grid" role="list" aria-label="正面／側面／背面">
                  {TURNAROUND_VIEW_KEYS.map((view) => {
                    const slot = active.slots[view]
                    const brokenKey = `${active.assetId}:${view}`
                    return (
                      <article
                        key={view}
                        role="listitem"
                        className={`dc-view-card${slot.status === 'ready' ? ' has-image' : ''}`}
                        data-view={view}
                      >
                        <header>
                          <h3>{slot.label}</h3>
                          <span className="dc-view-badge" data-status={slot.status}>
                            {slot.status === 'ready' ? '已提供' : '後端未提供'}
                          </span>
                        </header>
                        <div className="dc-view-media">
                          {slot.status === 'ready' && !broken[brokenKey] && slot.url ? (
                            <img
                              src={slot.url}
                              alt={`${active.name} ${slot.label}`}
                              loading="lazy"
                              onError={() => markBroken(active.assetId, view)}
                            />
                          ) : (
                            <div
                              className="dc-view-placeholder"
                              role="img"
                              aria-label={`${slot.label}：${slot.status === 'ready' ? '圖片載入失敗' : reasonText(slot)}`}
                            >
                              {slot.status === 'ready' ? '圖片載入失敗' : '後端未提供此視圖'}
                            </div>
                          )}
                        </div>
                        <p>{slot.hint}</p>
                        {slot.version && <p className="dc-view-meta">版本 {slot.version}</p>}
                      </article>
                    )
                  })}
                </div>

                {active.imageUrl && (
                  <figure className="dc-asset-reference">
                    {broken[`${active.assetId}:image`] ? (
                      <div className="dc-view-placeholder small">圖片載入失敗</div>
                    ) : (
                      <img
                        src={active.imageUrl}
                        alt={`${active.name} 的可用角色圖（後端未標註視角）`}
                        onError={() => markBroken(active.assetId, 'image')}
                      />
                    )}
                    <figcaption>
                      可用角色圖（單張，非三視圖）· {active.imageVersionCount} 個歷史版本
                    </figcaption>
                  </figure>
                )}

                <div className={`dc-approval${approval.rotating ? ' is-rotating' : ''}`} data-phase={approval.phase}>
                  <h4>核准卡</h4>
                  <p>
                    {active.name} · 版本 {active.slots.front.version ?? '—'}
                    {approval.phase === 'approved' && <span className="dc-approved"> · 已通過（本頁預覽狀態）</span>}
                  </p>

                  {approval.phase === 'approving' && (
                    <div className="dc-confirm" role="group" aria-label="確認核准">
                      <p>確認此角色圖為同一人物、同一造型？</p>
                      <label>
                        <input
                          type="checkbox"
                          checked={confirmed}
                          onChange={(event) => setConfirmed(event.target.checked)}
                        />
                        我已確認
                      </label>
                      <div className="dc-approval-actions">
                        <button
                          type="button"
                          className="pf-btn pf-btn-lime"
                          disabled={!confirmed}
                          onClick={() => dispatch({ type: 'CONFIRM_APPROVE', at: Date.now() })}
                        >
                          <ShieldCheck size={16} aria-hidden /> 確認通過
                        </button>
                        <button type="button" className="pf-btn pf-btn-ghost" onClick={() => dispatch({ type: 'CANCEL_APPROVE' })}>
                          取消
                        </button>
                      </div>
                    </div>
                  )}

                  {approval.phase === 'approved' && (
                    <p className="dc-hint" role="status">
                      已通過；鎖定只影響本頁預覽狀態，實際寫入由後端負責（本次未接線）。
                    </p>
                  )}

                  {approval.phase === 'regenerating' && <p className="dc-hint" role="status">正在取得計費預估…</p>}

                  {approval.phase === 'estimate_ready' && approval.estimate && (
                    <p className="dc-hint" role="status">
                      預估 ¥{approval.estimate.estimate_yuan.toFixed(2)}
                      {approval.estimate.billing_enabled ? '（計費啟用）' : '（未啟用計費）'}；僅供參考，實際計費以生成結果為準。
                    </p>
                  )}

                  {approval.phase === 'estimate_gap' && (
                    <p className="dc-gap" role="alert">
                      <AlertTriangle size={16} aria-hidden />
                      {describeEstimateGap(approval.gapReason)}
                    </p>
                  )}

                  {approval.phase === 'error' && (
                    <p className="dc-gap" role="alert">
                      <AlertTriangle size={16} aria-hidden />
                      {approval.errorMessage ?? '估價請求失敗'}
                    </p>
                  )}

                  <div className="dc-approval-actions">
                    <button type="button" className="pf-btn pf-btn-lime" disabled={busy} onClick={onApprove}>
                      通過
                    </button>
                    <button type="button" className="pf-btn pf-btn-outline" disabled={busy} onClick={onRegenerate}>
                      重生
                    </button>
                    <button
                      type="button"
                      className="pf-btn pf-btn-ghost"
                      disabled={busy || !canRotate}
                      onClick={onRotate}
                      title={canRotate ? '切換預覽旋轉' : '需要可顯示的角色圖才能預覽旋轉'}
                    >
                      <RotateCw size={16} aria-hidden /> 預覽旋轉
                    </button>
                  </div>
                  {approval.rotating && <p className="dc-hint">預覽旋轉模式（僅預覽動畫）。</p>}
                </div>
              </>
            )}
          </>
        )}
      </div>

      <div className="pf-card dc-lock">
        <div className="pf-section-head">
          <h2>錨定狀態</h2>
          <p>未鎖定時成片按一般參考圖流程走，可隨時回來補釘。</p>
        </div>
        <p className={locked ? 'dc-lock-state is-locked' : 'dc-lock-state'}>
          {locked ? '已鎖定角色外觀（三視圖錨點生效）' : '尚未鎖定（沿用自由參考圖）'}
        </p>
        <button type="button" className="pf-btn pf-btn-lime" onClick={onToggleLock}>
          {locked ? '解除鎖定' : '鎖定目前外觀'}
        </button>
        <p className="dc-hint">
          鎖定只影響本地預覽狀態；實際寫入由後端 memory／ref slots 工具負責（本次未接線）。
        </p>
      </div>
    </section>
  )
}