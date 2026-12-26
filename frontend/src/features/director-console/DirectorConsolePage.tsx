import { useEffect, useMemo, useRef, useState } from 'react'
import { useParams } from 'react-router-dom'
import { ChevronLeft, ChevronRight } from 'lucide-react'
import AppShell from '../../components/layout/AppShell'
import Stepper from '../../components/ui/Stepper'
import { cn } from '../../lib/cn'
import {
  DEFAULT_DIRECTOR_VOICE,
  DIRECTOR_STEPS,
  canProceed,
  canStartBatch,
  createScopedRequestGuard,
  parseDirectorScript,
  selectedShots,
  shotsFingerprint,
  shotsToScriptText,
  step1Blockers,
  step2Blockers,
  stepIndex,
  whiteboxConfirmed,
  withTurnaroundLock,
  withoutTurnaroundLock,
  type DirectorShot,
  type DirectorStepKey,
  type GateState,
  type WhiteboxConfirmation,
} from '../../lib/directorConsole'
import { DEFAULT_MODEL_OVERVIEW, selectModel, type ModelOverview } from '../../lib/modelOptions'
import { buildDefaultBlockingSpec, specsEqual, type BlockingPreviewMeta } from '../../lib/blockingSpec'
import { fetchBlockingVideoUrl, fetchLatestBlocking, requestBlockingPreview } from '../../api/blocking'
import { fetchModelOptions, saveModelSelection } from '../../api/modelOptions'
import { fetchDirectorShots } from './directorConsoleApi'
import { productionApi } from '../printfilm-studio/production/productionClient'
import ScriptStagePanel from './ScriptStagePanel'
import StoryboardStagePanel from './StoryboardStagePanel'
import TurnaroundPreviewPanel from './TurnaroundPreviewPanel'
import LipsyncFinalPreviewPanel from './LipsyncFinalPreviewPanel'
import ConfirmationCardPanel from './ConfirmationCardPanel'
import GateStatusPanel from './GateStatusPanel'
import WhiteboxPreviewPanel from './WhiteboxPreviewPanel'
import BatchGeneratePanel from './BatchGeneratePanel'
import ModelSettingsPanel, { type ModelPanelStatus } from './ModelSettingsPanel'
import './directorConsole.css'

const SAMPLE_SCRIPT = '# 開場：台北夜空\n賽車駛過舊街,霓虹燈反射在車身上\n# 轉折：巷口甩尾\n輪胎摩擦地面,煙霧竄起'

/** 導演台三步：確認（腳本＋分鏡＋三視圖）→ Blender 白模走位預演 → 視覺參考成片生成。 */
export default function DirectorConsolePage() {
  const { id, projectId: projectIdParam } = useParams()
  const projectId = Number(id ?? projectIdParam) || null
  const [step, setStep] = useState<DirectorStepKey>('confirm')
  const [script, setScript] = useState(SAMPLE_SCRIPT)
  const [shots, setShots] = useState<DirectorShot[]>(() => parseDirectorScript(SAMPLE_SCRIPT))
  const [locked, setLocked] = useState(false)
  const [voice, setVoice] = useState(DEFAULT_DIRECTOR_VOICE)
  // FE-1：後端鏡頭載入狀態；本機編輯後 dirty=true 標「未存檔」（本版不新增存檔 API）。
  const [backendLoaded, setBackendLoaded] = useState(false)
  const [backendError, setBackendError] = useState(false)
  const [dirty, setDirty] = useState(false)
  // dirtyRef：fetch 回填時的同步守衛，避免 closure 讀到舊 dirty 而覆蓋使用者編輯。
  const dirtyRef = useRef(false)
  // 三步確認閘門：全部由使用者明確動作設定；鏡頭一變動，指紋不符即自動失效。
  const [turnaroundIds, setTurnaroundIds] = useState<string[]>([])
  const [turnaroundLocks, setTurnaroundLocks] = useState<Record<string, string>>({})
  // 目前專案 id 的同步參照＋模型儲存請求守衛：專案切換後，舊專案的在途回應一律丟棄。
  const projectIdRef = useRef<number | null>(projectId)
  projectIdRef.current = projectId
  const modelGuard = useRef(createScopedRequestGuard())
  const [shotsConfirmedFp, setShotsConfirmedFp] = useState<string | null>(null)
  const [whiteboxConfirmation, setWhiteboxConfirmation] = useState<WhiteboxConfirmation | null>(null)
  const [whiteboxRevision, setWhiteboxRevision] = useState(0)
  const [blockPreview, setBlockPreview] = useState<{ meta: BlockingPreviewMeta; url: string } | null>(null)
  const [blockStatus, setBlockStatus] = useState<'idle' | 'loading' | 'error'>('idle')
  const [blockError, setBlockError] = useState<string | null>(null)
  const blockGuard = useRef(createScopedRequestGuard())
  const blockUrlRef = useRef<string | null>(null)
  const [batchRunning] = useState(false)
  const [batchMessage, setBatchMessage] = useState<string | null>(null)
  const [modelOpen, setModelOpen] = useState(false)
  const [models, setModels] = useState<ModelOverview>(DEFAULT_MODEL_OVERVIEW)
  const [modelStatus, setModelStatus] = useState<ModelPanelStatus>('fallback')
  const [modelError, setModelError] = useState<string | null>(null)

  // 切換專案（同路由換參數、元件不重掛）時重置全部狀態，新專案不得殘留舊專案鏡頭／標記。
  useEffect(() => {
    dirtyRef.current = false
    setBackendLoaded(false)
    setBackendError(false)
    setDirty(false)
    setScript(SAMPLE_SCRIPT)
    setShots(parseDirectorScript(SAMPLE_SCRIPT))
  }, [projectId])

  // 切換專案時，三步確認閘門與模型面板同步重置（新專案不得沿用舊專案的確認狀態）。
  useEffect(() => {
    modelGuard.current.invalidate(projectId)
    setTurnaroundIds([])
    setTurnaroundLocks({})
    setShotsConfirmedFp(null)
    setWhiteboxConfirmation(null)
    setWhiteboxRevision(0)
    blockGuard.current.invalidate(projectId)
    setBlockPreview(null)
    setBlockStatus('idle')
    setBlockError(null)
    setBatchMessage(null)
    setModels(DEFAULT_MODEL_OVERVIEW)
    setModelStatus('fallback')
    setModelError(null)
    setStep('confirm')
  }, [projectId])

  const replaceBlockUrl = (url: string | null) => {
    if (blockUrlRef.current && blockUrlRef.current !== url) URL.revokeObjectURL(blockUrlRef.current)
    blockUrlRef.current = url
  }
  useEffect(() => () => replaceBlockUrl(null), [])

  // 進入專案時載入該專案最近一次白模預覽（若有）；失敗只顯示缺口，不阻塞。
  useEffect(() => {
    if (!projectId) return
    const token = blockGuard.current.begin(projectId)
    void (async () => {
      try {
        const meta = await fetchLatestBlocking(projectId)
        if (!meta) return
        const url = await fetchBlockingVideoUrl(projectId)
        if (!blockGuard.current.isCurrent(token, projectIdRef.current)) {
          URL.revokeObjectURL(url)
          return
        }
        replaceBlockUrl(url)
        setBlockPreview({ meta, url })
      } catch {
        /* 無預覽或後端不可用：維持無預覽狀態 */
      }
    })()
  }, [projectId])

  const regenerateBlocking = () => {
    if (!projectId) return
    setWhiteboxRevision((v) => v + 1)
    setWhiteboxConfirmation(null)
    const token = blockGuard.current.begin(projectId)
    setBlockStatus('loading')
    setBlockError(null)
    void (async () => {
      try {
        const meta = await requestBlockingPreview(projectId, buildDefaultBlockingSpec(shots))
        const url = await fetchBlockingVideoUrl(projectId)
        if (!blockGuard.current.isCurrent(token, projectIdRef.current)) {
          URL.revokeObjectURL(url)
          return
        }
        replaceBlockUrl(url)
        setBlockPreview({ meta, url })
        setBlockStatus('idle')
      } catch (cause) {
        if (!blockGuard.current.isCurrent(token, projectIdRef.current)) return
        setBlockStatus('error')
        setBlockError(cause instanceof Error && cause.message ? `白模預演失敗：${cause.message}` : '白模預演失敗')
      }
    })()
  }

  const blockCurrent = blockPreview !== null && specsEqual(blockPreview.meta.spec, buildDefaultBlockingSpec(shots))

  // 模型清單：後端不可用時優雅退回離線預設，不崩潰。
  useEffect(() => {
    if (!projectId) return
    let cancelled = false
    setModelStatus('loading')
    void fetchModelOptions(projectId)
      .then((overview) => {
        if (cancelled) return
        setModels(overview)
        setModelStatus('ready')
      })
      .catch(() => {
        if (cancelled) return
        setModels(DEFAULT_MODEL_OVERVIEW)
        setModelStatus('fallback')
      })
    return () => {
      cancelled = true
    }
  }, [projectId])

  const onSelectModel = (capability: string, optionId: string) => {
    setModelError(null)
    const local = selectModel(models, capability, optionId)
    if (!local.ok) {
      setModelError(local.code === 'OPTION_UNAVAILABLE' ? '此模型目前不可用，無法選擇' : '無效的模型選項')
      return
    }
    if (modelStatus !== 'ready' || !projectId) {
      setModels(local.overview) // 後端不可用：僅本機預覽
      return
    }
    setModelStatus('saving')
    const token = modelGuard.current.begin(projectId)
    const stale = () => !modelGuard.current.isCurrent(token, projectIdRef.current)
    void saveModelSelection(projectId, capability, optionId, models.revision)
      .then((overview) => {
        if (stale()) return // 專案已切換或已有更新的請求：丟棄舊回應
        setModels(overview)
        setModelStatus('ready')
      })
      .catch(() => {
        if (stale()) return
        setModelError('儲存失敗，已保留原選擇')
        setModelStatus('ready')
      })
  }

  useEffect(() => {
    if (!projectId) return
    const controller = new AbortController()
    void fetchDirectorShots(projectId, (pid, signal) => productionApi.view(pid, signal), controller.signal)
      .then((backendShots) => {
        if (controller.signal.aborted || !backendShots.length || dirtyRef.current) return
        setShots(backendShots)
        setScript(shotsToScriptText(backendShots))
        setBackendLoaded(true)
      })
      .catch(() => {
        if (!controller.signal.aborted) setBackendError(true)
      })
    return () => controller.abort()
  }, [projectId])

  const editScript = (raw: string) => {
    dirtyRef.current = true
    setDirty(true)
    setScript(raw)
  }
  const editShots = (next: DirectorShot[]) => {
    dirtyRef.current = true
    setDirty(true)
    setShots(next)
  }

  const active = selectedShots(shots)
  const currentIndex = stepIndex(step)
  const gate: GateState = useMemo(
    () => ({
      shots,
      turnaroundCharacterIds: turnaroundIds,
      turnaroundLocks,
      shotsConfirmedFingerprint: shotsConfirmedFp,
      whiteboxConfirmation,
      whiteboxRevision,
      whiteboxHasPreview: blockCurrent,
    }),
    [shots, turnaroundIds, turnaroundLocks, shotsConfirmedFp, whiteboxConfirmation, whiteboxRevision, blockCurrent],
  )
  const blocked = useMemo(() => !canProceed(step, gate), [step, gate])
  const batchEnabled = canStartBatch(gate, batchRunning)
  const onStartBatch = () => {
    if (!canStartBatch(gate, batchRunning)) return
    // 後端目前沒有批量派發端點（僅逐鏡 POST shots/{id}/video）；本面板不自動呼叫任何生成。
    setBatchMessage(`已確認 ${active.length} 鏡；批量派發端點尚未接線，請至製片面板逐鏡派發。`)
  }

  const go = (delta: number) => {
    const next = DIRECTOR_STEPS[currentIndex + delta]
    if (next) setStep(next.key)
  }

  return (
    <AppShell active={undefined} wide flush hideFooter>
      <div className="dc-page">
        <header className="dc-head">
          <div>
            <p className="dc-kicker">導演台{projectId ? ` · 專案 #${projectId}` : ''}</p>
            <h1>腳本、分鏡、三視圖與對嘴成片的單一工作區</h1>
          </div>
          <Stepper
            steps={DIRECTOR_STEPS.map((item) => ({ key: item.key, label: item.label }))}
            current={currentIndex}
          />
        </header>

        <main className="dc-body">
          <div className="dc-model-bar">
            <button type="button" className="pf-btn pf-btn-ghost" aria-expanded={modelOpen} onClick={() => setModelOpen((v) => !v)}>
              模型自選設定
            </button>
          </div>
          {modelOpen && <ModelSettingsPanel overview={models} status={modelStatus} error={modelError} onSelect={onSelectModel} />}
          {step === 'confirm' && (
            <>
              <ScriptStagePanel
                value={script}
                shots={shots}
                dirty={dirty}
                backendLoaded={backendLoaded}
                backendError={backendError}
                onChangeScript={editScript}
                onChangeShots={editShots}
              />
              <StoryboardStagePanel
                shots={shots}
                dirty={dirty}
                onToggle={(id) => editShots(shots.map((row) => (row.id === id ? { ...row, selected: !row.selected } : row)))}
                onDuration={(id, durationSec) => editShots(shots.map((row) => (row.id === id ? { ...row, durationSec } : row)))}
              />
              <TurnaroundPreviewPanel
                projectId={projectId}
                locked={locked}
                onToggleLock={() => setLocked((value) => !value)}
                lockedAssetIds={Object.keys(turnaroundLocks)}
                onCharactersLoaded={(pid, ids) => {
                  if (pid === projectIdRef.current) setTurnaroundIds(ids)
                }}
                onBackendLocked={(pid, assetId, hash) => {
                  if (pid === projectIdRef.current) setTurnaroundLocks((cur) => withTurnaroundLock(cur, assetId, hash))
                }}
                onTurnaroundInvalidated={(pid, assetId) => {
                  if (pid === projectIdRef.current) setTurnaroundLocks((cur) => withoutTurnaroundLock(cur, assetId))
                }}
              />
              <GateStatusPanel
                title="第一步確認"
                blockers={step1Blockers(gate)}
                actionLabel="確認腳本與分鏡"
                actionDisabled={shots.length === 0 || active.length === 0}
                onAction={() => setShotsConfirmedFp(shotsFingerprint(shots))}
              />
            </>
          )}
          {step === 'whitebox' && (
            <>
              <WhiteboxPreviewPanel
                shots={active}
                previewUrl={blockPreview?.url ?? null}
                previewCurrent={blockCurrent}
                status={blockStatus}
                errorText={blockError}
                confirmed={whiteboxConfirmed(gate)}
                confirmedMode={whiteboxConfirmation?.mode ?? null}
                onRegenerate={regenerateBlocking}
                onConfirm={() => {
                  // 僅當預覽與目前分鏡一致才可確認（按鈕也已 disabled，這裡再守一次）。
                  if (!blockCurrent) return
                  setWhiteboxConfirmation({ fingerprint: shotsFingerprint(shots), revision: whiteboxRevision, mode: 'whitebox' })
                }}
                onConfirmSkip={() =>
                  setWhiteboxConfirmation({ fingerprint: shotsFingerprint(shots), revision: whiteboxRevision, mode: 'skipped' })
                }
              />
              <GateStatusPanel title="第二步確認" blockers={step2Blockers(gate)} />
            </>
          )}
          {step === 'generate' && (
            <>
              <LipsyncFinalPreviewPanel shots={active} locked={locked} voice={voice} onVoiceChange={setVoice} />
              <BatchGeneratePanel
                shotCount={active.length}
                enabled={batchEnabled}
                running={batchRunning}
                message={batchMessage}
                onStart={onStartBatch}
              />
            </>
          )}
          {(step === 'confirm' || step === 'generate') && <ConfirmationCardPanel projectId={projectId} />}
        </main>

        <footer className="dc-foot">
          <button type="button" className="pf-btn pf-btn-ghost" disabled={currentIndex === 0} onClick={() => go(-1)}>
            <ChevronLeft size={16} aria-hidden /> 上一步
          </button>
          <span className="dc-foot-note">
            已選 {active.length} 鏡
            {locked ? ' · 外觀已鎖定' : ''}
            {backendLoaded ? ' · 後端鏡頭' : ''}
            {dirty ? ' · 未存檔' : ''}
          </span>
          <button
            type="button"
            className={cn('pf-btn pf-btn-lime', blocked && 'is-disabled')}
            disabled={currentIndex === DIRECTOR_STEPS.length - 1 || blocked}
            onClick={() => go(1)}
          >
            下一步 <ChevronRight size={16} aria-hidden />
          </button>
        </footer>
      </div>
    </AppShell>
  )
}