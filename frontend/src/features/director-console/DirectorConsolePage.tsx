import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useParams } from 'react-router-dom'
import { ChevronLeft, ChevronRight } from 'lucide-react'
import AppShell from '../../components/layout/AppShell'
import {
  DEFAULT_DIRECTOR_VOICE,
  canStartBatch,
  createScopedRequestGuard,
  parseDirectorScript,
  selectedShots,
  shotsFingerprint,
  shotsToScriptText,
  step1Blockers,
  step2Blockers,
  whiteboxConfirmed,
  withTurnaroundLock,
  withoutTurnaroundLock,
  type DirectorShot,
  type GateState,
  type WhiteboxConfirmation,
} from '../../lib/directorConsole'
import { DEFAULT_MODEL_OVERVIEW, selectModel, selectedIdsOf, toggleExtraModel, type ModelOverview } from '../../lib/modelOptions'
import { buildDefaultBlockingSpec, specsEqual, type BlockingPreviewMeta } from '../../lib/blockingSpec'
import { fetchBlockingVideoUrl, fetchLatestBlocking, requestBlockingPreview } from '../../api/blocking'
import { createBatchGenerate } from '../../api/batchGenerate'
import {
  buildBatchRequest,
  effectiveBlockingDecisions,
  whiteboxNotNeeded,
  type BatchPlanSummary,
  type BlockingDecision,
} from '../../lib/shotBlocking'
import { fetchModelOptions, saveModelSelection } from '../../api/modelOptions'
import { fetchDirectorBeats, fetchDirectorShots } from './directorConsoleApi'
import type { BeatTable } from '../../lib/shotGrammar'
import { productionApi } from '../printfilm-studio/production/productionClient'
import ScriptStagePanel from './ScriptStagePanel'
import StoryboardStagePanel from './StoryboardStagePanel'
import TurnaroundPreviewPanel from './TurnaroundPreviewPanel'
import LipsyncFinalPreviewPanel from './LipsyncFinalPreviewPanel'
import ConfirmationCardPanel from './ConfirmationCardPanel'
import GateStatusPanel from './GateStatusPanel'
import WhiteboxPreviewPanel from './WhiteboxPreviewPanel'
import BatchGeneratePanel from './BatchGeneratePanel'
import GpuApprovalPanel from './GpuApprovalPanel'
import OutputLayerPanel from './OutputLayerPanel'
import PipelineDashboardPanel from './PipelineDashboardPanel'
import DirectorHistoryPanel from './DirectorHistoryPanel'
import LipsyncPanel from './LipsyncPanel'
import DirectorSplit from './DirectorSplit'
import Step1SummaryPanel from './Step1SummaryPanel'
import ShotAssessmentPanel from './ShotAssessmentPanel'
import AudioSubtitlePanel from './AudioSubtitlePanel'
import CastLockPanel from './CastLockPanel'
import WorkbenchTabs from './WorkbenchTabs'
import BatchSummaryPanel from './BatchSummaryPanel'
import WorkflowModePanel from './WorkflowModePanel'
import { assembleDirector, fetchDirectorStatus, planDirectorShots, type DirectorPlanResult } from '../../api/directorWorkflow'
import { effectiveSelections } from '../../lib/modelOptions'
import { MINIMAX_REF_DEFAULT, applyModeRhythm, buildPlanRequest, normalizeAudioMode, progressFromStatus, WORKBENCH_TABS, OUTPUT_MODES, type AudioMode, type WorkbenchTabKey, shotsFromStatus, type DirectorStatus, normalizeOutputMode, type OutputMode } from '../../lib/directorWorkflow'
import ModelSettingsPanel, { type ModelPanelStatus } from './ModelSettingsPanel'
import './directorConsole.css'

const SAMPLE_SCRIPT = '# 開場：台北夜空\n賽車駛過舊街,霓虹燈反射在車身上\n# 轉折：巷口甩尾\n輪胎摩擦地面,煙霧竄起'

/** 導演台三步：確認（腳本＋分鏡＋三視圖）→ Blender 白模走位預演 → 視覺參考成片生成。 */
export default function DirectorConsolePage() {
  const { id, projectId: projectIdParam } = useParams()
  const projectId = Number(id ?? projectIdParam) || null
  const [view, setView] = useState<WorkbenchTabKey>('script')
  const [script, setScript] = useState(SAMPLE_SCRIPT)
  const [shots, setShots] = useState<DirectorShot[]>(() => parseDirectorScript(SAMPLE_SCRIPT))
  const [locked, setLocked] = useState(false)
  const [voice, setVoice] = useState(DEFAULT_DIRECTOR_VOICE)
  // FE-1：後端鏡頭載入狀態；本機編輯後 dirty=true 標「未存檔」（本版不新增存檔 API）。
  const [backendLoaded, setBackendLoaded] = useState(false)
  const [beats, setBeats] = useState<BeatTable>({ status: 'not_built', revision: 0, beats: [] })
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
  const [batchRunning, setBatchRunning] = useState(false)
  const [batchMessage, setBatchMessage] = useState<string | null>(null)
  const [batchPlan, setBatchPlan] = useState<BatchPlanSummary | null>(null)
  const batchGuard = useRef(createScopedRequestGuard())
  // 字幕模式：預設本層自動上字幕；false = 輸出無字幕純淨片（交給 CutPilot）。
  const [noSubtitles, setNoSubtitles] = useState(true)
  const burnSubtitles = !noSubtitles
  const [audioModeRaw, setAudioModeRaw] = useState<AudioMode | null>(null)
  const [voiceTrack, setVoiceTrack] = useState('')
  // 逐鏡白模覆寫（鏡頭 id → use／skip）；未覆寫者依自動評估。
  const [blockingOverrides, setBlockingOverrides] = useState<Record<string, BlockingDecision>>({})
  const [modelOpen, setModelOpen] = useState(false)
  const [outputMode, setOutputMode] = useState<OutputMode>('short_drama')
  const [refCap, setRefCap] = useState(MINIMAX_REF_DEFAULT)
  const [characterRefs, setCharacterRefs] = useState<string[]>([])
  const [refmod, setRefmod] = useState({ name: '', strength: 1 })
  const [musicUrl, setMusicUrl] = useState('')
  const [dirStatus, setDirStatus] = useState<DirectorStatus | null>(null)
  // W4131 F1：production 鏡頭不可用時，改由 director-workflow status 建成果鏡頭卡。
  const [statusShots, setStatusShots] = useState(false)
  const shotLoadRef = useRef<'pending' | 'loaded' | 'empty' | 'error'>('pending')
  const dirStatusRef = useRef<DirectorStatus | null>(null)
  const [assembleStatus, setAssembleStatus] = useState<'idle' | 'loading' | 'failed' | 'done'>('idle')
  const [plan, setPlan] = useState<DirectorPlanResult | null>(null)
  const [planStatus, setPlanStatus] = useState<'idle' | 'loading' | 'failed'>('idle')
  const [models, setModels] = useState<ModelOverview>(DEFAULT_MODEL_OVERVIEW)
  const [modelStatus, setModelStatus] = useState<ModelPanelStatus>('fallback')
  const [modelError, setModelError] = useState<string | null>(null)

  // 切換專案（同路由換參數、元件不重掛）時重置全部狀態，新專案不得殘留舊專案鏡頭／標記。
  useEffect(() => {
    dirtyRef.current = false
    setBackendLoaded(false)
    setBackendError(false)
    setDirty(false)
    shotLoadRef.current = 'pending'
    dirStatusRef.current = null
    setStatusShots(false)
    setScript(SAMPLE_SCRIPT)
    setShots(parseDirectorScript(SAMPLE_SCRIPT))
  }, [projectId])

  // W4131 F1：production 鏡頭載入失敗／空清單時，用 status 的 generated＋各鏡 URL 建卡；已載入或使用者已編輯則不覆蓋。
  const tryStatusShots = useCallback((v: DirectorStatus | null) => {
    if (v == null || dirtyRef.current || shotLoadRef.current === 'loaded') return
    const cards = shotsFromStatus(v)
    if (!cards.length) return
    setShots(cards)
    setScript(shotsToScriptText(cards))
    setStatusShots(true)
  }, [])

  useEffect(() => {
    try {
      setOutputMode(normalizeOutputMode(localStorage.getItem(`pf-output-mode:${projectId}`)))
      setRefCap(Number(localStorage.getItem(`pf-ref-cap:${projectId}`)) || MINIMAX_REF_DEFAULT)
    } catch { /* 無 localStorage：用預設 */ }
  }, [projectId])
  useEffect(() => {
    let cancelled = false
    setDirStatus(null)
    setCharacterRefs([])
    dirStatusRef.current = null
    if (projectId == null) return undefined
    fetchDirectorStatus(projectId)
      .then((v) => {
        if (cancelled) return
        setDirStatus(v)
        dirStatusRef.current = v
        tryStatusShots(v)
      })
      .catch(() => { if (!cancelled) setDirStatus(null) })
    return () => { cancelled = true }
  }, [projectId, tryStatusShots])
  const progress = progressFromStatus(shots, dirStatus)
  const runAssemble = () => {
    if (projectId == null) return
    const expected = shots.filter((s) => s.selected).map((s) => s.shot_no)
    setAssembleStatus('loading')
    assembleDirector({ project_id: projectId, mode: outputMode, expected_shots: expected, no_subtitles: noSubtitles, audio_mode: audioMode, ...(musicUrl.trim() ? { music_url: musicUrl.trim() } : {}) })
      .then(() => fetchDirectorStatus(projectId))
      .then((v) => { setDirStatus(v); setAssembleStatus('done') })
      .catch(() => setAssembleStatus('failed'))
  }
  const runPlan = () => {
    const video = models.capabilities.find((c) => c.capability === 'video')
    const req = video
      ? buildPlanRequest({
          shots, mode: outputMode, refCap,
          selectedModels: effectiveSelections(video).ids,
          allowedModels: video.options.filter((o) => o.available).map((o) => o.id),
          characterRefs: effectiveCharacterRefs, extraRefs: [], projectId: projectId ?? undefined, refmod, noSubtitles, audioMode,
        })
      : null
    if (!req) { setPlanStatus('failed'); return }
    setPlanStatus('loading')
    planDirectorShots(req).then((result) => { setPlan(result); setPlanStatus('idle') }).catch(() => setPlanStatus('failed'))
  }
  const changeMode = (mode: OutputMode) => {
    setOutputMode(mode)
    try { localStorage.setItem(`pf-output-mode:${projectId}`, mode) } catch { /* ignore */ }
  }
  const changeRefCap = (cap: number) => {
    setRefCap(cap)
    try { localStorage.setItem(`pf-ref-cap:${projectId}`, String(cap)) } catch { /* ignore */ }
  }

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
    batchGuard.current.invalidate(projectId)
    setBatchRunning(false)
    setBatchPlan(null)
    setNoSubtitles(true)
    setAudioModeRaw(null)
    setVoiceTrack('')
    setBlockingOverrides({})
    setModels(DEFAULT_MODEL_OVERVIEW)
    setModelStatus('fallback')
    setModelError(null)
    setView('script')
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

  /** 套用本機計算好的新選擇；後端可用時把整個複選清單（主模型在前）寫入專案同步。 */
  const applyModelChoice = (capability: string, local: ReturnType<typeof selectModel>) => {
    if (!local.ok) {
      setModelError(local.code === 'OPTION_UNAVAILABLE' ? '此模型目前不可用，無法選擇' : '無效的模型選項')
      return
    }
    if (modelStatus !== 'ready' || !projectId) {
      setModels(local.overview) // 後端不可用：僅本機預覽
      return
    }
    const ids = selectedIdsOf(local.overview.capabilities.find((item) => item.capability === capability)!)
    setModelStatus('saving')
    const token = modelGuard.current.begin(projectId)
    const stale = () => !modelGuard.current.isCurrent(token, projectIdRef.current)
    void saveModelSelection(projectId, capability, ids, models.revision)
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

  const onSelectModel = (capability: string, optionId: string) => {
    setModelError(null)
    applyModelChoice(capability, selectModel(models, capability, optionId))
  }

  const onToggleExtraModel = (capability: string, optionId: string) => {
    setModelError(null)
    applyModelChoice(capability, toggleExtraModel(models, capability, optionId))
  }

  useEffect(() => {
    if (!projectId) return
    const controller = new AbortController()
    void fetchDirectorShots(projectId, (pid, signal) => productionApi.view(pid, signal), controller.signal)
      .then((backendShots) => {
        if (controller.signal.aborted || dirtyRef.current) return
        if (!backendShots.length) {
          shotLoadRef.current = 'empty'
          tryStatusShots(dirStatusRef.current) // W4131 F1：production 無鏡頭 → 改用成果鏡頭
          return
        }
        shotLoadRef.current = 'loaded'
        setShots(backendShots)
        setScript(shotsToScriptText(backendShots))
        setBackendLoaded(true)
      })
      .catch(() => {
        if (!controller.signal.aborted) {
          shotLoadRef.current = 'error'
          setBackendError(true)
          tryStatusShots(dirStatusRef.current) // W4131 F1：production 載入失敗 → 改用成果鏡頭
        }
      })
    return () => controller.abort()
  }, [projectId, tryStatusShots])

  // H3-1：節拍表唯讀載入；失敗時 fail-closed 為「尚未建立」，並隨專案切換重置。
  useEffect(() => {
    setBeats({ status: 'not_built', revision: 0, beats: [] })
    if (!projectId) return
    const controller = new AbortController()
    void fetchDirectorBeats(projectId, (pid, signal) => productionApi.view(pid, signal), controller.signal)
      .then((table) => {
        if (!controller.signal.aborted) setBeats(table)
      })
      .catch(() => undefined)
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
  const blockingDecisions = useMemo(() => effectiveBlockingDecisions(shots, blockingOverrides), [shots, blockingOverrides])
  const currentIndex = WORKBENCH_TABS.findIndex((t) => t.key === view)
  const gate: GateState = useMemo(
    () => ({
      shots,
      turnaroundCharacterIds: turnaroundIds,
      turnaroundLocks,
      shotsConfirmedFingerprint: shotsConfirmedFp,
      whiteboxConfirmation,
      whiteboxRevision,
      whiteboxHasPreview: blockCurrent,
      shotBlockingDecisions: blockingDecisions,
    }),
    [shots, turnaroundIds, turnaroundLocks, shotsConfirmedFp, whiteboxConfirmation, whiteboxRevision, blockCurrent, blockingDecisions],
  )
  const batchEnabled = canStartBatch(gate, batchRunning)
  // 確認內容一變動（鏡頭、鎖定、白模、字幕模式），已建立的任務紀錄即視為過期，需重新建立。
  useEffect(() => {
    setBatchPlan(null)
    setBatchMessage(null)
  }, [shots, turnaroundLocks, shotsConfirmedFp, whiteboxConfirmation, whiteboxRevision, burnSubtitles, blockingOverrides, models])
  const onStartBatch = () => {
    if (!canStartBatch(gate, batchRunning)) return
    if (!projectId) return
    // 只建立並落盤批量計畫（後端標記 queued_awaiting_gpu_approval）；本頁絕不啟動任何生成／GPU。
    const built = buildBatchRequest(gate, { burnSubtitles, blockingJobId: blockPreview?.meta.job_id ?? null, decisions: blockingDecisions })
    if (!built.ok) {
      setBatchMessage(
        built.code === 'DURATION_OUT_OF_RANGE' ? '有鏡頭秒數超出 0–15 秒，請先修正分鏡。' : built.code === 'BLOCKING_JOB_UNKNOWN' ? '找不到白模任務，請重新生成白模。' : '確認閘門尚未全部通過。',
      )
      return
    }
    const token = batchGuard.current.begin(projectId)
    setBatchRunning(true)
    setBatchMessage(null)
    void createBatchGenerate(projectId, built.body)
      .then((plan) => {
        if (!batchGuard.current.isCurrent(token, projectIdRef.current)) return
        setBatchPlan(plan)
        setBatchMessage(`已建立批量任務 ${plan.batchJobId.slice(0, 8)}（${active.length} 鏡，${plan.burnSubtitles ? '含字幕' : '無字幕純淨片'}）；狀態：等待 GPU 核准，尚未開始生成。`)
      })
      .catch((cause) => {
        if (!batchGuard.current.isCurrent(token, projectIdRef.current)) return
        setBatchMessage(cause instanceof Error && cause.message ? `建立批量任務失敗：${cause.message}` : '建立批量任務失敗')
      })
      .finally(() => {
        if (batchGuard.current.isCurrent(token, projectIdRef.current)) setBatchRunning(false)
      })
  }

  const go = (delta: number) => {
    const next = WORKBENCH_TABS[currentIndex + delta]
    if (next) setView(next.key)
  }
  const audioMode = normalizeAudioMode(audioModeRaw, outputMode)
  const effectiveCharacterRefs = dirStatus?.character_refs?.length ? dirStatus.character_refs : characterRefs

  const shotRows = shots.filter((row) => row.selected).map((row) => ({ shotNo: row.shot_no, title: row.narration, ready: dirStatus?.generated.includes(row.shot_no) ?? false }))
  const lockedCount = turnaroundIds.filter((cid) => Object.prototype.hasOwnProperty.call(turnaroundLocks, cid)).length
  const badges: Partial<Record<WorkbenchTabKey, string>> = {
    script: `${active.length} 鏡`,
    cast: effectiveCharacterRefs.length ? `${effectiveCharacterRefs.length} 張參考` : turnaroundIds.length ? `${lockedCount}/${turnaroundIds.length} 已鎖` : '',
    audio: noSubtitles ? '無字幕' : '',
    output: dirStatus?.assembled_url ? '已有成片' : progress.generatedCount ? `${progress.generatedCount}/${active.length}` : '',
  }

  return (
    <AppShell active={undefined} wide flush hideFooter>
      <div className="dc-page">
        <header className="dc-head">
          <div className="dc-head-main">
            <p className="dc-kicker">導演台{projectId ? ` · 專案 #${projectId}` : ''}</p>
            <h1>導演工作台</h1>
          </div>
          <div className="dc-head-tools">
            <div role="radiogroup" aria-label="產出模式" className="dc-mode-switch">
              {(Object.keys(OUTPUT_MODES) as OutputMode[]).map((key) => (
                <label key={key} className={outputMode === key ? 'is-active' : undefined}>
                  <input type="radio" name="dc-output-mode" value={key} checked={outputMode === key} onChange={() => changeMode(key)} data-testid={`mode-${key}`} />
                  {OUTPUT_MODES[key].label}
                </label>
              ))}
            </div>
            <button type="button" className="pf-btn pf-btn-ghost" aria-expanded={modelOpen} onClick={() => setModelOpen((v) => !v)} data-testid="model-settings-toggle">
              模型自選設定
            </button>
          </div>
        </header>
        <WorkbenchTabs value={view} onChange={setView} badges={badges} />

        <main className="dc-body" id={`dc-panel-${view}`} role="tabpanel" aria-labelledby={`dc-tab-${view}`}>
          {modelOpen && <ModelSettingsPanel overview={models} status={modelStatus} error={modelError} onSelect={onSelectModel} onToggleExtra={onToggleExtraModel} />}
          {view === 'script' && (
            <DirectorSplit
              left={
                <>
                  <ScriptStagePanel
                    value={script}
                    shots={shots}
                    dirty={dirty}
                    backendLoaded={backendLoaded}
                    backendError={backendError}
                    statusShots={statusShots}
                    onChangeScript={editScript}
                    onChangeShots={editShots}
                  />
                  <Step1SummaryPanel
                    shots={shots}
                    confirmedFingerprintMatches={shotsConfirmedFp === shotsFingerprint(shots)}
                    characterCount={turnaroundIds.length}
                    lockedCount={lockedCount}
                  />
                  <GateStatusPanel
                    title="確認腳本與分鏡"
                    blockers={step1Blockers(gate)}
                    actionLabel="確認腳本與分鏡"
                    actionDisabled={shots.length === 0 || active.length === 0}
                    onAction={() => setShotsConfirmedFp(shotsFingerprint(shots))}
                  />
                </>
              }
              right={
                <StoryboardStagePanel
                  shots={shots}
                  dirty={dirty}
                  onToggle={(id) => editShots(shots.map((row) => (row.id === id ? { ...row, selected: !row.selected } : row)))}
                  onDuration={(id, durationSec) => editShots(shots.map((row) => (row.id === id ? { ...row, durationSec } : row)))}
                  beats={beats}
                  onGrammar={(id, patch) => editShots(shots.map((row) => (row.id === id ? { ...row, ...patch } : row)))}
                />
              }
            />
          )}
          {view === 'cast' && (
            <DirectorSplit
              left={
                <TurnaroundPreviewPanel
                  projectId={projectId}
                  locked={locked}
                  onToggleLock={() => setLocked((value) => !value)}
                  lockedAssetIds={Object.keys(turnaroundLocks)}
                  statusRefs={dirStatus?.character_refs}
                  onCharacterRefs={(pid, urls) => {
                    if (pid === projectIdRef.current) setCharacterRefs(urls)
                  }}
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
              }
              right={
                <CastLockPanel
                  refCap={refCap}
                  onRefCap={changeRefCap}
                  refmod={refmod}
                  onRefmod={setRefmod}
                  lockedRefCount={effectiveCharacterRefs.length}
                />
              }
            />
          )}
          {view === 'audio' && (
            <DirectorSplit
              left={
                <AudioSubtitlePanel
                  noSubtitles={noSubtitles}
                  onNoSubtitles={setNoSubtitles}
                  audioMode={audioMode}
                  onAudioMode={setAudioModeRaw}
                  musicUrl={musicUrl}
                  onMusicUrl={setMusicUrl}
                  voiceTrack={voiceTrack}
                  onVoiceTrack={setVoiceTrack}
                />
              }
              right={<LipsyncFinalPreviewPanel shots={active} locked={locked} voice={voice} onVoiceChange={setVoice} />}
            />
          )}
          {view === 'output' && (
            <DirectorSplit
              left={
                <>
                  <WorkflowModePanel
                    mode={outputMode}
                    onApplyRhythm={() => editShots(applyModeRhythm(shots, outputMode))}
                    onPlan={runPlan}
                    planStatus={planStatus}
                    plan={plan}
                    progress={{
                      characterCount: turnaroundIds.length,
                      lockedCount,
                      shotCount: shots.length,
                      shotsConfirmed: shotsConfirmedFp === shotsFingerprint(shots),
                      generatedCount: progress.generatedCount,
                      assembled: progress.assembled,
                    }}
                    onAssemble={runAssemble}
                    assembleStatus={assembleStatus}
                    canAssemble={shots.some((s) => s.selected) && progress.generatedCount === shots.filter((s) => s.selected).length}
                    assembledUrl={dirStatus?.assembled_url ?? null}
                    assembledStale={dirStatus?.assembled_stale ?? false}
                    shotRows={shotRows}
                  />
                  <BatchSummaryPanel
                    shots={active}
                    whiteboxMode={whiteboxConfirmation?.mode === 'whitebox' && !whiteboxNotNeeded(gate) ? 'approved' : 'skipped'}
                    whiteboxShotCount={active.filter((s) => blockingDecisions[s.id] === 'use').length}
                    burnSubtitles={burnSubtitles}
                    models={models}
                  />
                  <BatchGeneratePanel
                    shotCount={active.length}
                    enabled={batchEnabled}
                    running={batchRunning}
                    done={batchPlan !== null}
                    message={batchMessage}
                    onStart={onStartBatch}
                  />
                </>
              }
              right={
                <>
                  <details className="pf-card dc-fold">
                    <summary>白模走位預演（選用）</summary>
                    <ShotAssessmentPanel
                      shots={active}
                      decisions={blockingDecisions}
                      onDecide={(shotId, decision) => setBlockingOverrides((cur) => ({ ...cur, [shotId]: decision }))}
                    />
                    <WhiteboxPreviewPanel
                      shots={active}
                      previewUrl={blockPreview?.url ?? null}
                      previewCurrent={blockCurrent}
                      status={blockStatus}
                      errorText={blockError}
                      confirmed={whiteboxConfirmed(gate)}
                      confirmedMode={whiteboxNotNeeded(gate) ? 'skipped' : (whiteboxConfirmation?.mode ?? null)}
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
                    <GateStatusPanel title="白模確認" blockers={step2Blockers(gate)} />
                  </details>
                  <GpuApprovalPanel
                    projectId={projectId}
                    batchPlan={batchPlan}
                    videoModelId={models.capabilities.find((c) => c.capability === 'video')?.selected ?? null}
                  />
                  <OutputLayerPanel projectId={projectId} batchPlan={batchPlan} />
                  <details className="pf-card dc-fold">
                    <summary>管線儀表、歷史與對嘴</summary>
                    <PipelineDashboardPanel projectId={projectId} />
                    <DirectorHistoryPanel projectId={projectId} />
                    <LipsyncPanel projectId={projectId} />
                  </details>
                </>
              }
            />
          )}
          {(view === 'script' || view === 'output') && <ConfirmationCardPanel projectId={projectId} />}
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
          <button type="button" className="pf-btn pf-btn-lime" disabled={currentIndex === WORKBENCH_TABS.length - 1} onClick={() => go(1)}>
            下一步 <ChevronRight size={16} aria-hidden />
          </button>
        </footer>
      </div>
    </AppShell>
  )
}
