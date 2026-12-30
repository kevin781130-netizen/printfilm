import { useEffect, useMemo, useRef, useState } from 'react'
import { characterRefUrls, isProjectMissingError } from '../../lib/directorWorkflow'
import { createGenerationTracker } from '../../lib/directorConsole'
import { AlertTriangle, RefreshCw, RotateCw, Scan, ShieldCheck } from 'lucide-react'
import {
  BACKEND_NO_TURNAROUND_API,
  NO_CHARACTER_ASSET,
  TURNAROUND_VIEW_KEYS,
  buildApprovedImageEntry,
  buildTurnaroundRequestInput,
  createLoadGuard,
  describeEstimateGap,
  idleLock,
  idleWire,
  lockReducer,
  sha256HexOfBytes,
  wireReducer,
  type LockAction,
  type TurnaroundLoadResult,
  type TurnaroundLockState,
  type TurnaroundWireState,
  type WireAction,
} from './turnaroundContract'
import { estimateRegeneration, loadTurnaround } from './turnaroundApi'
import {
  TurnaroundWireError,
  approveAndLockTurnaround,
  approveTurnaroundCard,
  createTurnaroundCard,
  fetchTurnaroundImageBytes,
  fetchTurnaroundStatus,
  requestTurnaroundGeneration,
} from '../../api/dramaTurnaround'

type Props = {
  projectId: number | null
  locked: boolean
  onToggleLock: () => void
  /** 後端 approve-and-lock 成功後回報該角色的 lock_hash（三步確認閘門以此為「已鎖定」證據）。 */
  onBackendLocked?: (projectId: number, assetId: string, lockHash: string) => void
  /** 重生（或換圖）開始時立刻通知父層清除該角色的鎖；新三視圖須重新審核鎖定。 */
  onTurnaroundInvalidated?: (projectId: number, assetId: string) => void
  /** 載入完成後回報專案內全部角色資產 id（多角色須全部鎖定才放行）。 */
  onCharactersLoaded?: (projectId: number, assetIds: string[]) => void
  /** 已就緒的角色三視圖 /static 位址（鎖臉參考圖來源）。 */
  onCharacterRefs?: (projectId: number, urls: string[]) => void
  /** 後端 status 回報的已鎖定角色參考圖（/static 位址）；專案沒有漫劇資產時改顯示這些。 */
  statusRefs?: string[]
  /** 父層已知的已鎖定角色（顯示用）。 */
  lockedAssetIds?: readonly string[]
}

const LOAD_TIMEOUT_MS = 15_000
const REGEN_DURATION_SEC = 5
/** 圖像重生目前沒有可用的模型 ID（後端估價亦不支援 t2i）；不得虛造模型。 */
const REGEN_MODEL_ID = ''
const STATUS_POLL_MS = 3_000
const MAX_STATUS_POLLS = 40

const GAP_TEXT: Record<string, string> = {
  [BACKEND_NO_TURNAROUND_API]:
    '後端目前沒有可回傳三視圖／視圖圖的 API；本頁只顯示可用的角色資產，不虛構正面／側面／背面。',
  [NO_CHARACTER_ASSET]: '此專案尚無角色素材，無法顯示三視圖。',
}

function reasonText(slot: { reason: string | null }): string {
  return slot.reason ?? '後端未提供此視圖'
}

export default function TurnaroundPreviewPanel({ projectId, locked, onToggleLock, onBackendLocked, onTurnaroundInvalidated, onCharactersLoaded, onCharacterRefs, statusRefs, lockedAssetIds }: Props) {
  const [result, setResult] = useState<TurnaroundLoadResult | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [selectedAssetId, setSelectedAssetId] = useState<string | null>(null)
  const [broken, setBroken] = useState<Record<string, boolean>>({})
  // FP-G3 接線狀態：重生（建卡→確認→核准→提交→輪詢）與鎖定（approve-and-lock）。
  const [wire, setWire] = useState<TurnaroundWireState>(idleWire)
  const [lock, setLock] = useState<TurnaroundLockState>(idleLock)
  const [wireConfirmed, setWireConfirmed] = useState(false)
  const [lockConfirmed, setLockConfirmed] = useState(false)
  const [regenEstimateGap, setRegenEstimateGap] = useState<string | null>(null)
  // 最新請求守衛：只接受最新一次 load 的結果，舊請求晚到不得覆蓋新專案。
  const loadGuard = useRef(createLoadGuard())
  // 每角色失效世代：重生遞增；在途的舊鎖定回應世代不符即丟棄（A 鎖定中→切 B→切回 A 重生）。
  const lockGen = useRef(createGenerationTracker())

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
      onCharactersLoaded?.(id, next.characters.map((character) => character.assetId))
      onCharacterRefs?.(id, characterRefUrls(next.characters))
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
    lockGen.current.reset()
    setSelectedAssetId(null)
    setBroken({})
    setWire(idleWire())
    setLock(idleLock())
    setWireConfirmed(false)
    setLockConfirmed(false)
    setRegenEstimateGap(null)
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
  const canRotate = Boolean(active?.imageUrl) && !broken[`${active?.assetId ?? ''}:image`]
  const [rotating, setRotating] = useState(false)
  const busyWire = wire.phase === 'creating_card' || wire.phase === 'submitting'
  const busyLock = lock.phase === 'locking'
  const busy = busyWire || busyLock

  const dispatchWire = (action: WireAction) => setWire((current) => wireReducer(current, action))
  const dispatchLock = (action: LockAction) => setLock((current) => lockReducer(current, action))

  const wireErrorFrom = (cause: unknown): { code: string; message: string } =>
    cause instanceof TurnaroundWireError
      ? { code: cause.code, message: cause.message }
      : { code: 'WIRE_FAILED', message: cause instanceof Error ? cause.message : '三視圖請求失敗' }

  const onApprove = () => {
    setLockConfirmed(false)
    dispatchLock({ type: 'LOCK_START' })
  }

  const onRegenerate = async () => {
    if (!projectId || !active || busy) return
    // 先清鎖再做任何非同步工作：新三視圖未重新審核鎖定前，閘門不得放行。
    lockGen.current.bump(active.assetId)
    onTurnaroundInvalidated?.(projectId, active.assetId)
    setLock(idleLock())
    setLockConfirmed(false)
    setWireConfirmed(false)
    // FP-1 保留：圖像重生後端估價不支援（誠實缺口顯示）；確認卡流程照常進行。
    const estimate = await estimateRegeneration({ kind: 'image', modelId: REGEN_MODEL_ID, durationSec: REGEN_DURATION_SEC })
    setRegenEstimateGap(
      estimate.ok
        ? null
        : estimate.reason === 'REQUEST_FAILED'
          ? (estimate.message ?? '無法取得計費預估。')
          : describeEstimateGap(estimate.reason),
    )
    const built = buildTurnaroundRequestInput(active)
    if (!built.ok) {
      dispatchWire({
        type: 'WIRE_ERROR',
        code: built.reason,
        message: built.reason === 'PROMPT_MISSING'
          ? '角色無可用 prompt 來源，無法送出重生請求'
          : '角色資產 ID 無效，無法送出重生請求',
      })
      return
    }
    dispatchWire({ type: 'WIRE_START' })
    try {
      const card = await createTurnaroundCard(projectId, built.input)
      dispatchWire({ type: 'CARD_READY', cardId: card.card_id })
    } catch (cause) {
      const err = wireErrorFrom(cause)
      dispatchWire({ type: 'WIRE_ERROR', code: err.code, message: err.message })
    }
  }

  const onConfirmRegenerate = async () => {
    if (!projectId || !active || !wireConfirmed || !wire.cardId) return
    const built = buildTurnaroundRequestInput(active)
    if (!built.ok) return
    lockGen.current.bump(active.assetId)
    onTurnaroundInvalidated?.(projectId, active.assetId)
    setLock(idleLock())
    dispatchWire({ type: 'SUBMIT_START' })
    try {
      const token = await approveTurnaroundCard(projectId, wire.cardId)
      const result = await requestTurnaroundGeneration(projectId, built.input, token)
      dispatchWire({ type: 'SUBMITTED', taskId: result.task_id })
      setWireConfirmed(false)
    } catch (cause) {
      const err = wireErrorFrom(cause)
      dispatchWire({ type: 'WIRE_ERROR', code: err.code, message: err.message })
    }
  }

  const onCancelRegenerate = () => {
    setWireConfirmed(false)
    dispatchWire({ type: 'WIRE_RESET' })
  }

  const onConfirmLock = async () => {
    if (!projectId || !active || !lockConfirmed) return
    const lockedAssetId = active.assetId
    const gen = lockGen.current.snapshot(lockedAssetId)
    dispatchLock({ type: 'LOCKING' })
    try {
      if (!active.imageUrl) throw new TurnaroundWireError('沒有可用角色圖，無法鎖定', 'NO_IMAGE', 0)
      // 鎖定綁定實際圖片位元組的 SHA-256（非路徑字串）；basename 由純契約過濾。
      const bytes = await fetchTurnaroundImageBytes(active.imageUrl)
      const sha = await sha256HexOfBytes(bytes)
      const entry = buildApprovedImageEntry(active.imageUrl, sha)
      if (!entry.ok) throw new TurnaroundWireError('批准圖記錄無效', entry.reason, 0)
      const built = buildTurnaroundRequestInput(active)
      if (!built.ok) throw new TurnaroundWireError('角色資產無效', built.reason, 0)
      const result = await approveAndLockTurnaround(projectId, {
        character_id: built.input.character_id,
        costume_version: built.input.costume_version,
        approved_images: [entry.entry],
      })
      if (!lockGen.current.isCurrent(lockedAssetId, gen)) return // 期間已重生：舊回應作廢
      dispatchLock({ type: 'LOCKED', lockHash: result.lock_hash })
      onBackendLocked?.(projectId, lockedAssetId, result.lock_hash)
      setLockConfirmed(false)
    } catch (cause) {
      if (!lockGen.current.isCurrent(lockedAssetId, gen)) return
      const err = wireErrorFrom(cause)
      dispatchLock({ type: 'LOCK_ERROR', code: err.code, message: err.message })
    }
  }

  const onRotate = () => {
    if (canRotate) setRotating((value) => !value)
  }

  // 已入列後輪詢三視圖狀態（pending/completed）；達上限或失敗即停，誠實顯示。
  useEffect(() => {
    const taskId = wire.taskId
    if (!projectId || wire.phase !== 'queued' || !taskId) return
    let cancelled = false
    let polls = 0
    const timer = setInterval(() => {
      polls += 1
      if (polls > MAX_STATUS_POLLS) {
        clearInterval(timer)
        return
      }
      void (async () => {
        try {
          const status = await fetchTurnaroundStatus(projectId, taskId)
          if (cancelled) return
          dispatchWire({ type: 'STATUS', status: status.status, imageCount: status.image_paths.length })
          if (status.status === 'completed') clearInterval(timer)
        } catch {
          if (!cancelled) {
            dispatchWire({ type: 'WIRE_ERROR', code: 'STATUS_POLL_FAILED', message: '三視圖狀態輪詢失敗' })
          }
          clearInterval(timer)
        }
      })()
    }, STATUS_POLL_MS)
    return () => {
      cancelled = true
      clearInterval(timer)
    }
    // dispatchWire 為穩定 setter 包裝；依賴只取影響輪詢生命週期的值。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId, wire.phase, wire.taskId])

  const markBroken = (assetId: string, view: string) => {
    setBroken((current) => ({ ...current, [`${assetId}:${view}`]: true }))
  }

  return (
    <section className="dc-stack" aria-label="三視圖預覽">
      <div className="pf-card dc-turnaround">
        <div className="pf-section-head">
          <h2><Scan size={18} aria-hidden /> 三視圖預覽</h2>
          <p>角色正面／側面／背面；以後端資料為準，缺圖不虛構，正式生成以 9 圖參考上限掛載。</p>
        </div>

        {loading && <p className="dc-hint" role="status">載入中…</p>}

        {error && isProjectMissingError(error) && (
          <div className="dc-guide" role="status" data-testid="turnaround-guide">
            <strong>這個專案還沒有角色三視圖資產</strong>
            <p>三視圖鎖臉需要先在漫劇資產庫建立角色。一般短片專案不會有這份資料，這不是錯誤。</p>
            {statusRefs && statusRefs.length > 0 ? (
              <>
                <p>已鎖定的角色參考圖（來自成片流程）：</p>
                <ul className="dc-ref-thumbs" aria-label="已鎖定角色參考圖">
                  {statusRefs.map((url) => (
                    <li key={url}><img src={url} alt="角色參考圖" loading="lazy" /></li>
                  ))}
                </ul>
              </>
            ) : (
              <p>目前也沒有已鎖定的參考圖：請到資產庫新增角色，或直接在腳本中描述角色外觀。</p>
            )}
          </div>
        )}

        {error && !isProjectMissingError(error) && (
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
                      onClick={() => {
                        setSelectedAssetId(character.assetId)
                        setLock(idleLock()) // 鎖定流程狀態是「每角色」的，切換角色不得沿用上一個角色的狀態
                        setLockConfirmed(false)
                      }}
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

                <div className={`dc-approval${rotating ? ' is-rotating' : ''}`} data-phase={lock.phase}>
                  <h4>核准卡</h4>
                  <p>
                    {active.name} · 版本 {active.costumeVersion ?? 'v1'}
                    {(lock.phase === 'locked' || lockedAssetIds?.includes(active.assetId)) && <span className="dc-approved"> · 已通過並鎖定</span>}
                  </p>

                  {regenEstimateGap && (
                    <p className="dc-gap" role="alert">
                      <AlertTriangle size={16} aria-hidden />
                      {regenEstimateGap}
                    </p>
                  )}

                  {wire.phase === 'creating_card' && <p className="dc-hint" role="status">正在建立確認卡…</p>}

                  {wire.phase === 'card_ready' && (
                    <div className="dc-confirm" role="group" aria-label="確認重生請求">
                      <p>確認後將提交三視圖重生請求；確認卡核准權杖一次性消費，實際生成依後端部署。</p>
                      <label>
                        <input
                          type="checkbox"
                          checked={wireConfirmed}
                          onChange={(event) => setWireConfirmed(event.target.checked)}
                        />
                        我已確認角色與造型
                      </label>
                      <div className="dc-approval-actions">
                        <button
                          type="button"
                          className="pf-btn pf-btn-lime"
                          disabled={!wireConfirmed}
                          onClick={() => void onConfirmRegenerate()}
                        >
                          <ShieldCheck size={16} aria-hidden /> 確認提交
                        </button>
                        <button type="button" className="pf-btn pf-btn-ghost" onClick={onCancelRegenerate}>
                          取消
                        </button>
                      </div>
                    </div>
                  )}

                  {wire.phase === 'submitting' && <p className="dc-hint" role="status">正在核准確認卡並提交請求…</p>}

                  {wire.phase === 'queued' && (
                    <p className="dc-hint" role="status">
                      已入列 · 任務 {wire.taskId}
                      {wire.taskStatus === 'completed'
                        ? ` · 完成（後端回傳 ${wire.imageCount} 張視圖）`
                        : ' · 等待生成結果…'}
                    </p>
                  )}

                  {wire.phase === 'error' && (
                    <div className="dc-gap" role="alert">
                      <AlertTriangle size={16} aria-hidden />
                      <span>[{wire.errorCode}] {wire.errorMessage}</span>
                      <button type="button" className="pf-btn pf-btn-sm" onClick={() => dispatchWire({ type: 'WIRE_RESET' })}>
                        <RefreshCw size={14} aria-hidden /> 重試
                      </button>
                    </div>
                  )}

                  {lock.phase === 'confirming' && (
                    <div className="dc-confirm" role="group" aria-label="確認通過並鎖定">
                      <p>確認此角色圖為同一人物、同一造型？鎖定後外觀錨點不可變。</p>
                      <label>
                        <input
                          type="checkbox"
                          checked={lockConfirmed}
                          onChange={(event) => setLockConfirmed(event.target.checked)}
                        />
                        我已確認
                      </label>
                      <div className="dc-approval-actions">
                        <button
                          type="button"
                          className="pf-btn pf-btn-lime"
                          disabled={!lockConfirmed}
                          onClick={() => void onConfirmLock()}
                        >
                          <ShieldCheck size={16} aria-hidden /> 確認通過並鎖定
                        </button>
                        <button type="button" className="pf-btn pf-btn-ghost" onClick={() => dispatchLock({ type: 'LOCK_CANCEL' })}>
                          取消
                        </button>
                      </div>
                    </div>
                  )}

                  {lock.phase === 'locking' && <p className="dc-hint" role="status">正在計算圖片摘要並寫入鎖定…</p>}

                  {lock.phase === 'locked' && lock.lockHash && (
                    <p className="dc-hint" role="status">
                      已通過並鎖定 · lock <code>{lock.lockHash.slice(0, 16)}…</code>
                    </p>
                  )}

                  {lock.phase === 'error' && (
                    <div className="dc-gap" role="alert">
                      <AlertTriangle size={16} aria-hidden />
                      <span>[{lock.errorCode}] {lock.errorMessage}</span>
                      <button type="button" className="pf-btn pf-btn-sm" onClick={() => dispatchLock({ type: 'LOCK_RESET' })}>
                        <RefreshCw size={14} aria-hidden /> 重試
                      </button>
                    </div>
                  )}

                  <div className="dc-approval-actions">
                    <button type="button" className="pf-btn pf-btn-lime" disabled={busy} onClick={onApprove}>
                      通過
                    </button>
                    <button type="button" className="pf-btn pf-btn-outline" disabled={busy} onClick={() => void onRegenerate()}>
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
                  {rotating && <p className="dc-hint">預覽旋轉模式（僅預覽動畫）。</p>}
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