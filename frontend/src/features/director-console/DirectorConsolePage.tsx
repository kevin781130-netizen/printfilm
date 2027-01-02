import { EpisodeSidebar } from './DirectorV3Panels'
import MvStudioPanel from './MvStudioPanel'
import MvVisualAnchors from './MvVisualAnchors'
import { acceptDirectorFile } from './LocalFile'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useLocation, useParams } from 'react-router-dom'
import ModelsPage from './ModelsPage'
import StrataGenerate from './StrataGenerate'
import { asEmotion } from '../../lib/directorV7'
import { engineKey, parseTtsAvailable, parseVoiceList, reconcileCastVoices, resolveVoice, voiceLabel, voicesForEngine, type Voice } from '../../lib/directorVoices'
import { effectiveShotPrompt, skillPromptsOf, syncCameraPrefixToScript } from '../../lib/directorV8'
import { parseSkillState } from '../../lib/directorSkill'
import { DEFAULT_SETTINGS, VIEW_LABELS, applyGeneratedScript, loadSettings, parseGeneratedScript, parseLoraList, parseView, randomSeed, settingsKey, type DirectorSettings, type DirectorView } from '../../lib/directorV6'
import AppShell from '../../components/layout/AppShell'
import {
  DEFAULT_DIRECTOR_VOICE,
  canStartBatch,
  createScopedRequestGuard,
  parseDirectorScript,
  selectedShots,
  shotsFingerprint,
  shotsToScriptText,
  formatDuration,
  step1Blockers,
  totalDuration,
  step2Blockers,
  whiteboxConfirmed,
  withTurnaroundLock,
  withoutTurnaroundLock,
  type DirectorShot,
  type GateState,
  type WhiteboxConfirmation,
} from '../../lib/directorConsole'
import { describeSaveError, moduleSaveState, type SaveStep } from '../../lib/modelModuleSave'
import { DEFAULT_MODEL_OVERVIEW, selectModel, toggleExtraModel, type ModelOverview } from '../../lib/modelOptions'
import { specsEqual, type BlockingPreviewMeta } from '../../lib/blockingSpec'
import { requestShotBlockingPreview, requestShotBlockingSpec, type BlockingStage } from '../../api/blocking'
import { liveWhiteboxUrl } from '../../lib/liveWhitebox'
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
import ShotAssessmentPanel from './ShotAssessmentPanel'
import PrepDrawer from './PrepDrawer'
import ShotStage from './ShotStage'
import { effectiveShotLoras, followGlobalLora, setCustomLoras, type ShotLoraOverrides } from '../../lib/directorShotLora'
import GlobalBar from './GlobalBar'
import BeatTablePanel from './BeatTablePanel'
import CharGen from './CharGen'
import { applyCameraChoice, applyGeneratedCharacter, blockoutFollowedFields, cameraForPrompt, planShotCamera, syncNarrationForBlockout, type CameraField } from '../../lib/directorV9'
import SceneBible from './SceneBible'
import { applyDialogueDurations, mediaForSend, wavSeconds } from '../../lib/directorAvSync'
import { API_BASE } from '../../api/client'
import { emptyScenes, placeSceneMedia, sameMedia, sceneDirection, sceneSlotsOf, scenesFromStatus, type SceneSlot, type ShotScene } from '../../lib/directorV10'
import { AUTOSAVE_MS, SAVE_LABELS, buildWorkspaceSnapshot, parseWorkspace, withStatusVideos, type RestoredWorkspace, type SaveState } from '../../lib/directorV11'
import ActorLibrary from './ActorLibrary'
import { cancelBatchRender, fetchBatchStatus, fetchBlockingClips, fetchDirectorLibraryAssets, saveActor, startBatchRender } from '../../api/directorAbsorb'
import { BATCH_POLL_MS, applyActorToCast, applyBatchResults, batchNote, buildBatchRenderBody, isBatchFinal, type BatchJob } from '../../lib/directorV12'
import CastRow from './CastRow'
import CastLockPanel from './CastLockPanel'
import BatchSummaryPanel from './BatchSummaryPanel'
import WorkflowModePanel from './WorkflowModePanel'
import { useGpuConfirm, regenErrorText } from './GpuConfirm'
import { fetchTtsVoices, assembleDirector, fetchDirectorStatus, planDirectorShots, renderDirectorShots, createDialogueAudio, fetchDirectorLoras, fetchProjectLoras, saveProjectLoras, type ProjectLoras, generateDirectorScript, fetchDirectorSkill, fetchDirectorWorkspace, saveDirectorWorkspace, mvSliceVocal, type DirectorPlanResult, type MvAutoShotsResult } from '../../api/directorWorkflow'
import { effectiveSelection, effectiveSelections } from '../../lib/modelOptions'
import { MINIMAX_REF_DEFAULT, applyModeRhythm, buildPlanRequest, normalizeAudioMode, progressFromStatus, OUTPUT_MODES, shotsFromStatus, type DirectorStatus, type OutputMode } from '../../lib/directorWorkflow'
import { addShot, fitCharacterRefs, markManual, mergeParsedShots, prefillShotParams, removeShot, type MediaItem, type ShotMediaMap } from '../../lib/shotMedia'
import { addCast, castRefUrls, isPlaceholderNarration, removeCast, setCastField, syncPrimaryCast, type CastSlot } from '../../lib/castSlots'
import { useVoicePreview } from './useVoicePreview'
import { buildSingleShotRender, confirmProgress } from '../../lib/directorV4'
import { lipsyncShot } from '../../api/directorWorkflow'
import { formatH3ShotPrompt, placeDialogueAudio, placeholderWav, type CastRef, type RoleSlot } from '../../lib/directorV5'
import type { DialogueRow } from './ShotDialogue'
import { type ModelPanelStatus } from './ModelSettingsPanel'
import './directorConsole.css'

const SAMPLE_SCRIPT = '# 開場：台北夜空\n賽車駛過舊街,霓虹燈反射在車身上\n# 轉折：巷口甩尾\n輪胎摩擦地面,煙霧竄起'

/** 導演台三步：確認（腳本＋分鏡＋三視圖）→ Blender 白模走位預演 → 視覺參考成片生成。 */
export default function DirectorConsolePage() {
  const { id, projectId: projectIdParam } = useParams()
  const projectId = Number(id ?? projectIdParam) || null
  // W4144 單頁三區：頂部前置抽屜（可折疊）＋中央分鏡主舞台＋底部全局出片列（可展開）。
  const [prepOpen, setPrepOpen] = useState(true)
  const [barOpen, setBarOpen] = useState(false)
  const [shotMedia, setShotMedia] = useState<ShotMediaMap>({})
  // W4176：場景 1–3 定稿與每鏡綁定（0＝無場景）。
  const [scenes, setScenes] = useState<SceneSlot[]>(emptyScenes)
  const [shotScenes, setShotScenes] = useState<Record<string, ShotScene>>({})
  const [fitMessage, setFitMessage] = useState<string | null>(null)
  const [advOpen, setAdvOpen] = useState(false)
  const [cast, setCast] = useState<CastSlot[]>([])
  const castRestoredRef = useRef(false)
  const [script, setScript] = useState(SAMPLE_SCRIPT)
  const [shots, setShots] = useState<DirectorShot[]>(() => prefillShotParams(parseDirectorScript(SAMPLE_SCRIPT)))
  const [locked, setLocked] = useState(false)
  const [voice, setVoice] = useState(DEFAULT_DIRECTOR_VOICE)
  const [confirmedShots, setConfirmedShots] = useState<Record<string, boolean>>({})
  const [regenId, setRegenId] = useState<string | null>(null)
  const [regenNote, setRegenNote] = useState<{ id: string; text: string; error: boolean } | null>(null)
  const [askGpu, gpuConfirmNode] = useGpuConfirm()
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
  const [shotsConfirmedFp, setShotsConfirmedFp] = useState<string | null>(null)
  const [whiteboxConfirmation, setWhiteboxConfirmation] = useState<WhiteboxConfirmation | null>(null)
  const [whiteboxRevision, setWhiteboxRevision] = useState(0)
  // W4217：白模折疊展開才載入最新預演（避免主流程載入時打 blocking/latest 舊路由）。
  const [blockPreview, setBlockPreview] = useState<{ meta: BlockingPreviewMeta; url: string; stages: BlockingStage[]; version: string; projectId: number } | null>(null)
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
  const [dialogues, setDialogues] = useState<Record<string, DialogueRow[]>>({})
  const [inherit, setInherit] = useState<Record<string, boolean>>({})
  const [musicName, setMusicName] = useState('')
  // 逐鏡白模覆寫（鏡頭 id → use／skip）；未覆寫者依自動評估。
  const [blockingOverrides, setBlockingOverrides] = useState<Record<string, BlockingDecision>>({})
  const location = useLocation()
  const view: DirectorView = parseView(location.search)
  const [seeds, setSeeds] = useState<Record<string, number>>({})
  // W4301：每鏡自訂 LoRA 覆蓋（沒有該鏡＝跟隨模型頁全域影片 LoRA）；隨工作台存檔／還原。
  const [loraOverrides, setLoraOverrides] = useState<ShotLoraOverrides>({})
  const [settings, setSettingsRaw] = useState<DirectorSettings>(() => loadSettings(typeof localStorage === 'undefined' ? null : localStorage, null))
  const [loraSave, setLoraSave] = useState<{ pid: number | null; saved: ProjectLoras | null; busy: boolean; error: boolean }>({ pid: null, saved: null, busy: true, error: false })
  const loraRequest = useRef(0)
  const savedDetailsRef = useRef<ProjectLoras | null>(null)
  useEffect(() => {
    const version = ++loraRequest.current
    if (projectId == null) return
    savedDetailsRef.current = null
    setLoraSave({ pid: projectId, saved: null, busy: true, error: false })
    fetchProjectLoras(projectId).then((saved) => {
      if (loraRequest.current !== version) return
      savedDetailsRef.current = saved
      if (saved) setSettingsRaw((current) => ({ ...current, ...saved }))
      setLoraSave({ pid: projectId, saved, busy: false, error: false })
    }).catch(() => {
      if (loraRequest.current === version) setLoraSave({ pid: projectId, saved: null, busy: false, error: true })
    })
    return () => { loraRequest.current++ }
  }, [projectId])

  const confirmedLoras = loraSave.pid === projectId ? loraSave.saved : null
  const loraStatus = loraSave.pid !== projectId || loraSave.busy ? 'saving' : loraSave.error ? 'error' : 'dirty'
  const [legacyOutput, setLegacyOutput] = useState<Pick<DirectorSettings, 'aspectRatio' | 'resolution'>>(
    () => loadSettings(null, null))
  const output = { aspectRatio: confirmedLoras?.aspectRatio ?? legacyOutput.aspectRatio,
    resolution: confirmedLoras?.resolution ?? legacyOutput.resolution }
  const [loras, setLoras] = useState<{ image: string[]; video: string[]; status: 'loading' | 'ready' | 'error' }>({ image: [], video: [], status: 'loading' })
  const [strataBusy, setStrataBusy] = useState(false)
  const [strataNote, setStrataNote] = useState<{ text: string; error: boolean } | null>(null)
  // W4166：生效 SKILL 名稱（後端 /skill）＋生稿回傳的每鏡 skill_prompt；自動合成台詞的世代（新一輪生稿作廢舊的）。
  const [skillName, setSkillName] = useState('')
  const [skillPrompts, setSkillPrompts] = useState<Record<string, string>>({})
  const autoAudioGen = useRef(0)
  useEffect(() => {
    let live = true
    fetchDirectorSkill().then((raw) => { if (live) setSkillName(parseSkillState(raw).active) }).catch(() => { if (live) setSkillName(parseSkillState(null).active) })
    return () => { live = false }
  }, [])
  const [outputMode, setOutputMode] = useState<OutputMode>('short_drama')
  const [refCap, setRefCap] = useState(MINIMAX_REF_DEFAULT)
  const [characterRefs, setCharacterRefs] = useState<string[]>([])
  const [refmod, setRefmod] = useState({ name: '', strength: 1 })
  const [musicUrl, setMusicUrl] = useState('')
  // W4237 MV V2：左側 2 格視覺錨點——主視覺定調（全片鎖色調）與歌手造型（僅貼 🎤 對唱鏡）。
  const [mvKeyVisual, setMvKeyVisual] = useState<string | null>(null)
  const [mvSinger, setMvSinger] = useState<string | null>(null)
  const [mvSliceNote, setMvSliceNote] = useState<{ id: string; text: string; error: boolean } | null>(null)
  // W4217：台詞對嘴微調（ms，-200～+200，預設 0）；非零時組裝帶 audio_offset_ms（422 自動降級）。
  const [audioOffsetMs, setAudioOffsetMs] = useState(0)
  const [dirStatus, setDirStatus] = useState<DirectorStatus | null>(null)
  // W4131 F1：production 鏡頭不可用時，改由 director-workflow status 建成果鏡頭卡。
  const [statusShots, setStatusShots] = useState(false)
  const shotLoadRef = useRef<'pending' | 'loaded' | 'empty' | 'error'>('pending')
  const dirStatusRef = useRef<DirectorStatus | null>(null)
  const [assembleStatus, setAssembleStatus] = useState<'idle' | 'loading' | 'failed' | 'done'>('idle')
  // W4241：卡點組裝降級簡短提示（舊後端不支援 music_only/shot_durations 時顯示）。
  const [assembleNote, setAssembleNote] = useState<string | null>(null)
  const [plan, setPlan] = useState<DirectorPlanResult | null>(null)
  const [planStatus, setPlanStatus] = useState<'idle' | 'loading' | 'failed'>('idle')
  const [models, setModels] = useState<ModelOverview>(DEFAULT_MODEL_OVERVIEW)
  // W4179：模型頁選定的語音 TTS 引擎（試聽與台詞合成都帶上）。
  const ttsCap = models.capabilities.find((c) => c.capability === 'tts')
  const ttsEngine = ttsCap ? effectiveSelection(ttsCap).id : null
  const preview = useVoicePreview(ttsEngine)
  // W4191：聲線清單跟著 TTS 引擎換。先放內建表（source=pending），後端回應後完全改用後端清單；後端沒有／離線則定案用內建表。
  // W4285：available 誠實反映本機 TTS 是否啟動；未啟動時聲線下拉與試聽／鎖定停用。
  // W4352：模型清單／TTS 聲線只在專案或引擎切換時讀；頁面若在後端離線或剛修好前開啟，會一直停在離線預設。
  // 離線預設（modelStatus=fallback）或 TTS 未啟動時，視窗取得焦點／分頁可見／每 15 秒自動重讀一次。
  const [refreshTick, setRefreshTick] = useState(0)
  const needsRefreshRef = useRef(false)
  useEffect(() => {
    const bump = () => { if (needsRefreshRef.current && document.visibilityState !== 'hidden') setRefreshTick((n) => n + 1) }
    const timer = window.setInterval(bump, 15000)
    window.addEventListener('focus', bump)
    document.addEventListener('visibilitychange', bump)
    return () => { window.clearInterval(timer); window.removeEventListener('focus', bump); document.removeEventListener('visibilitychange', bump) }
  }, [])
  const [voiceList, setVoiceList] = useState<{ engine: string; voices: Voice[]; source: 'pending' | 'backend' | 'fallback'; available: boolean }>(() => ({ engine: engineKey(ttsEngine), voices: voicesForEngine(ttsEngine), source: 'pending', available: true }))
  const voices = voiceList.voices
  const [voiceNote, setVoiceNote] = useState<string | null>(null)
  // 模型設定讀取結束（成功或失敗）前，ttsEngine 只是預設值，不能拿它的清單去改角色聲線。
  const [modelsSettled, setModelsSettled] = useState(false)
  useEffect(() => {
    const engine = engineKey(ttsEngine)
    setVoiceList({ engine, voices: voicesForEngine(ttsEngine), source: 'pending', available: true })
    if (!ttsEngine) { setVoiceList({ engine, voices: voicesForEngine(ttsEngine), source: 'fallback', available: true }); return }
    const ctl = new AbortController()
    fetchTtsVoices(ttsEngine, ctl.signal)
      .then((raw) => ({ list: parseVoiceList(raw), available: parseTtsAvailable(raw) }))
      .catch(() => null)
      .then((r) => { if (!ctl.signal.aborted) setVoiceList({ engine, voices: r?.list ?? voicesForEngine(ttsEngine), source: r?.list ? 'backend' : 'fallback', available: r?.available ?? true }) })
    return () => ctl.abort()
  }, [ttsEngine, refreshTick])
  const [modelStatus, setModelStatus] = useState<ModelPanelStatus>('fallback')
  const [modelError, setModelError] = useState<string | null>(null)
  needsRefreshRef.current = modelStatus === 'fallback' || !voiceList.available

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
    setShots(prefillShotParams(parseDirectorScript(SAMPLE_SCRIPT)))
  }, [projectId])

  // W4131 F1：production 鏡頭載入失敗／空清單時，status 結果僅在「有真實標題」時才作腳本來源；
  // 完全無可用腳本資料（無結果或全部空殼）才顯示範例並標示「本機範例」。
  const tryStatusShots = useCallback(async (v: DirectorStatus | null, fallback: boolean) => {
    if (v == null || dirtyRef.current || shotLoadRef.current === 'loaded') return
    const cards = shotsFromStatus(v)
    if (!cards.length || cards.every((c) => isPlaceholderNarration(c.narration))) {
      // 完全無可用腳本資料（無結果，或全部為空殼標題）：不把空殼降級成示範稿，
      // 改顯示範例並標示「本機範例」（W4343：成果檔只作已生成成果疊加，不得當腳本來源）。
      if (fallback) {
        setShots(prefillShotParams(parseDirectorScript(SAMPLE_SCRIPT)))
        setScript(SAMPLE_SCRIPT)
      }
      return
    }
    setShots(prefillShotParams(cards))
    setScript(shotsToScriptText(cards))
    setStatusShots(true)
  }, [])

  useEffect(() => {
    try {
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
        tryStatusShots(v, true) // true = show sample if no status shots on initial load
      })
      .catch(() => { if (!cancelled) setDirStatus(null) })
    return () => { cancelled = true }
  }, [projectId, tryStatusShots])
  const progress = progressFromStatus(shots, dirStatus)
  const pickFile = (file: File) => acceptDirectorFile(projectId, file)
  // ───── W4184：長劇背景批次出片（GPU 確認 → batch-render → 每 2 秒輪詢 batch-status，逐鏡回填，完成或失敗即停）─────
  const [batch, setBatch] = useState<{ busy: boolean; text: string; error: boolean; jobId?: string; cancelling?: boolean } | null>(null)
  const pollFails = useRef(0)
  const batchTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const stopBatch = () => { if (batchTimer.current) clearTimeout(batchTimer.current); batchTimer.current = null }
  useEffect(() => { stopBatch(); setBatch(null); return stopBatch }, [projectId])
  const runBatch = () => {
    if (projectId == null || batch?.busy) return
    const body = buildBatchRenderBody(planRequestFor(shots))
    if (!body) { setBatch({ busy: false, text: '沒有可用的影片模型，無法批次出片。', error: true }); return }
    void askGpu(`背景批次出片會依序使用 GPU 生成 ${body.shots.length} 鏡。`).then((ok) => { if (ok) startBatch(body, projectId) })
  }
  const startBatch = (body: NonNullable<ReturnType<typeof buildBatchRenderBody>>, pid: number) => {
    const show = (job: BatchJob) => {
      setShots((cur) => applyBatchResults(cur, job.results))
      setBatch({ busy: !isBatchFinal(job), text: batchNote(job), error: job.status === 'failed', jobId: job.job_id, cancelling: job.cancelRequested })
    }
    const refreshStatus = () => { void fetchDirectorStatus(pid).then(setDirStatus).catch(() => undefined) }
    // W4453：單次輪詢失敗不放棄（後端重啟／暫時忙碌），連續 3 次或任務已不存在才收尾並解鎖。
    const giveUp = (text: string) => { batchTimer.current = null; setBatch((cur) => ({ busy: false, text, error: true, jobId: cur?.jobId })); refreshStatus() }
    const poll = (jobId: string) => {
      batchTimer.current = setTimeout(() => {
        fetchBatchStatus(jobId)
          .then((job) => {
            pollFails.current = 0
            show(job)
            if (isBatchFinal(job)) { batchTimer.current = null; refreshStatus() }
            else poll(jobId)
          })
          .catch((e) => {
            if ((e as { status?: number })?.status === 404) { giveUp('批次任務已不存在（後端可能已重啟），已完成的鏡頭保留在成品區。'); return }
            pollFails.current += 1
            if (pollFails.current >= 3) giveUp('無法取得批次進度（後端暫時無回應），請稍後到成品區確認已完成的鏡頭。')
            else poll(jobId)
          })
      }, BATCH_POLL_MS)
    }
    pollFails.current = 0
    setBatch({ busy: true, text: '批次出片排隊中…', error: false })
    startBatchRender(pid, body)
      .then((job) => { show(job); if (!isBatchFinal(job)) poll(job.job_id) })
      .catch((e) => setBatch({ busy: false, text: `批次出片失敗：${(e as Error)?.message || '請稍後再試'}`, error: true }))
  }
  const cancelBatch = () => {
    const jobId = batch?.jobId
    if (!jobId || !batch?.busy || batch.cancelling) return
    setBatch((cur) => (cur ? { ...cur, cancelling: true } : cur))
    cancelBatchRender(jobId)
      .then((job) => {
        setShots((cur) => applyBatchResults(cur, job.results))
        setBatch({ busy: !isBatchFinal(job), text: batchNote(job), error: false, jobId, cancelling: !isBatchFinal(job) })
        if (isBatchFinal(job)) { stopBatch(); void fetchDirectorStatus(projectId ?? 0).then(setDirStatus).catch(() => undefined) }
      })
      .catch((e) => setBatch((cur) => (cur ? { ...cur, cancelling: false, text: `取消失敗：${(e as Error)?.message || '請稍後再試'}`, error: true } : cur)))
  }
  const runAssemble = () => {
    if (projectId == null) return
    const expected = shots.filter((s) => s.selected).map((s) => s.shot_no)
    setBarOpen(true)
    setAssembleStatus('loading')
    setAssembleNote(null)
    // W4237：MV 卡點鎖原曲組裝——music_only＋主音軌＋各鏡秒數，100% 鎖死完整原曲；
    // 舊後端不收 music_only／shot_durations（422）時由 assembleDirector 平滑降級回 MV 原行為。
    if (outputMode === 'mv' && musicUrl.startsWith('/static/')) {
      const chosen = shots.filter((s) => s.selected).sort((a, b) => a.shot_no - b.shot_no)
      assembleDirector({
        project_id: projectId, mode: 'mv', expected_shots: chosen.map((s) => s.shot_no),
        audio_mode: 'music_only', music_url: musicUrl.trim(),
        shot_durations: chosen.map((s) => Math.round(s.durationSec * 1000) / 1000),
      })
        .then((res) => {
          // W4241：降級時顯示簡短提示，告知卡點組裝已降級回音樂主導。
          if (res?.degraded) setAssembleNote('卡點組裝已降級：後端不支援 music_only／shot_durations，改用音樂主導（lead），原曲音軌仍鎖定。')
        })
        .then(() => fetchDirectorStatus(projectId))
        .then((v) => { setDirStatus(v); setAssembleStatus('done') })
        .catch(() => setAssembleStatus('failed'))
      return
    }
    // W4221：短劇組裝的 audio_mode 依全片配樂是否選用——有選＝"bed"、未選＝"original"（保留原台詞音軌，T5 微調偏移才真正生效）；MV 維持原有行為。
    const hasMusic = musicUrl.startsWith('/static/')
    const assembleAudioMode = outputMode === 'short_drama' ? (hasMusic ? 'bed' : 'original') : audioMode
    assembleDirector({ project_id: projectId, mode: outputMode, expected_shots: expected, no_subtitles: noSubtitles, audio_mode: assembleAudioMode, ...(hasMusic ? { music_url: musicUrl.trim() } : {}), ...(audioOffsetMs !== 0 ? { audio_offset_ms: audioOffsetMs } : {}) })
      .then(() => fetchDirectorStatus(projectId))
      .then((v) => { setDirStatus(v); setAssembleStatus('done') })
      .catch(() => setAssembleStatus('failed'))
  }
  // W4237：拍點切鏡完成 → 回填全部 MV 鏡卡（時間碼／段落／能量／🎤 或 🎬 預設／畫面提示詞）。
  const applyMvShots = (result: MvAutoShotsResult) => {
    const base = Date.now()
    const next: DirectorShot[] = result.shots.map((s, i) => ({
      id: `mv-${base}-${i}`,
      shot_no: s.shot_no,
      narration: s.prompt_hint,
      visual: s.prompt_hint,
      durationSec: Math.round(s.duration_s * 1000) / 1000,
      selected: true,
      mv: { section: s.section, energy: s.energy, shotType: s.shot_type, startSec: s.start_s, endSec: s.end_s },
    }))
    syncScript(next)
  }
  // W4237：鏡卡二元切換——🎤 歌手對唱（可切原曲對嘴）／🎬 視覺空鏡（高動態畫面）。
  const onMvShotType = (id: string, shotType: 'singing' | 'broll') => {
    const row = shots.find((r) => r.id === id)
    if (!row) return
    const base = row.mv ?? { section: 'verse', energy: 'medium', shotType: 'broll' as const, startSec: 0, endSec: row.durationSec }
    patchShot(id, { mv: { ...base, shotType } })
  }
  // W4237：「切入此段原曲對嘴」——把該段原曲切成 24kHz WAV 放進該鏡音訊 1（原曲對嘴）。
  const runSliceVocal = (id: string) => {
    const row = shots.find((r) => r.id === id)
    if (!row || projectId == null || !musicUrl.startsWith('/static/')) return
    const mv = row.mv ?? { section: 'verse', energy: 'medium', shotType: 'singing' as const, startSec: 0, endSec: row.durationSec }
    setMvSliceNote({ id, text: '切片中…', error: false })
    mvSliceVocal(projectId, { audio_url: musicUrl.trim(), shot_no: row.shot_no, start_s: mv.startSec, end_s: mv.endSec })
      .then((r) => {
        setShotMedia((cur) => {
          const others = (cur[id] ?? []).filter((it) => it.kind !== 'audio')
          return { ...cur, [id]: [...others, { id: `mv-slice-${row.shot_no}`, kind: 'audio', url: r.url, origin: 'manual', label: `原曲對唱段 ${row.shot_no}` }] }
        })
        setMvSliceNote({ id, text: `已切入原曲對唱段（音訊 1，${r.duration_s} 秒）。`, error: false })
      })
      .catch((e) => setMvSliceNote({ id, text: `切片失敗：${(e as Error)?.message || '請稍後再試'}`, error: true }))
  }
  const planRequestFor = (list: typeof shots) => {
    const video = models.capabilities.find((c) => c.capability === 'video')
    return video
      ? buildPlanRequest({
          shots: list.map((row) => planShotCamera(row, shotMedia[row.id])), mode: outputMode, refCap,
          selectedModels: effectiveSelections(video).ids,
          allowedModels: video.options.filter((o) => o.available).map((o) => o.id),
          characterRefs: castUrls.filter((url) => url.startsWith("/static/")), extraRefs: [], projectId: projectId ?? undefined, refmod, noSubtitles, audioMode,
          // W4377：送出的素材只含有出場角色的鎖臉圖＋已指派場景圖（MV 維持原樣）。
          shotMedia: outputMode === 'mv' ? shotMedia : sendMediaMap(list),
          // W4223：模型頁選定的畫幅與解析度隨每鏡送引擎合法 size。
          aspectRatio: output.aspectRatio, resolution: output.resolution,
          // W4237：MV 視覺錨點——主視覺定調帶入每鏡圖片列尾端；歌手造型僅貼 🎤 對唱鏡。
          ...(outputMode === 'mv' ? { mvAnchors: { keyVisual: mvKeyVisual, singer: mvSinger, shotTypeOf: (sh: DirectorShot) => sh.mv?.shotType } } : {}),
          promptFor: promptForShot, seeds, lorasFor: (sh) => effectiveShotLoras(sh.id, loraOverrides, confirmedLoras?.videoLoras ?? []), dialoguesFor: (sh) => (outputMode === 'mv' ? [] : dialogues[sh.id] ?? []),
        })
      : null
  }
  const runRegen = (id: string) => {
    const shot = shots.find((row) => row.id === id)
    if (!shot || projectId == null || regenId) return
    const body = buildSingleShotRender(planRequestFor([{ ...shot, selected: true }]), shot.shot_no)
    if (!body) { setRegenNote({ id, text: '沒有可用的影片模型，無法重生成。', error: true }); return }
    void askGpu(`重生成鏡 ${shot.shot_no}（只送這一鏡）。`).then((ok) => { if (ok) startRegen(id, body) })
  }
  const startRegen = (id: string, body: NonNullable<ReturnType<typeof buildSingleShotRender>>) => {
    if (projectId == null) return
    setRegenId(id)
    setRegenNote(null)
    setConfirmedShots((cur) => ({ ...cur, [id]: false }))
    renderDirectorShots(body)
      .then(() => fetchDirectorStatus(projectId))
      .then((v) => { setDirStatus(v); setRegenNote({ id, text: '已重生成，請檢查後確認。', error: false }) })
      .catch((e) => setRegenNote({ id, text: regenErrorText(e), error: true }))
      .finally(() => setRegenId(null))
  }
  // W4201：選配對嘴精修——該鏡實際有成片 videoUrl 且有音訊時由 ShotStage 顯示；先走頁內 GpuConfirm，
  // 再呼叫真實導演台單鏡對嘴端點，完成後刷新狀態（不假裝成功；未裝 runner 由後端回 503 中文提示）。
  const runLipsync = (id: string) => {
    const shot = shots.find((row) => row.id === id)
    if (!shot || projectId == null || !shot.videoUrl) return
    void askGpu(`對嘴精修鏡 ${shot.shot_no}（使用本機 GPU，僅送這一鏡）。`).then((ok) => {
      if (!ok) return
      lipsyncShot(projectId, shot.shot_no)
        .then(() => fetchDirectorStatus(projectId))
        .then((v) => {
          setDirStatus(v)
          // W4209/W4213：刷新後同步更新畫面；並主動加 cache-busting（?t=，已有 ? 則 &t=），
          // 即使後端 status 回傳相同純路徑，瀏覽器 <video> 也會立刻重載新成片（不動後端契約）。
          const rawUrl = (v?.shots ?? []).find((s) => s.shot_no === shot.shot_no)?.url ?? null
          if (rawUrl) {
            const sep = rawUrl.includes('?') ? '&' : '?'
            const newUrl = `${rawUrl}${sep}t=${Date.now()}`
            setShots((cur) => cur.map((row) => (row.id === id ? { ...row, videoUrl: newUrl } : row)))
          }
          setRegenNote({ id, text: '對嘴精修完成，已刷新狀態。', error: false })
        })
        .catch((e) => setRegenNote({ id, text: e instanceof Error ? `對嘴精修：${e.message}` : '對嘴精修失敗，請稍後再試。', error: true }))
    })
  }
  const runPlan = () => {
    const req = planRequestFor(shots)
    if (!req) { setPlanStatus('failed'); return }
    setBarOpen(true)
    setPlanStatus('loading')
    planDirectorShots(req).then((result) => { setPlan(result); setPlanStatus('idle') }).catch(() => setPlanStatus('failed'))
  }
  const changeMode = (mode: OutputMode) => {
    setOutputMode(mode)
    setShots((current) => applyModeRhythm(current, mode))
    try { localStorage.setItem(`pf-output-mode:${projectId}`, mode) } catch { /* ignore */ }
  }
  // W4157：產出模式由獨立頁網址決定（?view=drama|mv），模型頁不改模式。
  const viewMode: OutputMode | null = view === 'mv' ? 'mv' : view === 'drama' ? 'short_drama' : null
  useEffect(() => {
    if (viewMode && viewMode !== outputMode) changeMode(viewMode)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [viewMode, outputMode])
  useEffect(() => {
    let cancelled = false
    setLoras((cur) => ({ ...cur, status: 'loading' }))
    fetchDirectorLoras()
      .then((raw) => { if (!cancelled) setLoras({ ...parseLoraList(raw), status: 'ready' }) })
      .catch(() => { if (!cancelled) setLoras({ image: [], video: [], status: 'error' }) })
    return () => { cancelled = true }
  }, [projectId])
  const changeRefCap = (cap: number) => {
    setRefCap(cap)
    try { localStorage.setItem(`pf-ref-cap:${projectId}`, String(cap)) } catch { /* ignore */ }
  }

  // 切換專案時，三步確認閘門與模型面板同步重置（新專案不得沿用舊專案的確認狀態）。
  useEffect(() => {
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
    setDialogues({})
    setInherit({})
    setMusicName('')
    setBlockingOverrides({})
    setSavingModule(null)
    setDraftCapabilities({})
    setModuleErrors({})
    // W4363：已儲存的專案畫幅/解析度優先；其餘以本機舊設定（localStorage）作缺省。
    try { setLegacyOutput(loadSettings(typeof localStorage === 'undefined' ? null : localStorage, projectId)) } catch { setLegacyOutput(loadSettings(null, projectId)) }
    setModels(DEFAULT_MODEL_OVERVIEW)
    setModelStatus('fallback')
    setModelError(null)
    setShotMedia({})
    setSeeds({})
    setLoraOverrides({})
    setStrataNote(null)
    try { setSettingsRaw(loadSettings(localStorage, projectId)) } catch { setSettingsRaw(loadSettings(null, projectId)) }
    setConfirmedShots({})
    setRegenNote(null)
    setFitMessage(null)
    setCast([])
    setScenes(emptyScenes())
    setShotScenes({})
    setAdvOpen(false)
    setPrepOpen(true)
    setBarOpen(false)
  }, [projectId])

  const replaceBlockUrl = (url: string | null) => {
    if (blockUrlRef.current && blockUrlRef.current !== url) URL.revokeObjectURL(blockUrlRef.current)
    blockUrlRef.current = url
  }
  useEffect(() => () => replaceBlockUrl(null), [])

  const blockVersion = JSON.stringify([
    shots.map((shot) => [shot.id, shot.shot_no, shot.narration, shot.visual, shot.selected,
      shot.durationSec, shot.shotSize, shot.cameraAngle, shot.cameraMovement]),
    cast.map(({ id, name, enabled }) => [id, name, enabled]), dialogues, shotScenes, inherit,
  ])
  const blockVersionRef = useRef(blockVersion)
  blockVersionRef.current = blockVersion
  const blockCurrent = blockStatus === 'idle' && blockPreview !== null &&
    blockPreview.projectId === projectId && blockPreview.version === blockVersion

  // 模型清單：後端不可用時優雅退回離線預設，不崩潰。
  useEffect(() => {
    if (!projectId) return
    let cancelled = false
    // 自動重試（refreshTick>0）時不閃回載入中，也不重設 settled，只在讀到後端清單時換掉離線預設。
    if (refreshTick === 0) {
      setModelStatus('loading')
      setModelsSettled(false)
    }
    void fetchModelOptions(projectId)
      .then((overview) => {
        if (cancelled) return
        setModels(overview)
        setModelStatus('ready')
        setModelsSettled(true)
      })
      .catch(() => {
        if (cancelled) return
        if (refreshTick > 0) return // 自動重試失敗：維持現狀，等下一輪
        setModels(DEFAULT_MODEL_OVERVIEW)
        setModelStatus('fallback')
        setModelsSettled(true)
      })
    return () => {
      cancelled = true
    }
  }, [projectId, refreshTick])

  const [draftCapabilities, setDraftCapabilities] = useState<Record<string, ModelOverview['capabilities'][number]>>({})
  // W4364：失敗時存「哪一步、後端回了什麼」的完整說明，不用籠統的失敗字樣。
  const [moduleErrors, setModuleErrors] = useState<Record<string, string | null>>({})
  const [savingModule, setSavingModule] = useState<string | null>(null)
  const draftModels = { ...models, capabilities: models.capabilities.map((cap) => draftCapabilities[cap.capability] ?? cap) }
  const moduleDetails = (key: string): ProjectLoras => key === 'llm' ? { textModel: settings.textModel }
    : key === 'image' ? { imageLoras: settings.imageLoras }
    : key === 'video' ? { videoLoras: settings.videoLoras, aspectRatio: settings.aspectRatio, resolution: settings.resolution } : {}
  const detailsMatch = (patch: ProjectLoras, saved: ProjectLoras | null) =>
    Object.entries(patch).every(([key, value]) => JSON.stringify(value) === JSON.stringify(saved?.[key as keyof ProjectLoras]))
  const idsFor = (overview: ModelOverview, key: string) => {
    const cap = overview.capabilities.find((item) => item.capability === key)
    return cap ? effectiveSelections(cap).ids : []
  }
  const moduleDefaults = (key: string): ProjectLoras => key === 'llm' ? { textModel: DEFAULT_SETTINGS.textModel }
    : key === 'image' ? { imageLoras: DEFAULT_SETTINGS.imageLoras }
    : key === 'video' ? { videoLoras: DEFAULT_SETTINGS.videoLoras, aspectRatio: DEFAULT_SETTINGS.aspectRatio, resolution: DEFAULT_SETTINGS.resolution } : {}
  const moduleStatus = (key: string) => {
    const patch = moduleDetails(key)
    return moduleSaveState({
      backendReady: modelStatus === 'ready' || modelStatus === 'saving',
      saving: savingModule === key,
      error: moduleErrors[key] ?? null,
      draft: !!draftCapabilities[key],
      selected: !!models.capabilities.find((cap) => cap.capability === key)?.selected,
      detailsMatch: detailsMatch(patch, confirmedLoras),
      detailsNeverSaved: Object.keys(patch).every((k) => confirmedLoras?.[k as keyof ProjectLoras] === undefined),
      detailsAtDefault: detailsMatch(patch, moduleDefaults(key)),
    })
  }
  const moduleError = (key: string) => moduleErrors[key] ?? null
  const applyModelChoice = (capability: string, local: ReturnType<typeof selectModel>) => {
    if (!local.ok) { setModelError(local.code === 'OPTION_UNAVAILABLE' ? '此模型目前不可用，無法選擇' : '無效的模型選項'); return }
    const cap = local.overview.capabilities.find((item) => item.capability === capability)
    if (cap) setDraftCapabilities((current) => ({ ...current, [capability]: cap }))
  }
  const saveModule = async (key: string) => {
    if (!projectId || savingModule || modelStatus !== 'ready' || loraSave.busy) return
    const pid = projectId
    const stale = () => projectIdRef.current !== pid
    const patch = moduleDetails(key)
    const ids = idsFor(draftModels, key)
    setSavingModule(key)
    setModuleErrors((current) => ({ ...current, [key]: null }))
    let step: SaveStep = 'model'
    let modelWritten = false
    let mismatch: string[] | undefined
    try {
      if (ids.length) { await saveModelSelection(pid, key, ids, models.revision); modelWritten = true }
      step = 'details'
      if (!detailsMatch(patch, confirmedLoras)) await saveProjectLoras(pid, patch)
      step = 'readback'
      const [overview, saved] = await Promise.all([fetchModelOptions(pid), fetchProjectLoras(pid)])
      if (stale()) return
      setModels(overview)
      savedDetailsRef.current = saved
      setLoraSave({ pid, saved, busy: false, error: false })
      mismatch = [
        ...(JSON.stringify(idsFor(overview, key)) !== JSON.stringify(ids) ? ['模型'] : []),
        ...Object.keys(patch).filter((k) => JSON.stringify(patch[k as keyof ProjectLoras]) !== JSON.stringify(saved?.[k as keyof ProjectLoras])),
      ]
      if (mismatch.length) throw new Error('Readback mismatch')
      setDraftCapabilities((current) => {
        const next = { ...current }; delete next[key]; return next
      })
    } catch (cause) {
      if (!stale()) {
        setModuleErrors((current) => ({ ...current, [key]: describeSaveError({ step, cause: step === 'readback' ? null : cause, modelWritten, mismatch }) }))
        // Refresh the selection revision after a conflict or a partially successful write.
        try {
          const overview = await fetchModelOptions(pid)
          if (!stale()) setModels(overview)
        } catch { /* retry on the next explicit save */ }
      }
    } finally {
      if (!stale()) setSavingModule(null)
    }
  }

  const onSelectModel = (capability: string, optionId: string) =>
    applyModelChoice(capability, selectModel(draftModels, capability, optionId))
  const onToggleExtraModel = (capability: string, optionId: string) =>
    applyModelChoice(capability, toggleExtraModel(draftModels, capability, optionId))

  useEffect(() => {
    // W4343：production 鏡頭預設就載入（不再受「進階」展開門檻遮擋），專案有真資料時腳本框直接顯示。
    if (!projectId) return
    const controller = new AbortController()
    void fetchDirectorShots(projectId, (pid, signal) => productionApi.view(pid, signal), controller.signal)
      .then((backendShots) => {
        if (controller.signal.aborted || dirtyRef.current) return
        if (!backendShots.length) {
          shotLoadRef.current = 'empty'
          // W4131 F1：production 空清單 → 改用 director-workflow status 成果鏡頭，
          // 當無成果鏡時顯示範例並標示「範例」
          tryStatusShots(dirStatusRef.current, true) // true = fallback to sample if no status shots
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
          // W4131 F1：production 載入失敗 → 改用 director-workflow status 成果鏡頭，
          // 失敗時有 status 成果則顯示，無 status 時不自動顯示範例
          tryStatusShots(dirStatusRef.current, false) // false = 失敗時不自動顯示範例
        }
      })
    return () => controller.abort()
  }, [projectId, tryStatusShots, dirStatusRef.current])

  // H3-1：節拍表唯讀載入；失敗時 fail-closed 為「尚未建立」，並隨專案切換重置。
  // W4343：節拍表預設就載入，不受「進階」展開門檻限制。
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
  // 腳本文字 → 鏡頭：依序合併舊鏡（保留手動欄位／秒數／素材條），其餘鏡位參數預填範例。
  const editScriptText = (raw: string) => {
    editScript(raw)
    editShots(mergeParsedShots(shots, parseDirectorScript(raw), beats))
  }
  // 鏡頭 → 腳本文字：新增／刪除／改描述後讓左側腳本與分鏡保持一致。
  const syncScript = (next: DirectorShot[]) => {
    editShots(next)
    setScript(shotsToScriptText(next))
  }
  const patchShot = (id: string, patch: Partial<DirectorShot>) => editShots(shots.map((row) => (row.id === id ? { ...row, ...patch } : row)))
  // W4166：改鏡頭大小／機位／運鏡時即時替換畫面腳本開頭的鏡位前綴（不疊字、正文不動）；只改節拍不碰腳本。
  const onGrammar = (id: string, patch: Partial<Pick<DirectorShot, 'shotSize' | 'cameraAngle' | 'cameraMovement' | 'beatId'>>) => {
    const camera = ['shotSize', 'cameraAngle', 'cameraMovement'].some((k) => k in patch)
    const next = shots.map((row) => {
      if (row.id !== id) return row
      const merged = { ...markManual(row, Object.keys(patch)), ...patch }
      return camera ? { ...merged, narration: syncCameraPrefixToScript(row.narration, merged) } : merged
    })
    if (camera) syncScript(next)
    else editShots(next)
  }
  const onAddShot = () => syncScript(applyModeRhythm(addShot(shots), outputMode))
  const onRemoveShot = (id: string) => {
    syncScript(removeShot(shots, id))
    setShotMedia((cur) => { const { [id]: _drop, ...rest } = cur; void _drop; return rest })
  }
  const onNarration = (id: string, text: string) => syncScript(shots.map((row) => (row.id === id ? { ...row, narration: text } : row)))
  const onFitAll = () => {
    const res = fitCharacterRefs(shotMedia, shots, castUrls)
    setShotMedia(res.media)
    const parts = [`已貼合 ${res.fittedShots} 鏡`]
    if (res.skippedEmpty.length) parts.push(`${res.skippedEmpty.length} 個空鏡不放角色圖`)
    if (res.skippedFull.length) parts.push(`${res.skippedFull.length} 鏡素材已滿，未貼入（單類上限 9／合計 12）`)
    setFitMessage(`${parts.join('，')}。手動加入的場景／道具圖不會被覆蓋。`)
  }
  // W4173：影片 1（白模）放入／移除時，鏡位下拉自動跟隨／恢復，並同步清掉／還原畫面腳本開頭的鏡位前綴。
  const onMedia = (id: string, items: MediaItem[]) => {
    const row = shots.find((r) => r.id === id)
    const had = !!shotMedia[id]?.some((it) => it.kind === 'video')
    const has = items.some((it) => it.kind === 'video')
    setShotMedia((cur) => ({ ...cur, [id]: items }))
    if (!row || had === has) return
    const base = has ? row : { ...row, blockoutOverride: undefined }
    syncScript(shots.map((r) => (r.id === id ? { ...base, narration: syncNarrationForBlockout(base, items) } : r)))
  }
  // W4173：有影片時下拉可選「跟隨白模」；選實際值＝該欄脫離跟隨並視為手動。
  const onCamera = (id: string, field: CameraField, value: string) => {
    const row = shots.find((r) => r.id === id)
    if (!row) return
    const items = shotMedia[id] ?? []
    const patch = applyCameraChoice(row, items, field, value)
    const merged = { ...(patch[field] !== undefined || value === '' ? markManual(row, [field]) : row), ...patch }
    syncScript(shots.map((r) => (r.id === id ? { ...merged, narration: syncNarrationForBlockout(merged, items) } : r)))
  }

  const active = selectedShots(shots)
  const blockingDecisions = useMemo(() => effectiveBlockingDecisions(shots, blockingOverrides), [shots, blockingOverrides])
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
    const built = buildBatchRequest(gate, { burnSubtitles, blockingJobId: blockCurrent && whiteboxConfirmation?.mode === 'whitebox' ? blockPreview?.meta.job_id ?? null : null, decisions: blockingDecisions })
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

  // V5：聲音模式不再由底部按鈕切換，依產出模式固定（短劇＝配樂墊底、MV＝音樂主導）。
  const audioMode = normalizeAudioMode(null, outputMode)
  const effectiveCharacterRefs = dirStatus?.character_refs?.length ? dirStatus.character_refs : characterRefs
  const refsKey = effectiveCharacterRefs.join('|')
  useEffect(() => {
    // W4179：工作台已還原角色時以還原內容為準，不被 status 參考圖覆蓋。
    if (castRestoredRef.current) return
    setCast((cur) => syncPrimaryCast(cur, refsKey ? refsKey.split('|') : []))
  }, [refsKey])
  // W4176：status().scene_refs 回填場景定稿；綁定或場景變動時把場景圖重放到各鏡圖片列尾端（不動角色／手動素材）。
  const sceneRefsKey = JSON.stringify(dirStatus?.scene_refs ?? [])
  useEffect(() => {
    const refs = JSON.parse(sceneRefsKey) as NonNullable<DirectorStatus['scene_refs']>
    if (refs.length) setScenes((cur) => scenesFromStatus(cur, refs))
  }, [sceneRefsKey])
  const shotIdsKey = shots.map((s) => s.id).join('|')
  useEffect(() => {
    setShotMedia((cur) => {
      let next = cur
      for (const id of shotIdsKey ? shotIdsKey.split('|') : []) {
        const placed = placeSceneMedia(cur[id] ?? [], scenes, shotScenes[id]).items
        if (!sameMedia(cur[id], placed) && (cur[id] || placed.length)) next = { ...next, [id]: placed }
      }
      return next
    })
  }, [scenes, shotScenes, shotIdsKey])

  // ───── W4179：GET/PUT /workspace 完整還原與 600ms 防抖自動儲存 ─────
  const [hydrated, setHydrated] = useState<number | null>(null)
  const workspaceWriteRef = useRef<Promise<unknown>>(Promise.resolve())
  const persistWorkspace = (pid: number, snapshot: string) => {
    const write = workspaceWriteRef.current.catch(() => {}).then(() => saveDirectorWorkspace(pid, JSON.parse(snapshot)))
    workspaceWriteRef.current = write
    return write
  }
  const [saveState, setSaveState] = useState<SaveState>('idle')
  const baselineRef = useRef(true)
  const lastSavedRef = useRef('')
  const restoredRef = useRef(false)
  const applyWorkspace = (r: RestoredWorkspace) => {
    dirtyRef.current = true // 擋掉之後才到的後端鏡頭／status 鏡頭覆蓋
    shotLoadRef.current = 'loaded'
    restoredRef.current = true
    setScript(r.idea || shotsToScriptText(r.shots))
    setShots(withStatusVideos(r.shots, dirStatusRef.current?.shots))
    setDialogues(r.dialogues)
    setConfirmedShots(r.confirmed)
    setInherit(r.inherit)
    setSeeds(r.seeds)
    setLoraOverrides(r.loraOverrides)
    setSkillPrompts(r.skillPrompts)
    setShotScenes(r.shotScenes)
    // 場景素材先依還原的場景定稿重放一次，避免還原後再被場景效果改寫而誤觸存檔。
    const restoredScenes = r.scenes ?? scenes
    setShotMedia(Object.fromEntries(r.shots.map((sh) => [sh.id, placeSceneMedia(r.shotMedia[sh.id] ?? [], restoredScenes, r.shotScenes[sh.id]).items]).filter(([, items]) => (items as unknown[]).length)))
    if (r.cast) { castRestoredRef.current = true; setCast(r.cast) }
    if (r.scenes) setScenes(r.scenes)
    setNoSubtitles(r.noSubtitles)
    setMusicUrl(r.musicUrl)
    setMusicName(r.musicName)
    // W4219 漫劇 P1：還原 workspace.json 的輸出畫幅與解析度（無該欄位時不覆蓋，向後相容）。
    if (r.aspectRatio || r.resolution) {
      const restored = { ...(r.aspectRatio ? { aspectRatio: r.aspectRatio } : {}), ...(r.resolution ? { resolution: r.resolution } : {}) }
      setLegacyOutput((current) => ({ ...current, ...restored }))
      setSettingsRaw((current) => ({ ...current, ...restored, ...(savedDetailsRef.current ?? {}) }))
    }
  }
  useEffect(() => {
    setHydrated(null)
    setSaveState('idle')
    baselineRef.current = true
    restoredRef.current = false
    castRestoredRef.current = false
    if (projectId == null) return undefined
    let live = true
    void fetchDirectorWorkspace(projectId).then((raw) => {
      if (!live) return
      const r = parseWorkspace(raw, (slot) => resolveVoice(undefined, voices, slot))
      if (r) applyWorkspace(r)
      setHydrated(projectId)
    })
    return () => { live = false }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId])
  // status 晚到：還原後仍補上最新成果影片。
  useEffect(() => {
    if (restoredRef.current && dirStatus?.shots?.length) {
      setShots((cur) => cur.map((row) => {
        const patched = withStatusVideos([row], dirStatus.shots)[0]
        // W4213：該鏡已附快取打破參數（?t=）時，不被 status 的純路徑覆寫（對嘴後立刻重載新成片）。
        if (row.videoUrl && patched.videoUrl && row.videoUrl.startsWith(`${patched.videoUrl}?`)) return row
        return patched
      }))
    }
  }, [dirStatus])
  const snapshotJson = JSON.stringify(buildWorkspaceSnapshot({ idea: script, shots, dialogues, confirmed: confirmedShots, inherit, seeds, loraOverrides, skillPrompts, shotScenes, cast, scenes, shotMedia, noSubtitles, musicUrl, musicName, aspectRatio: output.aspectRatio, resolution: output.resolution }))
  useEffect(() => {
    if (hydrated == null || hydrated !== projectId) return undefined
    if (baselineRef.current) { baselineRef.current = false; lastSavedRef.current = snapshotJson; return undefined } // 剛載入／還原：不回存
    if (snapshotJson === lastSavedRef.current) return undefined
    const pid = hydrated
    const timer = setTimeout(() => {
      setSaveState('saving')
      persistWorkspace(pid, snapshotJson)
        .then(() => { lastSavedRef.current = snapshotJson; setSaveState('saved') })
        .catch(() => setSaveState('error'))
    }, AUTOSAVE_MS)
    return () => clearTimeout(timer)
  }, [snapshotJson, hydrated, projectId])
  const openLiveWhitebox = async (shot: DirectorShot) => {
    if (!projectId || hydrated !== projectId) throw new Error('請先載入專案')
    const tab = window.open('about:blank', '_blank')
    if (!tab) throw new Error('請允許彈出視窗，再開啟小工具')
    tab.opener = null
    const version = blockVersion
    try {
      const saved = await persistWorkspace(projectId, snapshotJson) as { workspace?: unknown } | null
      if (!specsEqual(saved?.workspace, JSON.parse(snapshotJson))) throw new Error('工作台未成功儲存')
      const result = await requestShotBlockingSpec(projectId, shot.id)
      const stage = result.stages?.[0]
      const current = await fetchDirectorWorkspace(projectId) as { workspace?: unknown } | null
      if (projectIdRef.current !== projectId || blockVersionRef.current !== version ||
          !specsEqual(current?.workspace, saved?.workspace) || stage?.shot_id !== shot.id) {
        throw new Error('分鏡已變更，請重新開啟小工具')
      }
      tab.location.replace(liveWhiteboxUrl(result.spec, stage, shot.shot_no))
    } catch (cause) {
      tab.close()
      throw cause
    }
  }
  const regenerateBlocking = () => {
    if (!projectId || hydrated !== projectId || blockStatus === 'loading' || !active.length) return
    const version = blockVersion
    const snapshot = JSON.parse(snapshotJson)
    const token = blockGuard.current.begin(projectId)
    setWhiteboxRevision((v) => v + 1)
    setWhiteboxConfirmation(null)
    replaceBlockUrl(null)
    setBlockPreview(null)
    setBlockStatus('loading')
    setBlockError(null)
    const current = () => blockGuard.current.isCurrent(token, projectIdRef.current)
    const assertCurrent = () => {
      if (!current() || blockVersionRef.current !== version) throw new Error('分鏡已變更，請重新生成預演')
    }
    void (async () => {
      try {
        const savedBefore = await persistWorkspace(projectId, snapshotJson) as { workspace?: unknown } | null
        assertCurrent()
        if (!savedBefore || !specsEqual(savedBefore.workspace, snapshot)) throw new Error('?????????????')
        const { meta, stages, blob } = await requestShotBlockingPreview(projectId, active.map((shot) => shot.id))
        assertCurrent()
        const saved = await fetchDirectorWorkspace(projectId) as { workspace?: unknown } | null
        assertCurrent()
        if (!saved || !specsEqual(saved.workspace, snapshot)) throw new Error('工作台版本已變更或無法確認')
        const url = URL.createObjectURL(blob)
        replaceBlockUrl(url)
        setBlockPreview({ meta, stages, url, version, projectId })
        setBlockStatus('idle')
      } catch (cause) {
        if (!current()) return
        setBlockStatus('error')
        const message = cause instanceof Error ? cause.message : ''
        setBlockError(/^[A-Z0-9_]+$/.test(message) ? `白模預演失敗（${message}）` :
          message === '分鏡已變更，請重新生成預演' || message === '工作台版本已變更或無法確認' ? message :
          '白模預演失敗，請確認工作台已儲存且本機預演服務可用')
      }
    })()
  }
  const castUrls = castRefUrls(cast)

  const shotRows = shots.filter((row) => row.selected).map((row) => ({ shotNo: row.shot_no, title: row.narration, ready: dirStatus?.generated.includes(row.shot_no) ?? false }))
  const lockedCount = turnaroundIds.filter((cid) => Object.prototype.hasOwnProperty.call(turnaroundLocks, cid)).length
  const sourceNote = hydrated === projectId && restoredRef.current ? ' ｜ 工作台已還原' : backendLoaded ? ' ｜ 後端鏡頭' : statusShots ? ' ｜ 成果鏡頭（production 不可用）' : backendError ? ' ｜ 後端鏡頭載入失敗，顯示本機範例' : ' ｜ 本機範例'
  const confirm = confirmProgress(shots, confirmedShots)
  const castRefs: CastRef[] = cast.filter((c) => c.enabled).map((c, i) => ({ slot: i + 1, name: `角色 ${i + 1}`, urls: [c.head, c.sheet].filter(Boolean) }))
  // W4161：台詞聲線一律取頂部角色卡鎖定的純聲線（沒選＝該角色預設），不再有旁白聲線。
  const defaultVoice = (slot: RoleSlot) => { const c = cast.filter((x) => x.enabled)[slot - 1]; return resolveVoice(c?.voice, voices, c ? cast.indexOf(c) + 1 : slot) }
  /** W4191：台詞列顯示「沿用角色 N（已鎖定）：聲線名稱」。 */
  const voiceInfo = (slot: RoleSlot) => { const c = cast.filter((x) => x.enabled)[slot - 1]; return { label: voiceLabel(defaultVoice(slot), voices), locked: !!c?.voiceLocked } }
  // W4191：聲線清單定案後，聲線不在新清單的角色換成第一項並解除鎖定。
  useEffect(() => {
    if (!modelsSettled || voiceList.source === 'pending' || voiceList.engine !== engineKey(ttsEngine)) return
    const r = reconcileCastVoices(cast, voiceList.voices)
    if (!r.changed.length) return
    setCast(r.cast)
    setVoiceNote(`語音模型已換，${r.changed.join('、')} 的聲線改成「${voiceList.voices[0].label}」，原鎖定已解除。`)
  }, [voiceList, cast, modelsSettled, ttsEngine])
  // W4377：每鏡送出素材（提示詞的 <Picture n> 與 /plan 的 refs 用同一份，編號才對得上）。
  function sendMediaFor(shot: DirectorShot): MediaItem[] {
    const items = shotMedia[shot.id] ?? []
    if (outputMode === 'mv') return [...items]
    const presence = cast.filter((c) => c.enabled).map((c, i) => ({ slot: i + 1, name: c.name, urls: [c.head, c.sheet].filter(Boolean) as string[] }))
    return mediaForSend(items, shot, { cast: presence, dialogues: dialogues[shot.id] ?? [], scenes, shotScene: shotScenes[shot.id] })
  }
  function sendMediaMap(list: readonly DirectorShot[]): ShotMediaMap {
    return Object.fromEntries(list.map((sh) => [sh.id, sendMediaFor(sh)]))
  }
  function h3ForShot(shot: DirectorShot) {
    return formatH3ShotPrompt({
      shotNo: shot.shot_no, narration: shot.narration, media: sendMediaFor(shot), cast: castRefs,
      dialogues: outputMode === 'mv' ? [] : dialogues[shot.id] ?? [], inheritPrev: !!inherit[shot.id] && shot.shot_no > 1,
      camera: cameraForPrompt(shot, shotMedia[shot.id]),
      sceneDirection: outputMode === 'mv' ? null : sceneDirection(scenes, shotScenes[shot.id]),
      followBlockout: blockoutFollowedFields(shot, shotMedia[shot.id]).length === 3,
    })
  }
  const promptForShot = (shot: DirectorShot) => effectiveShotPrompt(h3ForShot(shot), { skillPrompt: skillPrompts[shot.id], noSubtitles })
  const setSettings = (next: DirectorSettings) => {
    setSettingsRaw(next)
    try { localStorage.setItem(settingsKey(projectId), JSON.stringify(next)) } catch { /* 無 localStorage：只在本次生效 */ }
  }
  const runStrata = (shotCount: number) => {
    const idea = script.trim()
    if (!idea) return
    setStrataBusy(true)
    setStrataNote(null)
    // 後端 GenerateScriptIn：characters 為字串陣列、extra=forbid（不可帶 project_id）。
    const characters = cast.filter((c) => c.enabled).map((c) => c.name)
    generateDirectorScript({ idea, mode: outputMode, shot_count: shotCount, characters, text_base_url: settings.textBaseUrl, ...(confirmedLoras?.textModel?.trim() ? { text_model: confirmedLoras.textModel.trim() } : {}) })
      .then((raw) => {
        const gen = parseGeneratedScript(raw)
        if (!gen.length) throw new Error('empty')
        const r = applyGeneratedScript(gen, defaultVoice)
        editShots(r.shots)
        setScript(r.script)
        // W4191：拆完若已有啟用且有圖的角色，順手貼合一次（跳過空鏡、守上限）。
        const fit = castUrls.length ? fitCharacterRefs({}, r.shots, castUrls) : null
        setShotMedia(fit ? fit.media : {})
        setInherit({})
            setSeeds({})
            setLoraOverrides({})
        setConfirmedShots({})
        setDialogues(r.dialogues)
        setSkillPrompts(skillPromptsOf(raw, r.shots))
        setShotScenes(Object.fromEntries(Object.entries(sceneSlotsOf(raw, r.shots)).map(([id, slot]) => [id, { slot, reverse: false }])))
        const head = `已自動拆成 ${r.shots.length} 鏡，畫面腳本、台詞情緒與鏡位都已填入${fit?.fittedShots ? `，已自動貼合角色圖 ${fit.fittedShots} 鏡` : ''}`
        setStrataNote({ text: `${head}，可直接微調。`, error: false })
        if (outputMode !== 'mv') void autoFillDialogueAudio(r.shots, r.dialogues, head)
      })
      .catch((e) => setStrataNote({ text: (e as Error)?.message === 'empty'
        ? '本地文字模型回傳內容無法拆成鏡頭，請換個說法再試；下方鏡頭卡仍可直接手動編輯。'
        : `自動拆鏡失敗：請確認本地文字模型（Strata／LM Studio 等）已在 ${settings.textBaseUrl} 啟動。下方鏡頭卡已依腳本每行拆好，可直接手動編輯。`, error: true }))
      .finally(() => setStrataBusy(false))
  }
  const setLine = (id: string, index: number, patch: Partial<DialogueRow>) =>
    setDialogues((cur) => ({ ...cur, [id]: (cur[id] ?? []).map((l, j) => (j === index ? { ...l, ...patch } : l)) }))
  // 單句台詞 → dialogue-audio（頂部鎖定聲線＋該句情緒）；失敗退本機靜音占位（不送進 audio_refs）。
  const synthLine = async (shot: DirectorShot, line: { roleSlot: RoleSlot; text: string; emotion?: string }) => {
    let url: string
    let local = false
    try {
      if (projectId == null) throw new Error('no project')
      url = await createDialogueAudio(projectId, { shot_no: shot.shot_no, role_slot: line.roleSlot, text: line.text.trim(), voice: defaultVoice(line.roleSlot), emotion: asEmotion(line.emotion), ...(ttsEngine ? { tts_engine: ttsEngine } : {}) })
    } catch {
      url = URL.createObjectURL(new Blob([placeholderWav(Math.min(8, Math.max(0.5, line.text.trim().length * 0.25)))], { type: 'audio/wav' }))
      local = true
    }
    const item = { id: `dlg-${shot.id}-${line.roleSlot}-${Date.now().toString(36)}`, kind: 'audio' as const, url, origin: 'manual' as const, label: `角色${line.roleSlot}台詞`, dialogueSlot: line.roleSlot }
    return { item, local }
  }
  const placeAudio = (id: string, item: MediaItem): Promise<string | undefined> => new Promise((resolve) => {
    setShotMedia((cur) => {
      const res = placeDialogueAudio(cur[id] ?? [], item)
      queueMicrotask(() => resolve(res.ok ? undefined : res.reason))
      return res.ok ? { ...cur, [id]: res.items } : cur
    })
  })
  const manualDuration = useRef<Set<string>>(new Set())
  const applyDialogueLengths = async (list: readonly DirectorShot[]) => {
    const media = await new Promise<ShotMediaMap>((resolve) => setShotMedia((cur) => { queueMicrotask(() => resolve(cur)); return cur }))
    const secs: Record<string, number> = {}
    for (const sh of list) {
      const wavs = (media[sh.id] ?? []).filter((it) => it.kind === 'audio' && it.url.startsWith('/static/') && it.dialogueSlot)
      if (!wavs.length) continue
      let total = 0
      for (const it of wavs) {
        try { total += wavSeconds(await (await fetch(API_BASE + it.url)).arrayBuffer()) ?? 0 } catch { /* 讀不到就不計 */ }
      }
      if (total > 0) secs[sh.id] = total
    }
    if (!Object.keys(secs).length) return
    setShots((cur) => applyDialogueDurations(cur, secs, manualDuration.current))
  }
  // W4166：自動拆鏡後逐句合成（依序、不並發），完成就放進該鏡音訊 1/2/3 並顯示簡短進度。
  const autoFillDialogueAudio = async (list: readonly DirectorShot[], lines: Record<string, readonly { roleSlot: RoleSlot; text: string; emotion?: string }[]>, head: string) => {
    const jobs = list.flatMap((sh) => (lines[sh.id] ?? []).filter((l) => l.text.trim()).map((l) => [sh, l] as const))
    if (!jobs.length) return
    const gen = ++autoAudioGen.current
    let done = 0
    let local = 0
    for (const [sh, l] of jobs) {
      setStrataNote({ text: `${head}；台詞合成中 ${done}/${jobs.length}…`, error: false })
      const res = await synthLine(sh, l)
      if (gen !== autoAudioGen.current) return
      if (!(await placeAudio(sh.id, res.item))) done += 1
      if (res.local) local += 1
    }
    // W4377：鏡長預設＝該鏡台詞實際長度＋1.5 秒（5–15）；使用者手動改過秒數的鏡不動。
    if (gen === autoAudioGen.current) await applyDialogueLengths(list)
    setStrataNote({ text: `${head}；台詞已入音訊 ${done}/${jobs.length}${local ? `（${local} 句後端未合成，先放本機占位，不會送去出片）` : ''}。`, error: false })
  }
  const commitLine = async (id: string, index: number) => {
    const shot = shots.find((row) => row.id === id)
    const line = dialogues[id]?.[index]
    if (!shot || !line || !line.text.trim()) return
    setLine(id, index, { busy: true, note: undefined, error: false })
    const { item, local } = await synthLine(shot, line)
    const reason = await placeAudio(id, item)
    setLine(id, index, reason
      ? { busy: false, note: reason, error: true }
      : { busy: false, note: local ? '已加入音訊（本機占位，後端台詞合成未接）' : '已加入音訊', error: false })
    setConfirmedShots((cur) => ({ ...cur, [id]: false }))
  }
  const prepSummary = `腳本 ${active.length} 鏡 ${formatDuration(totalDuration(active))} ｜ 角色 ${cast.filter((c) => c.enabled).length} 位／${castUrls.length} 張${sourceNote}${saveState !== 'idle' ? ` ｜ ${SAVE_LABELS[saveState]}` : dirty ? ' ｜ 未存檔' : ''}`

  return (
    <AppShell active={undefined} wide flush hideFooter>
      <div className="dc-page dc-onepage">
        <header className="dc-head">
          <div className="dc-head-main">
            <p className="dc-kicker">導演台{projectId ? ` · 專案 #${projectId}` : ''} · MiniMax-H3</p>
            <h1>導演工作台</h1>
          </div>
          <div className="dc-head-tools">
            <nav className="dc-view-tabs" aria-label="導演台工作區">
              {(Object.keys(VIEW_LABELS) as DirectorView[]).map((key) => (
                <Link key={key} to={{ search: `?view=${key}` }} aria-current={view === key ? 'page' : undefined} className={view === key ? 'is-active' : undefined} data-testid={`view-${key}`}>{VIEW_LABELS[key]}</Link>
              ))}
            </nav>
            {view !== 'models' && <button type="button" className="pf-btn pf-btn-ghost" aria-expanded={advOpen} onClick={() => setAdvOpen((v) => !v)} data-testid="advanced-toggle">
              進階
            </button>}
          </div>
        </header>

        {view === 'models' ? <ModelsPage overview={draftModels} status={savingModule ? 'saving' : modelStatus} error={modelError} onSelect={onSelectModel} onToggleExtra={onToggleExtraModel} settings={settings} onSettings={setSettings} loras={loras} loraStatus={loraStatus} onSaveModule={projectId == null ? undefined : saveModule} moduleStatus={moduleStatus} moduleError={moduleError} savingAny={!!savingModule} /> : <>
        <div className="dc-v3-grid">
        <main className="dc-body" aria-label={view === 'mv' ? 'AI MV 工作區' : 'AI 短劇工作區'}>
          <section className="pf-card dc-adv-panel" aria-label="進階設定" hidden={!advOpen} data-testid="advanced-panel">
            <GateStatusPanel title="確認腳本與分鏡" blockers={step1Blockers(gate)} />
            {/* W4217：三視圖舊面板（會打 /api/drama/assets）僅當進階展開時才掛載。
                W4241：MV 頁絕不掛載——避免 MV 展開進階還打 /api/drama/assets。 */}
            {advOpen && outputMode !== 'mv' && <TurnaroundPreviewPanel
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
            />}
            <div className="dc-adv-actions">
              <button type="button" className="pf-btn pf-btn-ghost" onClick={() => editShots(applyModeRhythm(shots, outputMode))} data-testid="apply-rhythm">套用 {OUTPUT_MODES[outputMode].minSec}–{OUTPUT_MODES[outputMode].maxSec} 秒節奏</button>
              <button type="button" className="pf-btn pf-btn-ghost" onClick={runPlan} disabled={planStatus === 'loading'} data-testid="plan-shots">{planStatus === 'loading' ? '規劃中…' : '乾跑預覽（不用 GPU）'}</button>
            </div>
            {/* W4217：台詞對嘴微調（ms）；非零時組裝帶 audio_offset_ms（舊後端 422 自動降級）。 */}
            <label className="dc-adv-offset">台詞對嘴微調（ms）
              <input type="number" min={-200} max={200} step={10} value={audioOffsetMs} data-testid="dialogue-offset-ms"
                aria-label="台詞對嘴微調（毫秒）"
                onChange={(e) => setAudioOffsetMs(Math.max(-200, Math.min(200, Number(e.target.value) || 0)))} />
            </label>
            <CastLockPanel refCap={refCap} onRefCap={changeRefCap} refmod={refmod} onRefmod={setRefmod} lockedRefCount={castUrls.length} />
            <BeatTablePanel beats={beats} shots={shots} />
          </section>
          {outputMode === 'mv' ? <MvStudioPanel key={projectId} url={musicUrl} onUrl={(url) => setMusicUrl(url)} pick={pickFile} onShots={applyMvShots} />
            : null}
          <PrepDrawer
            musicVideo={outputMode === "mv"}
            minimal={outputMode === "mv"}
            scenes={outputMode === "mv" ? undefined : <SceneBible projectId={projectId} pick={pickFile} scenes={scenes} onScenes={setScenes} />}
            generator={outputMode === 'mv' ? undefined : <StrataGenerate busy={strataBusy} canRun={!!script.trim()} note={strataNote} onGenerate={runStrata} />}
            open={prepOpen}
            onToggle={() => setPrepOpen((v) => !v)}
            summary={prepSummary}
            script={script}
            onScript={editScriptText}
            onFit={onFitAll}
            canFit={castUrls.length > 0}
            fitMessage={fitMessage}
            confirmed={shotsConfirmedFp === shotsFingerprint(shots)}
            canConfirm={shots.length > 0 && active.length > 0}
            onConfirm={() => { setShotsConfirmedFp(shotsFingerprint(shots)); setPrepOpen(false) }}
            cast={outputMode === 'mv' ? (
              <MvVisualAnchors
                keyValue={mvKeyVisual}
                singerUrl={mvSinger}
                singingCount={shots.filter((s) => s.selected && s.mv?.shotType === 'singing').length}
                pick={pickFile}
                onKeyValue={(url) => setMvKeyVisual(url)}
                onSingerUrl={(url) => setMvSinger(url)}
              />
            ) : (
              <>
              <CharGen projectId={projectId} pick={pickFile} onDone={(g) => setCast((cur) => applyGeneratedCharacter(cur, g))} />
              <ActorLibrary onUse={(a, slot) => setCast((cur) => applyActorToCast(cur, a, slot))} />
              <CastRow
                pick={pickFile}
                singer={false}
                cast={cast}
                onToggle={(id, enabled) => setCast((cur) => setCastField(cur, id, { enabled }))}
                onField={(id, patch) => setCast((cur) => setCastField(cur, id, patch))}
                onAdd={() => setCast((cur) => addCast(cur))}
                onRemove={(id) => setCast((cur) => removeCast(cur, id))}
                preview={preview}
                onSaveActor={saveActor}
                voices={voices}
                voiceNote={voiceNote}
                ttsOnline={voiceList.available}
              />
              </>
            )}
          />
          <ShotStage
            fetchBlocking={projectId != null ? (shotNo) => fetchBlockingClips(projectId, shotNo) : undefined}
            fetchLibraryAssets={projectId != null ? () => fetchDirectorLibraryAssets() : undefined}
            pick={pickFile}
            mode={outputMode}
            shots={shots}
            media={shotMedia}
            beats={beats}
            onGrammar={onGrammar}
            onCamera={onCamera}
            onDuration={(id, durationSec) => { manualDuration.current.add(id); patchShot(id, { durationSec }) }}
            onNarration={onNarration}
            onToggle={(id) => editShots(shots.map((row) => (row.id === id ? { ...row, selected: !row.selected } : row)))}
            onRemove={onRemoveShot}
            onAdd={onAddShot}
            onMedia={onMedia}
            castCount={castRefs.length}
            defaultVoice={defaultVoice}
            voiceInfo={voiceInfo}
            dialogues={dialogues}
            onDialogues={(id, lines) => setDialogues((cur) => ({ ...cur, [id]: lines }))}
            onCommitLine={(id, i) => void commitLine(id, i)}
            inherit={inherit}
            onInherit={(id) => setInherit((cur) => ({ ...cur, [id]: !cur[id] }))}
            loraNames={loras.video}
            globalLoras={confirmedLoras?.videoLoras ?? []}
            loraOverrides={loraOverrides}
            onLoraOverride={(id, next) => setLoraOverrides((cur) => (next === null ? followGlobalLora(cur, id) : setCustomLoras(cur, id, next)))}
            seeds={seeds}
            onSeedToggle={(id) => setSeeds((cur) => { if (cur[id] !== undefined) { const { [id]: _drop, ...rest } = cur; void _drop; return rest } return { ...cur, [id]: randomSeed() } })}
            onSeed={(id, seed) => setSeeds((cur) => ({ ...cur, [id]: seed }))}
            musicVideo={outputMode === 'mv'}
            onMvShotType={outputMode === 'mv' ? onMvShotType : undefined}
            onSliceVocal={outputMode === 'mv' ? runSliceVocal : undefined}
            mvSliceNote={mvSliceNote}
            confirmed={confirmedShots}
            onConfirm={(id) => setConfirmedShots((cur) => ({ ...cur, [id]: !cur[id] }))}
            onRegen={runRegen}
            onLipsync={runLipsync}
            regenId={regenId}
            regenNote={regenNote}
            scenes={scenes}
            sceneOf={(id) => shotScenes[id] ?? { slot: 0, reverse: false }}
            onScene={(id, pick) => setShotScenes((cur) => ({ ...cur, [id]: pick }))}
            promptFor={promptForShot}
            skillName={skillName}
          />
        </main>
        <EpisodeSidebar key={`${projectId}:${outputMode}`} status={dirStatus} mode={outputMode} projectId={projectId} />
        </div>

        <GlobalBar
          pick={pickFile}
          noSubtitles={noSubtitles}
          onNoSubtitles={setNoSubtitles}
          musicUrl={musicUrl}
          onMusicUrl={(url) => { setMusicUrl(url); if (!url) setMusicName('') }}
          musicName={musicName}
          onAssemble={runAssemble}
          onBatch={projectId != null && shots.some((s) => s.selected) ? runBatch : undefined}
          batchBusy={batch?.busy}
          batchNote={batch?.text}
          batchError={batch?.error}
          onBatchCancel={cancelBatch}
          batchCancelling={batch?.cancelling}
          assembleStatus={assembleStatus}
          assembleNote={assembleNote}
          canAssemble={!musicUrl.startsWith("blob:") && shots.some((s) => s.selected) && progress.generatedCount === shots.filter((s) => s.selected).length}
          expanded={barOpen}
          onToggleExpanded={() => setBarOpen((v) => !v)}
          confirmLabel={confirm.label}
          confirmComplete={confirm.complete}
        >
          <WorkflowModePanel
            mode={outputMode}
            hideActions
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
            whiteboxMode={blockCurrent && whiteboxConfirmation?.mode === 'whitebox' ? 'approved' : whiteboxConfirmed(gate) ? 'skipped' : 'pending'}
            whiteboxShotCount={active.filter((s) => blockingDecisions[s.id] === 'use').length}
            burnSubtitles={burnSubtitles}
            models={models}
          />
          <BatchGeneratePanel shotCount={active.length} enabled={batchEnabled} running={batchRunning} done={batchPlan !== null} message={batchMessage} onStart={onStartBatch} />
          <GpuApprovalPanel projectId={projectId} batchPlan={batchPlan} videoModelId={models.capabilities.find((c) => c.capability === 'video')?.selected ?? null} />
          <OutputLayerPanel projectId={projectId} batchPlan={batchPlan} />
          <details className="pf-card dc-fold">
            <summary>白模走位預演（選用）</summary>
            <ShotAssessmentPanel
              shots={active}
              decisions={blockingDecisions}
              onDecide={(shotId, decision) => setBlockingOverrides((cur) => ({ ...cur, [shotId]: decision }))}
            />
            <WhiteboxPreviewPanel
              projectId={projectId ?? undefined}
              shots={active}
              onOpenLive={hydrated === projectId && projectId != null ? openLiveWhitebox : undefined}
              previewUrl={blockPreview?.url ?? null}
              previewCurrent={blockCurrent}
              stages={blockPreview?.stages ?? []}
              canGenerate={hydrated === projectId && active.length > 0}
              status={blockStatus}
              errorText={blockError}
              confirmed={blockCurrent && whiteboxConfirmation?.mode === 'whitebox' && whiteboxConfirmed(gate)}
              confirmedMode={whiteboxNotNeeded(gate) ? 'skipped' : (whiteboxConfirmation?.mode ?? null)}
              onRegenerate={regenerateBlocking}
              onConfirm={() => {
                // 僅當預覽與目前分鏡一致才可確認（按鈕也已 disabled，這裡再守一次）。
                if (!blockCurrent) return
                setWhiteboxConfirmation({ fingerprint: shotsFingerprint(shots), revision: whiteboxRevision, mode: 'whitebox' })
              }}
              onConfirmSkip={() => setWhiteboxConfirmation({ fingerprint: shotsFingerprint(shots), revision: whiteboxRevision, mode: 'skipped' })}
            />
            <GateStatusPanel title="白模確認" blockers={step2Blockers(gate)} />
          </details>
          <details className="pf-card dc-fold">
            <summary>對嘴、管線儀表與歷史</summary>
            <LipsyncFinalPreviewPanel shots={active} locked={locked} voice={voice} onVoiceChange={setVoice} />
            <PipelineDashboardPanel projectId={projectId} />
            <DirectorHistoryPanel projectId={projectId} />
            <LipsyncPanel projectId={projectId} />
          </details>
          <ConfirmationCardPanel projectId={projectId} />
        </GlobalBar>
        </>}
      </div>
      {gpuConfirmNode}
    </AppShell>
  )
}
