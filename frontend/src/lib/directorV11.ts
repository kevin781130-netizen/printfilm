/**
 * W4179 導演台 V11：整份工作台快照（GET/PUT /workspace/{pid}）序列化／還原，與 TTS 引擎選擇。純函式。
 * 只存後端讀得到的 /static 位址；本機 blob 占位（重整即失效）一律不存。
 */
import type { DirectorShot } from './directorConsole.ts'
import { asCameraAngle, asCameraMovement, asShotSize } from './shotGrammar.ts'
import type { MediaItem, ShotMediaMap } from './shotMedia.ts'
import type { CastSlot } from './castSlots.ts'
import type { SceneSlot, ShotScene } from './directorV10.ts'
import { asEmotion } from './directorV7.ts'
import { cleanLoraPicks, type ShotLoraOverrides } from './directorShotLora.ts'
import type { LoraPick } from './directorV6.ts'
import { pickDramaAspectRatio, pickDramaResolution, type DramaAspectRatio, type DramaResolution } from './dramaProjectOutputSettings.ts'

export type WorkspaceDialogue = { roleSlot: 1 | 2 | 3; text: string; emotion: string; voice?: string }
export type WorkspaceShot = {
  id: string; shot_no: number; narration: string; duration_s: number
  shot_size?: string; camera_angle?: string; camera_move?: string
  selected: boolean; confirmed: boolean; inherit_prev: boolean
  seed?: number; seed_locked: boolean; scene_slot: 0 | 1 | 2 | 3; include_reverse: boolean; skill_prompt?: string
  /** W4241：MV 鏡 metadata（🎤/🎬 與時間碼）；重整不遺失。非 MV 鏡無此欄位。 */
  mv?: { shot_type: 'singing' | 'broll'; section: string; energy: string; start_s: number; end_s: number }
}
export type WorkspaceSnapshot = {
  version: 1
  idea: string
  shots: WorkspaceShot[]
  dialogues: Record<string, WorkspaceDialogue[]>
  cast: CastSlot[]
  scenes: SceneSlot[]
  shotMedia: Record<string, (MediaItem & { source: string })[]>
  noSubtitles: boolean
  musicUrl: string
  musicName: string
  /** W4219 漫劇 P1：輸出畫幅與解析度（存進 workspace.json，重整不遺失）。 */
  aspectRatio: string
  resolution: string
}

export type WorkspaceState = {
  idea: string
  shots: readonly DirectorShot[]
  dialogues: Readonly<Record<string, readonly { roleSlot: number; text: string; emotion?: string; voice?: string }[]>>
  confirmed: Readonly<Record<string, boolean>>
  inherit: Readonly<Record<string, boolean>>
  seeds: Readonly<Record<string, number>>
  skillPrompts: Readonly<Record<string, string>>
  shotScenes: Readonly<Record<string, ShotScene>>
  cast: readonly CastSlot[]
  scenes: readonly SceneSlot[]
  shotMedia: ShotMediaMap
  noSubtitles: boolean
  musicUrl: string
  musicName: string
  /** W4219 漫劇 P1：輸出畫幅與解析度。 */
  aspectRatio: string
  resolution: string
  /** W4301：每鏡自訂 LoRA 覆蓋（沒有該鏡＝跟隨全域；空陣列＝這鏡不掛）。 */
  loraOverrides?: ShotLoraOverrides
}

const keep = (u: unknown): u is string => typeof u === 'string' && u.startsWith('/static/')
const keepOrEmpty = (u: unknown) => (keep(u) ? u : '')

export function buildWorkspaceSnapshot(s: WorkspaceState): WorkspaceSnapshot {
  const shotIds = new Set(s.shots.map((x) => x.id))
  return {
    version: 1,
    idea: s.idea,
    shots: s.shots.map((x) => ({
      id: x.id, shot_no: x.shot_no, narration: x.narration, duration_s: x.durationSec,
      ...(x.shotSize ? { shot_size: x.shotSize } : {}), ...(x.cameraAngle ? { camera_angle: x.cameraAngle } : {}), ...(x.cameraMovement ? { camera_move: x.cameraMovement } : {}),
      selected: x.selected, confirmed: !!s.confirmed[x.id], inherit_prev: !!s.inherit[x.id],
      ...(Number.isSafeInteger(s.seeds[x.id]) ? { seed: s.seeds[x.id] } : {}), seed_locked: Number.isSafeInteger(s.seeds[x.id]),
      scene_slot: s.shotScenes[x.id]?.slot ?? 0, include_reverse: !!s.shotScenes[x.id]?.reverse,
      ...(s.skillPrompts[x.id] ? { skill_prompt: s.skillPrompts[x.id] } : {}),
      // W4301：只有自訂的鏡才寫 loras（含空陣列＝明確不掛）；沒有＝跟隨全域，舊檔相容。
      ...(s.loraOverrides && Object.prototype.hasOwnProperty.call(s.loraOverrides, x.id) ? { loras: cleanLoraPicks(s.loraOverrides[x.id]) } : {}),
      // W4241：MV 鏡 metadata 持久化（🎤/🎬 與時間碼），重整不遺失。
      ...(x.mv ? { mv: { shot_type: x.mv.shotType, section: x.mv.section, energy: x.mv.energy, start_s: x.mv.startSec, end_s: x.mv.endSec } } : {}),
    })),
    dialogues: Object.fromEntries(Object.entries(s.dialogues).filter(([id]) => shotIds.has(id)).map(([id, lines]) => [id, lines
      .filter((l) => [1, 2, 3].includes(l.roleSlot))
      .map((l) => ({ roleSlot: l.roleSlot as 1 | 2 | 3, text: l.text, emotion: asEmotion(l.emotion), ...(l.voice ? { voice: l.voice } : {}) }))])),
    cast: s.cast.map((c) => ({ ...c, head: keepOrEmpty(c.head), sheet: keepOrEmpty(c.sheet) })),
    scenes: s.scenes.map((c) => ({ ...c, main: keepOrEmpty(c.main), reverse: keepOrEmpty(c.reverse) })),
    shotMedia: Object.fromEntries(Object.entries(s.shotMedia).filter(([id]) => shotIds.has(id)).map(([id, items]) => [id, items
      .filter((it) => keep(it.url))
      .map((it) => ({ id: it.id, kind: it.kind, url: it.url, origin: it.origin, source: it.origin, label: it.label, ...(it.dialogueSlot ? { dialogueSlot: it.dialogueSlot } : {}) }))])),
    noSubtitles: s.noSubtitles,
    musicUrl: keepOrEmpty(s.musicUrl),
    musicName: keep(s.musicUrl) ? s.musicName : '',
    aspectRatio: s.aspectRatio,
    resolution: s.resolution,
  }
}

export type RestoredWorkspace = {
  idea: string
  shots: DirectorShot[]
  dialogues: Record<string, { roleSlot: 1 | 2 | 3; text: string; emotion: string; voice: string }[]>
  confirmed: Record<string, boolean>
  inherit: Record<string, boolean>
  seeds: Record<string, number>
  skillPrompts: Record<string, string>
  shotScenes: Record<string, ShotScene>
  cast: CastSlot[] | null
  scenes: SceneSlot[] | null
  shotMedia: ShotMediaMap
  noSubtitles: boolean
  musicUrl: string
  musicName: string
  /** W4219 漫劇 P1：還原的輸出畫幅與解析度（無該欄位時為 null，向後相容）。 */
  aspectRatio: DramaAspectRatio | null
  resolution: DramaResolution | null
  /** W4301：還原的每鏡自訂 LoRA（以鏡頭 id 為鍵；缺欄位＝跟隨全域）。 */
  loraOverrides: Record<string, LoraPick[]>
}

const obj = (v: unknown): Record<string, unknown> | null => (v && typeof v === 'object' && !Array.isArray(v) ? (v as Record<string, unknown>) : null)
const str = (v: unknown) => (typeof v === 'string' ? v : '')
const slot3 = (v: unknown): 1 | 2 | 3 | null => ([1, 2, 3].includes(Number(v)) ? (Number(v) as 1 | 2 | 3) : null)
const ORIGINS = ['character_auto', 'manual', 'scene_auto'] as const
const KINDS = ['image', 'audio', 'video'] as const

/** GET /workspace 回應 → 前端狀態。接受 {workspace:{…}} 或裸物件；沒有鏡頭（空工作台）回 null，畫面維持原樣。 */
export function parseWorkspace(raw: unknown, voiceFor: (slot: 1 | 2 | 3) => string): RestoredWorkspace | null {
  const top = obj(raw)
  const w = obj(top?.workspace) ?? top
  if (!w || !Array.isArray(w.shots) || !w.shots.length) return null
  const shots: DirectorShot[] = []
  const confirmed: Record<string, boolean> = {}
  const inherit: Record<string, boolean> = {}
  const seeds: Record<string, number> = {}
  const skillPrompts: Record<string, string> = {}
  const shotScenes: Record<string, ShotScene> = {}
  const loraOverrides: Record<string, LoraPick[]> = {}
  const noToId = new Map<number, string>()
  w.shots.forEach((rawShot, i) => {
    const s = obj(rawShot)
    if (!s) return
    const shotNo = Number.isInteger(s.shot_no) && (s.shot_no as number) > 0 ? (s.shot_no as number) : i + 1
    const id = str(s.id) || `shot-${shotNo}`
    noToId.set(shotNo, id)
    const shotSize = asShotSize(s.shot_size); const cameraAngle = asCameraAngle(s.camera_angle); const cameraMovement = asCameraMovement(s.camera_move)
    const dur = Number(s.duration_s)
    // W4241：還原 MV 鏡 metadata（🎤/🎬 與時間碼）；缺欄位／非法 → 不還原（向後相容）。
    const mvRaw = obj(s.mv)
    const mv = mvRaw && (mvRaw.shot_type === 'singing' || mvRaw.shot_type === 'broll')
      && Number.isFinite(Number(mvRaw.start_s)) && Number.isFinite(Number(mvRaw.end_s))
      ? { section: str(mvRaw.section), energy: str(mvRaw.energy), shotType: mvRaw.shot_type as 'singing' | 'broll', startSec: Number(mvRaw.start_s), endSec: Number(mvRaw.end_s) }
      : null
    shots.push({
      id, shot_no: shotNo, narration: str(s.narration), visual: '', durationSec: Number.isFinite(dur) && dur > 0 ? dur : 5, selected: s.selected !== false,
      ...(shotSize ? { shotSize } : {}), ...(cameraAngle ? { cameraAngle } : {}), ...(cameraMovement ? { cameraMovement } : {}),
      ...(mv ? { mv } : {}),
      manualFields: [shotSize && 'shotSize', cameraAngle && 'cameraAngle', cameraMovement && 'cameraMovement'].filter(Boolean) as string[],
    })
    if (s.confirmed === true) confirmed[id] = true
    if (s.inherit_prev === true) inherit[id] = true
    if (s.seed_locked !== false && Number.isSafeInteger(s.seed)) seeds[id] = s.seed as number
    if (str(s.skill_prompt).trim()) skillPrompts[id] = str(s.skill_prompt)
    if (Array.isArray(s.loras)) loraOverrides[id] = cleanLoraPicks(s.loras)
    const sc = slot3(s.scene_slot)
    if (sc) shotScenes[id] = { slot: sc, reverse: s.include_reverse === true }
  })
  // 台詞／素材以鏡頭 id 為鍵；也容許以鏡號為鍵的舊格式。
  const keyOf = (k: string) => (shots.some((x) => x.id === k) ? k : noToId.get(Number(k)) ?? null)
  const dialogues: RestoredWorkspace['dialogues'] = {}
  for (const [k, lines] of Object.entries(obj(w.dialogues) ?? {})) {
    const id = keyOf(k)
    if (!id || !Array.isArray(lines)) continue
    const rows = lines.map(obj).filter((l): l is Record<string, unknown> => !!l && !!slot3(l.roleSlot ?? l.role_slot))
      .map((l) => { const r = slot3(l.roleSlot ?? l.role_slot)!; return { roleSlot: r, text: str(l.text), emotion: asEmotion(l.emotion) as string, voice: str(l.voice) || voiceFor(r) } })
      .slice(0, 3)
    if (rows.length) dialogues[id] = rows
  }
  const shotMedia: ShotMediaMap = {}
  for (const [k, items] of Object.entries(obj(w.shotMedia ?? w.shot_media) ?? {})) {
    const id = keyOf(k)
    if (!id || !Array.isArray(items)) continue
    shotMedia[id] = items.map(obj).filter((it): it is Record<string, unknown> => !!it && keep(it.url) && (KINDS as readonly unknown[]).includes(it.kind))
      .map((it, j) => {
        const o = (ORIGINS as readonly unknown[]).includes(it.origin) ? it.origin : (ORIGINS as readonly unknown[]).includes(it.source) ? it.source : 'manual'
        const ds = slot3(it.dialogueSlot)
        return { id: str(it.id) || `ws-${id}-${j}`, kind: it.kind as MediaItem['kind'], url: it.url as string, origin: o as MediaItem['origin'], label: str(it.label), ...(ds ? { dialogueSlot: ds } : {}) }
      })
  }
  const cast = Array.isArray(w.cast) ? w.cast.map(obj).filter((c): c is Record<string, unknown> => !!c && !!str(c.id)).slice(0, 3)
    .map((c) => ({ id: str(c.id), name: str(c.name) || str(c.id), head: keepOrEmpty(c.head), sheet: keepOrEmpty(c.sheet), enabled: c.enabled !== false, ...(str(c.voice) ? { voice: str(c.voice) } : {}), ...(c.voiceLocked === true ? { voiceLocked: true } : {}) })) : null
  const scenes = Array.isArray(w.scenes) ? ([1, 2, 3] as const).map((n) => {
    const c = w.scenes ? (w.scenes as unknown[]).map(obj).find((x) => x && Number(x.slot) === n) : null
    return { slot: n, name: str(c?.name), lighting: str(c?.lighting) || '自然日景', main: keepOrEmpty(c?.main), reverse: keepOrEmpty(c?.reverse) }
  }) : null
  // W4219 漫劇 P1：還原輸出畫幅與解析度（複用純函式驗證；缺欄位／非法 → null，向後相容不覆蓋）。
  const ratioRaw = typeof w.aspectRatio === 'string' ? w.aspectRatio.trim() : ''
  const resRaw = typeof w.resolution === 'string' ? w.resolution.trim() : ''
  const aspectRatio = ratioRaw && pickDramaAspectRatio({ aspect_ratio: ratioRaw }) === ratioRaw ? (ratioRaw as DramaAspectRatio) : null
  const resolution = resRaw && pickDramaResolution({ resolution: resRaw }) === resRaw ? (resRaw as DramaResolution) : null
  return {
    idea: str(w.idea), shots, dialogues, confirmed, inherit, seeds, skillPrompts, shotScenes, cast: cast && cast.length ? cast : null, scenes, shotMedia,
    noSubtitles: w.noSubtitles !== false, musicUrl: keepOrEmpty(w.musicUrl), musicName: keep(w.musicUrl) ? str(w.musicName) : '',
    aspectRatio, resolution, loraOverrides,
  }
}

/** 還原時保留後端 status 最新成果影片（以鏡號對應）。 */
export function withStatusVideos(shots: readonly DirectorShot[], statusShots: readonly { shot_no: number; url: string }[] | undefined): DirectorShot[] {
  const urls = new Map((statusShots ?? []).map((s) => [s.shot_no, s.url]))
  return shots.map((s) => (urls.has(s.shot_no) ? { ...s, videoUrl: urls.get(s.shot_no)! } : s))
}

export type SaveState = 'idle' | 'saving' | 'saved' | 'error'
export const SAVE_LABELS: Record<SaveState, string> = { idle: '', saving: '儲存中…', saved: '已儲存', error: '儲存失敗（會再試）' }
export const AUTOSAVE_MS = 600
