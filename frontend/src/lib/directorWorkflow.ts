import { withoutV7Fields } from './directorV7.ts'
import { angleWord, emotionLabels, moveWord } from './directorV8.ts'
import { SHOT_SIZES } from './shotGrammar.ts'
import type { DirectorShot } from './directorConsole'
import { mediaToPlanRefs, type ShotMediaMap } from './shotMedia.ts'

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
export type DirectorPlanShot = { shot_no: number; prompt: string; duration_s: number; refs: string[]; character_refs: string[]; refmod?: RefMod; seed?: number; loras?: { name: string; weight: number }[]; shot_size?: string; camera_angle?: string; camera_move?: string; emotions?: string[]; audio_refs?: string[]; video_refs?: string[]; has_scene_ref?: boolean; size?: string }
export type DirectorPlanRequest = {
  mode: OutputMode
  ref_cap: number
  models: string[]
  allowed_models: string[]
  shots: DirectorPlanShot[]
  project_id?: number
  /** 鎖定無字幕：禁止畫面自動生成字幕與浮水印（預設 true）。 */
  no_subtitles?: boolean
  audio_mode?: AudioMode
}

/** 後端 /api/director-workflow/plan 請求：只送選用鏡頭（依序）、已選且可用的模型、夾好的參考上限。無模型或無鏡頭回 null。 */
const emotionsOf = (lines: readonly { roleSlot: number; text: string; emotion?: string }[] | undefined) => {
  // W4166：後端 ShotIn.emotions 為 list[str]（V7 送物件會整包 422）。
  const list = emotionLabels(lines)
  return list.length ? { emotions: list } : {}
}

/** W4223：畫幅×解析度→引擎合法 size（H3/tela 的 ShotIn.size）。768p 為獨立一層（9:16=768x1376，W4379 修正：原就近取 720p 層導致 576x1024）；非法值回 9:16/480p 預設層。 */
const ENGINE_SIZE_TABLE: Record<string, Record<string, string>> = {
  '9:16': { '480p': '480x832', '720p': '576x1024', '768p': '768x1376', '1080p': '720x1280' },
  '16:9': { '480p': '832x480', '720p': '1024x576', '768p': '1376x768', '1080p': '1280x720' },
  '1:1': { '480p': '512x512', '720p': '768x768', '768p': '768x768', '1080p': '1024x1024' },
}
export function engineSizeFor(aspectRatio: unknown, resolution: unknown): string {
  const ratio = typeof aspectRatio === 'string' && Object.prototype.hasOwnProperty.call(ENGINE_SIZE_TABLE, aspectRatio) ? aspectRatio : '9:16'
  const res = typeof resolution === 'string' ? resolution : ''
  const tier = Object.prototype.hasOwnProperty.call(ENGINE_SIZE_TABLE[ratio], res) ? res : '480p'
  return ENGINE_SIZE_TABLE[ratio][tier]
}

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
  noSubtitles?: boolean
  audioMode?: AudioMode
  /** W4223：模型頁選定的畫幅與解析度；有提供時每鏡送引擎合法 size（ShotIn.size），未提供不送（向後相容）。 */
  aspectRatio?: string
  resolution?: string
  /** W4144：每鏡素材條（鏡頭 id → 素材）。有該鏡條目時，自動角色槽→character_refs、手動圖片→refs；沒有則沿用全域角色參考。 */
  shotMedia?: ShotMediaMap
  /** W4157：每鏡送出的完整提示詞（H3 格式化）；沒給就用畫面描述。 */
  promptFor?: (shot: DirectorShot) => string
  /** W4157：鏡頭 id → 鎖定的 seed；沒鎖不送（隨機）。 */
  seeds?: Readonly<Record<string, number>>
  /** W4157：影片 LoRA（每鏡一同送出）。 */
  loras?: readonly { name: string; weight: number }[]
  /** W4301：每鏡 LoRA（自訂優先、否則由呼叫端回落全域）；有提供時取代上面的全域 loras；回傳空陣列＝這鏡不送 loras。 */
  lorasFor?: (shot: DirectorShot) => readonly { name: string; weight: number }[]
  /** W4161：每鏡台詞（取角色＋情緒）。 */
  dialoguesFor?: (shot: DirectorShot) => readonly { roleSlot: number; text: string; emotion?: string }[]
  /** W4237 MV V2 視覺錨點：keyVisual 全片自動帶入每鏡圖片列尾端（鎖統一色調）；
   *  singer 僅自動貼入 shotTypeOf 回 'singing' 的鏡（🎤 歌手對唱），B-roll 不硬塞。未提供＝完全不變（向後相容）。 */
  mvAnchors?: { keyVisual?: string | null; singer?: string | null; shotTypeOf?: (shot: DirectorShot) => 'singing' | 'broll' | undefined }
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
  // W4223：有提供畫幅／解析度時轉成引擎合法 size，隨每鏡送出（後端 ShotIn.size）。
  const size = input.aspectRatio !== undefined || input.resolution !== undefined ? engineSizeFor(input.aspectRatio, input.resolution) : null
  // W4237：MV 視覺錨點只收 /static/ 位址；未提供時 below 的 refs/characterRefs 完全維持原邏輯。
  const mvKey = input.mvAnchors && typeof input.mvAnchors.keyVisual === 'string' && input.mvAnchors.keyVisual.startsWith('/static/') ? input.mvAnchors.keyVisual : null
  const mvSinger = input.mvAnchors && typeof input.mvAnchors.singer === 'string' && input.mvAnchors.singer.startsWith('/static/') ? input.mvAnchors.singer : null
  return {
    ...(input.projectId ? { project_id: input.projectId } : {}),
    mode: input.mode,
    no_subtitles: input.noSubtitles !== false,
    audio_mode: normalizeAudioMode(input.audioMode, input.mode),
    ref_cap: cap,
    models,
    allowed_models: allowed,
    shots: chosen.map((shot) => {
      const own = input.shotMedia && Object.prototype.hasOwnProperty.call(input.shotMedia, shot.id) ? mediaToPlanRefs(input.shotMedia[shot.id]) : null
      // W4201：該鏡有場景定稿圖（scene_auto）時送明確標記，後端據此加防白底護欄。
      const hasSceneRef = !!(input.shotMedia && (input.shotMedia[shot.id] ?? []).some((it) => it.origin === 'scene_auto'))
      const refs = own ? [...new Set([...own.refs, ...input.extraRefs])] : [...input.extraRefs]
      const characterRefs = own ? own.characterRefs : [...input.characterRefs]
      // W4237：主視覺定調帶入每鏡圖片列尾端；歌手造型僅貼入 🎤 歌手對唱鏡。
      const finalRefs = mvKey && !refs.includes(mvKey) ? [...refs, mvKey] : refs
      const singing = input.mvAnchors?.shotTypeOf?.(shot) === 'singing'
      const finalChars = singing && mvSinger && !characterRefs.includes(mvSinger) ? [...characterRefs, mvSinger] : characterRefs
      // W4241：MV 模式下 🎬 視覺空鏡（非對唱）不派發對唱音軌——audio_refs 過濾掉 mv_shot_*.wav，只送純畫面。
      const audioRefs = own ? own.audioRefs : []
      const finalAudio = input.mvAnchors !== undefined && !singing
        ? audioRefs.filter((u) => !/mv_shot_\d+\.wav$/i.test(u.split(/[?#]/)[0]))
        : audioRefs
      const shotLoras = input.lorasFor ? input.lorasFor(shot) : input.loras
      return {
        shot_no: shot.shot_no,
        prompt: input.promptFor?.(shot) || shot.visual || shot.narration,
        duration_s: shot.durationSec,
        refs: finalRefs,
        character_refs: finalChars,
        ...(size ? { size } : {}),
        ...(refmod ? { refmod } : {}),
        ...(Number.isSafeInteger(input.seeds?.[shot.id]) ? { seed: input.seeds![shot.id] } : {}),
        ...(shotLoras?.length ? { loras: shotLoras.map((l) => ({ name: l.name, weight: l.weight })) } : {}),
        // W4166：鏡位送中文（與 H3 prompt 同字），後端保底併入 prompt 時不會出現 close_up 這種鍵名。
        ...(shot.shotSize ? { shot_size: SHOT_SIZES[shot.shotSize] } : {}),
        ...(shot.cameraAngle ? { camera_angle: angleWord(shot.cameraAngle) } : {}),
        ...(shot.cameraMovement ? { camera_move: moveWord(shot.cameraMovement) } : {}),
        ...(finalAudio.length ? { audio_refs: finalAudio } : {}),
        ...(own?.videoRefs.length ? { video_refs: own.videoRefs } : {}),
        ...(hasSceneRef ? { has_scene_ref: true } : {}),
        ...emotionsOf(input.dialoguesFor?.(shot)),
      }
    }),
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
  episodes?: { number: number; url: string }[]
  assembled_stale: boolean
  /** W4131 F1：各鏡可播位址（後端新增欄位；舊後端無此欄位＝undefined）。 */
  shots?: DirectorStatusShot[]
  /** 後端新增：已鎖定角色參考圖（/static 位址）；舊後端無此欄位＝undefined。 */
  character_refs?: string[]
  /** W4176：場景定稿檔 [{scene_slot, angle, url}]。 */
  scene_refs?: { scene_slot: number; angle: string; url: string }[]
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
  if (r.assembled_url != null && typeof r.assembled_url !== 'string') return null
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
  // 後端 director_state.character_refs 回的是 [{label, url}]；舊版／測試也可能直接是字串位址，兩種都收。
  const refUrl = (u: unknown): string | null => {
    const v = typeof u === 'string' ? u : u && typeof u === 'object' ? (u as Record<string, unknown>).url : null
    return typeof v === 'string' && v.startsWith('/static/') ? v : null
  }
  const sceneRefs = Array.isArray(r.scene_refs)
    ? r.scene_refs.filter((x): x is { scene_slot: number; angle: string; url: string } => !!x && typeof x === 'object' && typeof (x as Record<string, unknown>).url === 'string' && ((x as Record<string, unknown>).url as string).startsWith('/static/')).map((x) => ({ scene_slot: Number(x.scene_slot), angle: String(x.angle), url: x.url }))
    : undefined
  const charRefs = Array.isArray(r.character_refs) ? [...new Set(r.character_refs.map(refUrl).filter((u): u is string => u !== null))] : undefined
  return {
    generated: r.generated as number[],
    assembled_url: (r.assembled_url ?? null) as string | null,
    ...(Array.isArray(r.episodes) ? { episodes: parseEpisodes(r.episodes) } : {}),
    assembled_stale: r.assembled_stale === true,
    ...(shots ? { shots } : {}),
    ...(charRefs ? { character_refs: charRefs } : {}),
    ...(sceneRefs ? { scene_refs: sceneRefs } : {}),
  }
}

export type AudioMode = 'bed' | 'lead' | 'original' | 'mute'
export const AUDIO_MODES: { key: AudioMode; label: string; hint: string }[] = [
  { key: 'bed', label: '配樂墊底', hint: '配樂音量低，讓旁白與對白清楚（短劇預設）。' },
  { key: 'lead', label: '音樂主導', hint: '配樂為主，鏡頭踩拍（MV 預設）。' },
  { key: 'original', label: '保留原聲', hint: '保留影片模型生成的原聲，不混入配樂。' },
  { key: 'mute', label: '靜音', hint: '成片不帶任何音軌。' },
]

/** 音訊模式：沒指定或不認得時，依產出模式取預設（短劇＝墊底、MV＝音樂主導）。 */
export function normalizeAudioMode(value: unknown, mode: OutputMode): AudioMode {
  return AUDIO_MODES.some((m) => m.key === value) ? (value as AudioMode) : mode === 'mv' ? 'lead' : 'bed'
}

export type WorkbenchTabKey = 'script' | 'cast' | 'audio' | 'output'
export const WORKBENCH_TABS: { key: WorkbenchTabKey; label: string }[] = [
  { key: 'script', label: '腳本與分鏡' },
  { key: 'cast', label: '角色三視圖鎖臉' },
  { key: 'audio', label: '聲音・配樂・無字幕' },
  { key: 'output', label: '出片與成片預覽' },
]

/** 舊後端的請求模型拒絕未知欄位（422）：重試時拿掉較新的欄位。 */
export function withoutNewFields(req: DirectorPlanRequest): DirectorPlanRequest {
  const { no_subtitles: _n, audio_mode: _a, ...rest } = req
  void _n; void _a
  // W4157：舊後端 ShotIn 不收 loras（extra=forbid）；prompt 與 seed 舊後端本來就收，保留。
  return { ...rest, shots: withoutV7Fields(rest).shots.map(({ loras: _l, ...shot }) => { void _l; return shot }) }
}

/** 專案在舊漫劇表不存在（例如一般短片專案）：這種「讀不到」是正常情況，不當成紅框錯誤。 */
export function isProjectMissingError(message: string | null | undefined): boolean {
  return typeof message === 'string' && /不存在|not\s*found|404/i.test(message)
}

function parseEpisodes(values: unknown[]): { number: number; url: string }[] {
  const rows = new Map<number, string>()
  for (const item of values) {
    if (!item || typeof item !== 'object') continue
    const row = item as Record<string, unknown>
    const number = row.episode_no ?? row.number
    const url = row.assembled_url ?? row.url
    if (typeof number === 'number' && Number.isSafeInteger(number) && number > 0 &&
        typeof url === 'string' && url.startsWith('/static/') && !rows.has(number)) rows.set(number, url)
  }
  return [...rows].map(([number, url]) => ({ number, url }))
}

export function episodeRows(status: DirectorStatus | null, drafts: number[]) {
  const rows = new Map<number, string | null>()
  if (status?.episodes?.length) {
    for (const row of status.episodes) rows.set(row.number, row.url)
  } else if (status?.assembled_url?.startsWith('/static/')) rows.set(1, status.assembled_url)
  for (const number of drafts) if (!rows.has(number)) rows.set(number, null)
  return [...rows].sort(([a], [b]) => a - b).map(([number, url]) => ({ number, url }))
}
