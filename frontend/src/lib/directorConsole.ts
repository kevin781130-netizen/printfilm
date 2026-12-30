/** 導演台工作流的本地型別與純函式（不依賴網路，先求可離線預覽）。 */
import { cn } from './cn.ts'
import type { CameraAngle, CameraMovement, ShotSize } from './shotGrammar.ts'

/** 三步導演流程：確認（腳本＋分鏡＋三視圖）→ Blender 白模走位預演 → 視覺參考成片生成。 */
export const DIRECTOR_STEPS = [
  { key: 'confirm', label: '腳本・分鏡・三視圖' },
  { key: 'whitebox', label: '白模走位預演' },
  { key: 'generate', label: '成片生成' },
] as const

/** 導演台預設音色（必須是後端有效音色）。 */
export const DEFAULT_DIRECTOR_VOICE = 'narrator_calm'

export type DirectorStepKey = (typeof DIRECTOR_STEPS)[number]['key']

export interface DirectorShot {
  id: string
  shot_no: number
  narration: string
  visual: string
  durationSec: number
  selected: boolean
  /** H3-1：鏡位三維與節拍回溯（可選；舊資料缺失＝尚未標註）。 */
  shotSize?: ShotSize
  cameraAngle?: CameraAngle
  cameraMovement?: CameraMovement
  beatId?: string
  /** W4144：導演手動改過的鏡位欄位名；自動預填與腳本重解析不得覆蓋。 */
  manualFields?: string[]
  /** W4173：有影片 1（白模）時，導演手動改選、不再跟隨白模的鏡位欄位名。 */
  blockoutOverride?: string[]
  /** W4131 F1：既有成果鏡頭的可播位址（/static/…）；無成果或無檔時為 null（不虛構）。 */
  videoUrl?: string | null
  /** W4237 MV V2：MV 鏡 metadata（拍點切鏡回填）；非 MV 鏡無此欄位。shotType 供鏡卡二元切換。 */
  mv?: { section: string; energy: string; shotType: 'singing' | 'broll'; startSec: number; endSec: number }
}

export interface TurnaroundView {
  key: 'front' | 'side' | 'back'
  label: string
  hint: string
}

/** 後端 A12 角色定稿契約 REQUIRED_VIEWS（character_contract.py:49）= front/side/back。 */
export const TURNAROUND_VIEWS: readonly TurnaroundView[] = [
  { key: 'front', label: '正面', hint: '正面對稱構圖，用於五官錨點' },
  { key: 'side', label: '側面', hint: '側面輪廓，用於髮型與體型' },
  { key: 'back', label: '背面', hint: '背面輪廓，用於髮頂與衣物後背' },
]

/** 依行解析腳本：每行一鏡，「#」開頭為標題列，其餘視為旁白。 */
export function parseDirectorScript(raw: string): DirectorShot[] {
  return raw
    .split('\n')
    .map((line) => line.trim())
    .filter(Boolean)
    .map((line, index) => ({
      id: `shot-${index + 1}`,
      shot_no: index + 1,
      narration: line.replace(/^#\s*/, ''),
      visual: '',
      durationSec: 5,
      selected: true,
    }))
}

export function selectedShots(shots: DirectorShot[]): DirectorShot[] {
  return shots.filter((shot) => shot.selected)
}

export function totalDuration(shots: DirectorShot[]): number {
  return shots.reduce((sum, shot) => sum + shot.durationSec, 0)
}

export function formatDuration(totalSec: number): string {
  const minutes = Math.floor(totalSec / 60)
  const seconds = totalSec % 60
  return minutes > 0 ? `${minutes}:${String(seconds).padStart(2, '0')}` : `${seconds}s`
}

export function stepIndex(key: DirectorStepKey): number {
  const index = DIRECTOR_STEPS.findIndex((step) => step.key === key)
  return index < 0 ? 0 : index
}

/** 三步確認閘門狀態；全部由使用者明確動作設定，任何鏡頭內容變動都會使確認失效（指紋比對）。 */
export type WhiteboxMode = 'whitebox' | 'skipped'

export interface WhiteboxConfirmation {
  fingerprint: string
  revision: number
  mode: WhiteboxMode
}

export interface GateState {
  shots: DirectorShot[]
  /** 專案內全部角色資產 id（由三視圖面板載入後回報）；空 = 尚未得知，一律視為未鎖定（fail-closed）。 */
  turnaroundCharacterIds: readonly string[]
  /** 角色資產 id → 後端 approve-and-lock 的 lock_hash；重生會移除該角色的鎖。 */
  turnaroundLocks: Readonly<Record<string, string>>
  /** 使用者按下「確認腳本與分鏡」時的鏡頭指紋；null = 未確認。 */
  shotsConfirmedFingerprint: string | null
  whiteboxConfirmation: WhiteboxConfirmation | null
  /** 目前白模版本（每次「重新生成白模」加一，使舊確認失效）。 */
  whiteboxRevision: number
  /** 目前是否有可預覽的白模影片。 */
  whiteboxHasPreview: boolean
  /** 逐鏡白模決定（鏡頭 id → use／skip）；全部已選鏡頭皆 skip 時 Step 2 免白模放行。未提供 = 不啟用按需略過。 */
  shotBlockingDecisions?: Readonly<Record<string, 'use' | 'skip'>>
}

export type GateBlocker =
  | 'NO_SHOTS'
  | 'NO_SELECTED_SHOT'
  | 'INVALID_DURATION'
  | 'SHOTS_UNCONFIRMED'
  | 'TURNAROUND_UNLOCKED'
  | 'WHITEBOX_UNCONFIRMED'

/** 已選鏡頭的確定性指紋（id／旁白／視覺／秒數）；不含 selected 之外的欄位。 */
export function shotsFingerprint(shots: readonly DirectorShot[]): string {
  return JSON.stringify(
    shots.filter((shot) => shot.selected).map((shot) => {
      const base = [shot.id, shot.narration, shot.visual, shot.durationSec]
      // 舊資料相容：未標註鏡位／節拍時指紋與 H3-1 之前完全一致；一旦標註則變動會使確認失效。
      return shot.shotSize || shot.cameraAngle || shot.cameraMovement || shot.beatId
        ? [...base, shot.shotSize ?? '', shot.cameraAngle ?? '', shot.cameraMovement ?? '', shot.beatId ?? '']
        : base
    }),
  )
}

export function initialGateState(shots: DirectorShot[] = []): GateState {
  return {
    shots,
    turnaroundCharacterIds: [],
    turnaroundLocks: {},
    shotsConfirmedFingerprint: null,
    whiteboxConfirmation: null,
    whiteboxRevision: 0,
    whiteboxHasPreview: false,
  }
}

/** 每個已知角色都有非空 lock_hash 才算三視圖已鎖定；單一角色鎖定不足以放行多角色專案。 */
export function turnaroundAllLocked(state: Pick<GateState, 'turnaroundCharacterIds' | 'turnaroundLocks'>): boolean {
  const ids = state.turnaroundCharacterIds
  if (!Array.isArray(ids) || ids.length === 0) return false
  return ids.every((id) => {
    const hash = Object.prototype.hasOwnProperty.call(state.turnaroundLocks, id) ? state.turnaroundLocks[id] : undefined
    return typeof id === 'string' && id !== '' && typeof hash === 'string' && hash !== ''
  })
}

/** 記錄某角色鎖定（不可變）；無效 id／空 hash 不改動。 */
export function withTurnaroundLock(locks: Readonly<Record<string, string>>, assetId: string, lockHash: string): Record<string, string> {
  if (typeof assetId !== 'string' || assetId === '' || typeof lockHash !== 'string' || lockHash === '') return { ...locks }
  return { ...locks, [assetId]: lockHash }
}

/** 移除某角色的鎖（重生、換圖時呼叫）；其餘角色不受影響。 */
export function withoutTurnaroundLock(locks: Readonly<Record<string, string>>, assetId: string): Record<string, string> {
  const next = { ...locks }
  delete next[assetId]
  return next
}

/** 以「專案 id＋序號」識別在途請求；專案切換或後發請求後，舊回應一律丟棄。 */
export function createScopedRequestGuard() {
  let seq = 0
  let scope: number | null = null
  return {
    /** 開始新請求並回傳 token；同時使任何舊請求失效。 */
    begin(projectId: number | null) {
      seq += 1
      scope = projectId
      return { seq, projectId }
    },
    /** 專案切換等情境：使所有在途請求失效。 */
    invalidate(projectId: number | null) {
      seq += 1
      scope = projectId
    },
    isCurrent(token: { seq: number; projectId: number | null }, currentProjectId: number | null) {
      return token.seq === seq && token.projectId === scope && token.projectId === currentProjectId
    },
  }
}

/** 每個角色一個失效世代：重生時遞增；鎖定請求只在送出時的世代仍是目前世代才可寫入。 */
export function createGenerationTracker() {
  const gens = new Map<string, number>()
  return {
    snapshot(assetId: string): number {
      return gens.get(assetId) ?? 0
    },
    bump(assetId: string): void {
      gens.set(assetId, (gens.get(assetId) ?? 0) + 1)
    },
    isCurrent(assetId: string, snapshot: number): boolean {
      return (gens.get(assetId) ?? 0) === snapshot
    },
    reset(): void {
      gens.clear()
    },
  }
}

/** Step 1 閘門：全部鏡頭資料有效且已確認、三視圖已鎖定。 */
export function step1Blockers(state: GateState): GateBlocker[] {
  const out: GateBlocker[] = []
  if (state.shots.length === 0) return ['NO_SHOTS']
  const active = selectedShots(state.shots)
  if (active.length === 0) return ['NO_SELECTED_SHOT']
  if (active.some((shot) => typeof shot.durationSec !== 'number' || !Number.isFinite(shot.durationSec) || shot.durationSec <= 0)) {
    out.push('INVALID_DURATION')
  }
  if (state.shotsConfirmedFingerprint !== shotsFingerprint(state.shots)) out.push('SHOTS_UNCONFIRMED')
  if (!turnaroundAllLocked(state)) out.push('TURNAROUND_UNLOCKED')
  return out
}

/** 全專案無鏡頭需要白模（已選鏡頭全部決定為 skip）→ Step 2 可直接放行。無已選鏡頭一律 false。 */
export function whiteboxNotNeeded(state: Pick<GateState, 'shots' | 'shotBlockingDecisions'>): boolean {
  const decisions = state.shotBlockingDecisions
  if (!decisions) return false
  const active = selectedShots([...state.shots])
  if (active.length === 0) return false
  return active.every((s) => Object.prototype.hasOwnProperty.call(decisions, s.id) && decisions[s.id] === 'skip')
}

/** Step 2 閘門：白模確認須對應目前鏡頭指紋與目前白模版本；「無白模」須為明確人工選擇。 */
export function whiteboxConfirmed(state: GateState): boolean {
  if (whiteboxNotNeeded(state)) return true // 全專案無需白模：直接放行（仍須先通過 Step 1）
  const c = state.whiteboxConfirmation
  if (!c) return false
  if (c.fingerprint !== shotsFingerprint(state.shots) || c.revision !== state.whiteboxRevision) return false
  return c.mode === 'skipped' || (c.mode === 'whitebox' && state.whiteboxHasPreview)
}

export function step2Blockers(state: GateState): GateBlocker[] {
  const out = step1Blockers(state)
  if (!whiteboxConfirmed(state)) out.push('WHITEBOX_UNCONFIRMED')
  return out
}

export function canProceed(step: DirectorStepKey, state: GateState): boolean {
  if (step === 'confirm') return step1Blockers(state).length === 0
  if (step === 'whitebox') return step2Blockers(state).length === 0
  return false
}

/** 批量生成鈕：只有 Step 1 與 Step 2 皆確認、且目前沒有批次在跑才可點擊。 */
export function canStartBatch(state: GateState, running = false): boolean {
  return !running && step2Blockers(state).length === 0
}

const BLOCKER_TEXT: Record<GateBlocker, string> = {
  NO_SHOTS: '尚無鏡頭',
  NO_SELECTED_SHOT: '沒有任何已選鏡頭',
  INVALID_DURATION: '有鏡頭秒數無效',
  SHOTS_UNCONFIRMED: '腳本與分鏡尚未確認（或確認後又被修改）',
  TURNAROUND_UNLOCKED: '三視圖尚未通過並鎖定',
  WHITEBOX_UNCONFIRMED: '白模走位尚未確認（或確認後鏡頭／白模已變更）',
}

export function blockerText(blocker: GateBlocker): string {
  return BLOCKER_TEXT[blocker]
}

/** 把鏡頭陣列序列化回腳本文字（每行一鏡，與 parseDirectorScript 對稱，供後端鏡頭回填編輯器）。 */
export function shotsToScriptText(shots: DirectorShot[]): string {
  return shots.map((shot) => shot.narration).join('\n')
}

export const directorConsoleCardClass = cn('pf-card')