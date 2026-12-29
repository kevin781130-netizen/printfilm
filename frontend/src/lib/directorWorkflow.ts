import type { DirectorShot } from './directorConsole'

/** 導演台產出模式：AI 短劇（敘事為主）／AI MV（音樂驅動、剪輯更快）。 */
export type OutputMode = 'short_drama' | 'mv'

export type OutputModeSpec = {
  label: string
  hint: string
  minSec: number
  maxSec: number
  /** bed=配樂墊底、旁白/對白為主；lead=音樂主導、鏡頭踩拍。 */
  music: 'bed' | 'lead'
}

export const OUTPUT_MODES: Record<OutputMode, OutputModeSpec> = {
  short_drama: { label: 'AI 短劇', hint: '敘事為主，每鏡 5–15 秒，旁白／對白帶動，配樂墊底。', minSec: 5, maxSec: 15, music: 'bed' },
  mv: { label: 'AI MV', hint: '音樂主導，每鏡 5–8 秒踩拍快剪，人物造型保持一致。', minSec: 5, maxSec: 8, music: 'lead' },
}

export function normalizeOutputMode(value: unknown): OutputMode {
  return value === 'mv' ? 'mv' : 'short_drama'
}

/** 依模式把每鏡秒數夾進區間；回傳新陣列，不改原資料。 */
export function applyModeRhythm(shots: readonly DirectorShot[], mode: OutputMode): DirectorShot[] {
  const { minSec, maxSec } = OUTPUT_MODES[mode]
  return shots.map((shot) => ({ ...shot, durationSec: Math.min(maxSec, Math.max(minSec, shot.durationSec)) }))
}

/** MiniMax 每鏡參考圖：預設 12，上限 15。 */
export const MINIMAX_REF_DEFAULT = 12
export const MINIMAX_REF_MAX = 15

export type ShotReferencePlan = { refs: string[]; dropped: number; charactersTruncated: boolean }

/** 每鏡參考：角色鎖臉圖永遠排最前，再補其他參考；去重並套用上限。 */
export function planShotReferences(characterRefs: readonly string[], extraRefs: readonly string[], cap = MINIMAX_REF_DEFAULT): ShotReferencePlan {
  const limit = Math.min(MINIMAX_REF_MAX, Math.max(1, Math.floor(Number.isFinite(cap) ? cap : MINIMAX_REF_DEFAULT)))
  const chars = [...new Set(characterRefs)]
  const extras = [...new Set(extraRefs)].filter((ref) => !chars.includes(ref))
  const all = [...chars, ...extras]
  return { refs: all.slice(0, limit), dropped: Math.max(0, all.length - limit), charactersTruncated: chars.length > limit }
}

export type WorkflowStageKey = 'turnaround' | 'script' | 'storyboard' | 'generate' | 'assemble'
export type WorkflowStageState = 'done' | 'current' | 'todo'
export type WorkflowProgress = {
  characterCount: number
  lockedCount: number
  shotCount: number
  shotsConfirmed: boolean
  generatedCount: number
  assembled: boolean
}

const STAGE_LABELS: Record<WorkflowStageKey, string> = {
  turnaround: '角色三視圖鎖臉',
  script: '腳本',
  storyboard: '分鏡確認',
  generate: '每鏡生成',
  assemble: '最終組裝',
}

/** 五段工作流：第一個未完成的為 current，其後 todo。沒有角色時三視圖視為略過。 */
export function workflowStages(p: WorkflowProgress): { key: WorkflowStageKey; label: string; state: WorkflowStageState }[] {
  const done: Record<WorkflowStageKey, boolean> = {
    turnaround: p.characterCount === 0 || p.lockedCount >= p.characterCount,
    script: p.shotCount > 0,
    storyboard: p.shotCount > 0 && p.shotsConfirmed,
    generate: p.shotCount > 0 && p.generatedCount >= p.shotCount,
    assemble: p.assembled,
  }
  let currentSeen = false
  return (Object.keys(STAGE_LABELS) as WorkflowStageKey[]).map((key) => {
    let state: WorkflowStageState = 'todo'
    if (done[key] && !currentSeen) state = 'done'
    else if (!currentSeen) { state = 'current'; currentSeen = true }
    return { key, label: STAGE_LABELS[key], state }
  })
}

export type RefMod = { name: string; strength: number }
export type DirectorPlanShot = { shot_no: number; prompt: string; duration_s: number; refs: string[]; character_refs: string[]; refmod?: RefMod }
export type DirectorPlanRequest = {
  mode: OutputMode
  ref_cap: number
  models: string[]
  allowed_models: string[]
  shots: DirectorPlanShot[]
  project_id?: number
}

/** 後端 /api/director-workflow/plan 請求：只送選用鏡頭（依序）、已選且可用的模型、夾好的參考上限。無模型或無鏡頭回 null。 */
export function buildPlanRequest(input: {
  shots: readonly DirectorShot[]
  mode: OutputMode
  refCap: number
  selectedModels: readonly string[]
  allowedModels: readonly string[]
  characterRefs: readonly string[]
  extraRefs: readonly string[]
  projectId?: number
  refmod?: RefMod | null
}): DirectorPlanRequest | null {
  const allowed = [...new Set(input.allowedModels)]
  const models = [...new Set(input.selectedModels)].filter((id) => allowed.includes(id))
  const chosen = input.shots.filter((shot) => shot.selected).sort((a, b) => a.shot_no - b.shot_no)
  if (!models.length || !chosen.length) return null
  const cap = Math.min(MINIMAX_REF_MAX, Math.max(1, Math.floor(input.refCap) || MINIMAX_REF_DEFAULT))
  const refmodName = input.refmod?.name.trim() ?? ''
  const refmod: RefMod | undefined = refmodName
    ? { name: refmodName, strength: Math.min(2, Math.max(0.1, Number(input.refmod?.strength) || 1)) }
    : undefined
  return {
    ...(input.projectId ? { project_id: input.projectId } : {}),
    mode: input.mode,
    ref_cap: cap,
    models,
    allowed_models: allowed,
    shots: chosen.map((shot) => ({
      shot_no: shot.shot_no,
      prompt: shot.visual || shot.narration,
      duration_s: shot.durationSec,
      refs: [...input.extraRefs],
      character_refs: [...input.characterRefs],
      ...(refmod ? { refmod } : {}),
    })),
  }
}

type RefSlot = { status?: string; url: string | null }
export type CharacterRefSource = { slots: Record<'front' | 'side' | 'back', RefSlot>; imageUrl: string | null }

/** 角色鎖臉參考：每個角色依 正面→側面→背面 取已就緒的 /static 圖片位址；沒有三視圖時退回單張角色圖。
 *  只收後端能解析的 /static/ 位址（不送資產 ID、外部網址）。 */
export function characterRefUrls(characters: readonly CharacterRefSource[]): string[] {
  const out: string[] = []
  const ok = (u: unknown): u is string => typeof u === 'string' && u.startsWith('/static/')
  for (const c of characters) {
    const views = (['front', 'side', 'back'] as const).map((k) => c.slots[k]).filter((s) => s && s.status !== 'missing' && ok(s.url)).map((s) => s.url as string)
    const picked = views.length ? views : ok(c.imageUrl) ? [c.imageUrl] : []
    for (const u of picked) if (!out.includes(u)) out.push(u)
  }
  return out
}

export type DirectorStatusShot = { shot_no: number; url: string }
export type DirectorStatus = {
  generated: number[]
  assembled_url: string | null
  assembled_stale: boolean
  /** W4131 F1：各鏡可播位址（後端新增欄位；舊後端無此欄位＝undefined）。 */
  shots?: DirectorStatusShot[]
}

/** W4131 F1：由 status 的 generated 清單＋各鏡 URL 建鏡頭卡（selected；無 URL 者不虛構預覽）。 */
export function shotsFromStatus(status: DirectorStatus | null): DirectorShot[] {
  if (!status) return []
  const urls = new Map((status.shots ?? []).map((s) => [s.shot_no, s.url]))
  return status.generated.map((n) => ({
    id: `status-shot-${n}`,
    shot_no: n,
    narration: `既有成果鏡 ${n}`,
    visual: '',
    durationSec: 5,
    selected: true,
    videoUrl: urls.get(n) ?? null,
  }))
}

/** 進度面板的真實來源：後端依實際檔案回報的狀態。 */
export function progressFromStatus(shots: readonly DirectorShot[], status: DirectorStatus | null): { generatedCount: number; assembled: boolean } {
  if (!status) return { generatedCount: 0, assembled: false }
  const wanted = shots.filter((s) => s.selected).map((s) => s.shot_no)
  const done = wanted.filter((n) => status.generated.includes(n)).length
  return { generatedCount: done, assembled: Boolean(status.assembled_url) && !status.assembled_stale && wanted.length > 0 && done === wanted.length }
}

/** 後端狀態回應的嚴格解析；形狀不對就回 null（不讓壞回應弄壞頁面）。 */
export function parseDirectorStatus(raw: unknown): DirectorStatus | null {
  if (!raw || typeof raw !== 'object') return null
  const r = raw as Record<string, unknown>
  if (!Array.isArray(r.generated) || !r.generated.every((n) => Number.isInteger(n) && (n as number) > 0)) return null
  if (r.assembled_url !== null && typeof r.assembled_url !== 'string') return null
  let shots: DirectorStatusShot[] | undefined
  if (r.shots !== undefined) {
    if (!Array.isArray(r.shots)) return null
    for (const s of r.shots) {
      if (!s || typeof s !== 'object' || Array.isArray(s)) return null
      const item = s as Record<string, unknown>
      if (typeof item.shot_no !== 'number' || !Number.isInteger(item.shot_no) || (item.shot_no as number) <= 0) return null
      if (typeof item.url !== 'string' || !(item.url as string).startsWith('/static/')) return null
    }
    shots = r.shots as DirectorStatusShot[]
  }
  return { generated: r.generated as number[], assembled_url: r.assembled_url as string | null, assembled_stale: r.assembled_stale === true, ...(shots ? { shots } : {}) }
}
