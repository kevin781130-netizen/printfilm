/** 鏡頭白模「按需評估」與 Step 3 批量任務請求組裝（純函式，不依賴網路）。
 *
 *  評估只是關鍵詞啟發式：只有「明確靜態」才建議跳過；強運鏡建議白模；其餘一律視為不確定並預設使用白模（保守）。
 *  使用者可逐鏡覆寫；覆寫永遠優先於自動評估。 */
import {
  canStartBatch,
  selectedShots,
  shotsFingerprint,
  turnaroundAllLocked,
  whiteboxNotNeeded,
  type DirectorShot,
  type GateState,
} from './directorConsole.ts'

export type BlockingLevel = 'recommended' | 'ambiguous' | 'skippable'
export type BlockingDecision = 'use' | 'skip'

/** 導演判定三態（與後端 director-blocking-judge 純函式同詞彙）。 */
export type BlockingVerdict = 'WHITEBOX' | 'REVIEW' | 'SKIP'

export const VERDICT_BY_LEVEL: Record<BlockingLevel, BlockingVerdict> = {
  recommended: 'WHITEBOX',
  ambiguous: 'REVIEW',
  skippable: 'SKIP',
}

export function verdictFor(level: BlockingLevel): BlockingVerdict {
  return VERDICT_BY_LEVEL[level]
}

export interface ShotAssessment {
  level: BlockingLevel
  verdict: BlockingVerdict
  reasons: string[]
}

/** 強運鏡／大走位關鍵詞（中文子字串；英文以單字邊界比對，避免 `pan` 命中 `panel`）。 */
const MOTION_ZH = ['追逐', '奔跑', '狂奔', '甩尾', '漂移', '飛車', '賽車', '打鬥', '格鬥', '推軌', '推鏡', '拉鏡', '搖鏡', '移鏡', '跟拍', '環繞', '升降', '手持', '運鏡', '走位', '穿過', '穿越', '衝', '躍', '跳', '推進', '拉遠', '拉近', '橫移', '俯衝']
const MOTION_EN = ['dolly', 'tracking', 'orbit', 'crane', 'chase', 'fight', 'pan', 'tilt', 'zoom', 'push in', 'pull out', 'whip', 'handheld', 'steadicam', 'drift', 'sprint']
/** 明確靜態／特寫對話關鍵詞。 */
const STATIC_ZH = ['特寫', '對話', '對白', '獨白', '靜態', '靜止', '定鏡', '固定鏡', '坐著', '凝視', '沉默']
const STATIC_EN = ['close-up', 'closeup', 'static', 'still', 'locked off', 'talking', 'dialogue', 'monologue', 'portrait']

const enRegex = (words: string[]) => new RegExp(`\\b(?:${words.map((w) => w.replace(/[-\s]/g, '[-\\s]')).join('|')})\\b`, 'gi')
const MOTION_EN_RE = enRegex(MOTION_EN)
const STATIC_EN_RE = enRegex(STATIC_EN)

function hits(text: string, zh: string[], enRe: RegExp): string[] {
  const found = zh.filter((w) => text.includes(w))
  enRe.lastIndex = 0
  const en = text.match(enRe) ?? []
  return [...found, ...en.map((w) => w.toLowerCase())]
}

/** 依旁白＋視覺描述判定單一鏡頭是否建議白模。強運鏡優先於靜態詞（「特寫＋緩推」仍建議白模）。 */
export function assessShotBlocking(shot: Pick<DirectorShot, 'narration' | 'visual'>): ShotAssessment {
  const text = `${shot.narration ?? ''} ${shot.visual ?? ''}`
  const motion = hits(text, MOTION_ZH, MOTION_EN_RE)
  if (motion.length > 0) return { level: 'recommended', verdict: 'WHITEBOX', reasons: [...new Set(motion)] }
  const stat = hits(text, STATIC_ZH, STATIC_EN_RE)
  if (stat.length > 0) return { level: 'skippable', verdict: 'SKIP', reasons: [...new Set(stat)] }
  return { level: 'ambiguous', verdict: 'REVIEW', reasons: [] }
}

/** 自動評估對應的預設決定：只有明確靜態才預設跳過。 */
export function defaultDecision(a: ShotAssessment): BlockingDecision {
  return a.level === 'skippable' ? 'skip' : 'use'
}

/** 每個已選鏡頭的最終決定（使用者覆寫優先於自動評估）。 */
export function effectiveBlockingDecisions(
  shots: readonly DirectorShot[],
  overrides: Readonly<Record<string, BlockingDecision>>,
): Record<string, BlockingDecision> {
  const out: Record<string, BlockingDecision> = {}
  for (const shot of selectedShots([...shots])) {
    const o = Object.prototype.hasOwnProperty.call(overrides, shot.id) ? overrides[shot.id] : undefined
    out[shot.id] = o === 'use' || o === 'skip' ? o : defaultDecision(assessShotBlocking(shot))
  }
  return out
}

export interface BatchRequestBody {
  step1: { script_confirmed: boolean; storyboard_confirmed: boolean; turnaround_locked: boolean }
  step2: { mode: 'approved' | 'skipped'; blocking_job_id?: string }
  shots: { shot_id: string; duration_sec: number; blocking: BlockingDecision }[]
  burn_subtitles: boolean
}

export type BatchBuildResult = { ok: true; body: BatchRequestBody } | { ok: false; code: 'GATE_NOT_PASSED' | 'DURATION_OUT_OF_RANGE' | 'BLOCKING_JOB_UNKNOWN' }

/** 由「已通過的閘門」組出 batch-generate 請求；任何條件不符回 ok:false（絕不送出）。
 *  白模「略過」時所有鏡頭一律 skip（後端也會拒絕 skipped＋use 的組合）。 */
export function buildBatchRequest(
  state: GateState,
  opts: { burnSubtitles: boolean; blockingJobId: string | null; decisions: Readonly<Record<string, BlockingDecision>> },
): BatchBuildResult {
  if (!canStartBatch(state)) return { ok: false, code: 'GATE_NOT_PASSED' }
  const active = selectedShots(state.shots)
  if (active.some((s) => !(s.durationSec > 0 && s.durationSec <= 15))) return { ok: false, code: 'DURATION_OUT_OF_RANGE' }
  const approved = state.whiteboxConfirmation?.mode === 'whitebox' && !whiteboxNotNeeded(state)
  if (approved && !opts.blockingJobId) return { ok: false, code: 'BLOCKING_JOB_UNKNOWN' }
  const fp = shotsFingerprint(state.shots)
  const confirmed = state.shotsConfirmedFingerprint === fp
  return {
    ok: true,
    body: {
      step1: { script_confirmed: confirmed, storyboard_confirmed: confirmed, turnaround_locked: turnaroundAllLocked(state) },
      step2: approved ? { mode: 'approved', blocking_job_id: opts.blockingJobId as string } : { mode: 'skipped' },
      shots: active.map((s) => ({
        shot_id: s.id,
        duration_sec: s.durationSec,
        blocking: approved ? (opts.decisions[s.id] === 'skip' ? 'skip' : 'use') : 'skip',
      })),
      burn_subtitles: opts.burnSubtitles === true,
    },
  }
}

export interface BatchPlanSummary {
  batchJobId: string
  status: string
  burnSubtitles: boolean
  gpuStarted: boolean
  handoff: string | null
}

/** 只接受「已排隊等待 GPU 核准、且 GPU 未啟動」的回應；其他一律視為無法辨識。 */
export function parseBatchPlan(raw: unknown): BatchPlanSummary | null {
  if (!raw || typeof raw !== 'object') return null
  const r = raw as Record<string, unknown>
  if (typeof r.batch_job_id !== 'string' || !/^[0-9a-f]{32}$/.test(r.batch_job_id)) return null
  if (r.status !== 'queued_awaiting_gpu_approval' || r.gpu_started !== false || typeof r.burn_subtitles !== 'boolean') return null
  return {
    batchJobId: r.batch_job_id,
    status: r.status,
    burnSubtitles: r.burn_subtitles,
    gpuStarted: false,
    handoff: typeof r.cutpilot_handoff === 'string' ? r.cutpilot_handoff : null,
  }
}

export { whiteboxNotNeeded }
