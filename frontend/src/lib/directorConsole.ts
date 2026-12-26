/** 導演台工作流的本地型別與純函式（不依賴網路，先求可離線預覽）。 */
import { cn } from './cn.ts'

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
  /** 三視圖已通過並鎖定（後端 approve-and-lock 成功後由面板回報）。 */
  turnaroundLocked: boolean
  /** 使用者按下「確認腳本與分鏡」時的鏡頭指紋；null = 未確認。 */
  shotsConfirmedFingerprint: string | null
  whiteboxConfirmation: WhiteboxConfirmation | null
  /** 目前白模版本（每次「重新生成白模」加一，使舊確認失效）。 */
  whiteboxRevision: number
  /** 目前是否有可預覽的白模影片。 */
  whiteboxHasPreview: boolean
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
    shots.filter((shot) => shot.selected).map((shot) => [shot.id, shot.narration, shot.visual, shot.durationSec]),
  )
}

export function initialGateState(shots: DirectorShot[] = []): GateState {
  return {
    shots,
    turnaroundLocked: false,
    shotsConfirmedFingerprint: null,
    whiteboxConfirmation: null,
    whiteboxRevision: 0,
    whiteboxHasPreview: false,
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
  if (state.turnaroundLocked !== true) out.push('TURNAROUND_UNLOCKED')
  return out
}

/** Step 2 閘門：白模確認須對應目前鏡頭指紋與目前白模版本；「無白模」須為明確人工選擇。 */
export function whiteboxConfirmed(state: GateState): boolean {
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