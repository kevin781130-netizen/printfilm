/**
 * W4157 導演台 V6：三獨立頁路由、模型設定（Strata、影像／影片 LoRA）、Strata 生稿拆合。全部是純函式。
 */
import type { DirectorShot } from './directorConsole.ts'
import { asCameraAngle, asCameraMovement, asShotSize, type CameraAngle, type CameraMovement, type ShotSize } from './shotGrammar.ts'
import { prefillShotParams } from './shotMedia.ts'
import type { RoleSlot } from './directorV5.ts'
import { asEmotion, type Emotion } from './directorV7.ts'
import { pickDramaAspectRatio, pickDramaResolution, type DramaAspectRatio, type DramaResolution } from './dramaProjectOutputSettings.ts'

export type DirectorView = 'drama' | 'mv' | 'models'
export const VIEW_LABELS: Record<DirectorView, string> = { drama: 'AI 短劇', mv: 'AI MV', models: '模型自選設定' }

export function parseView(search: string): DirectorView {
  const v = new URLSearchParams(search).get('view')
  return v === 'mv' || v === 'models' ? v : 'drama'
}

export type LoraPick = { name: string; weight: number }
// W4219 漫劇 P1：輸出畫幅與解析度（複用 dramaProjectOutputSettings 純函式；隨 DirectorSettings 持久化）。
export type DirectorSettings = { textBaseUrl: string; textModel: string; imageLoras: LoraPick[]; videoLoras: LoraPick[]; aspectRatio: DramaAspectRatio; resolution: DramaResolution }
export const DEFAULT_SETTINGS: DirectorSettings = { textBaseUrl: 'http://127.0.0.1:1234/v1', textModel: '', imageLoras: [], videoLoras: [], aspectRatio: '9:16', resolution: '480p' }

/** LoRA 強度夾在 0～2，取 0.05 刻度；非數字回 1。 */
export function clampWeight(w: number): number {
  if (!Number.isFinite(w)) return 1
  return Math.round(Math.min(2, Math.max(0, w)) * 20) / 20
}

export function toggleLora(list: readonly LoraPick[], name: string): LoraPick[] {
  return list.some((l) => l.name === name) ? list.filter((l) => l.name !== name) : [...list, { name, weight: 1 }]
}

export function setLoraWeight(list: readonly LoraPick[], name: string, weight: number): LoraPick[] {
  return list.map((l) => (l.name === name ? { ...l, weight: clampWeight(weight) } : l))
}

/** /loras 回傳：字串陣列，或 {loras:[{name, kind?}]}；沒標 kind 的影像與影片都可用。 */
export function parseLoraList(raw: unknown): { image: string[]; video: string[] } {
  const list = Array.isArray(raw) ? raw : raw && typeof raw === 'object' && Array.isArray((raw as { loras?: unknown }).loras) ? (raw as { loras: unknown[] }).loras : []
  const out = { image: [] as string[], video: [] as string[] }
  for (const it of list) {
    const name = typeof it === 'string' ? it : it && typeof it === 'object' && typeof (it as { name?: unknown }).name === 'string' ? (it as { name: string }).name : ''
    if (!name) continue
    const kind = it && typeof it === 'object' ? (it as { kind?: unknown }).kind : undefined
    if (kind !== 'video' && !out.image.includes(name)) out.image.push(name)
    if (kind !== 'image' && !out.video.includes(name)) out.video.push(name)
  }
  return out
}

const cleanLoras = (v: unknown): LoraPick[] => Array.isArray(v)
  ? v.filter((l): l is { name: string; weight?: unknown } => !!l && typeof l === 'object' && typeof (l as { name?: unknown }).name === 'string' && !!(l as { name: string }).name)
    .map((l) => ({ name: l.name, weight: clampWeight(Number(l.weight ?? 1)) }))
  : []

export const settingsKey = (projectId: number | null) => `pf-director-settings:${projectId ?? 'none'}`

export function loadSettings(store: Pick<Storage, 'getItem'> | null | undefined, projectId: number | null): DirectorSettings {
  try {
    const raw: unknown = JSON.parse(store?.getItem(settingsKey(projectId)) ?? 'null')
    if (!raw || typeof raw !== 'object') return DEFAULT_SETTINGS
    const r = raw as Record<string, unknown>
    return {
      textBaseUrl: typeof r.textBaseUrl === 'string' && r.textBaseUrl.trim() ? r.textBaseUrl : DEFAULT_SETTINGS.textBaseUrl,
      textModel: typeof r.textModel === 'string' ? r.textModel : '',
      imageLoras: cleanLoras(r.imageLoras),
      videoLoras: cleanLoras(r.videoLoras),
      aspectRatio: pickDramaAspectRatio({ aspect_ratio: r.aspectRatio }),
      resolution: pickDramaResolution({ resolution: r.resolution }),
    }
  } catch { return DEFAULT_SETTINGS }
}

export type GeneratedShot = { narration: string; durationSec?: number; shotSize?: ShotSize; cameraAngle?: CameraAngle; cameraMovement?: CameraMovement; dialogues: { roleSlot: RoleSlot; text: string; emotion: Emotion }[] }

// W4161：後端生稿回的是模型自由填的中文鏡位（近景／仰拍／推鏡…），對到詞表鍵。
const SIZE_WORDS: [RegExp, ShotSize][] = [[/特寫|特写|close/i, 'close_up'], [/近景|胸|medium.?close/i, 'medium_close'], [/中景|medium/i, 'medium'], [/全景|遠景|远景|大遠|wide|long/i, 'wide']]
const ANGLE_WORDS: [RegExp, CameraAngle][] = [[/荷蘭|荷兰|傾斜|倾斜|dutch/i, 'dutch'], [/仰|low/i, 'low'], [/俯|鳥瞰|鸟瞰|high/i, 'high'], [/平|eye/i, 'eye_level']]
const MOVE_WORDS: [RegExp, CameraMovement][] = [[/固定|靜止|静止|static/i, 'static'], [/推|push/i, 'push_in'], [/拉|pull/i, 'pull_out'], [/搖|摇|pan/i, 'pan'], [/移|跟|track/i, 'track']]
const byWords = <T,>(v: unknown, exact: (x: unknown) => T | undefined, words: [RegExp, T][]): T | undefined => {
  const hit = exact(v)
  if (hit !== undefined || typeof v !== 'string' || !v.trim()) return hit
  return words.find(([re]) => re.test(v))?.[1]
}

/** Strata 生稿結果正規化：每鏡畫面腳本、合法鏡位、角色 1～3 的非空台詞。 */
export function parseGeneratedScript(raw: unknown): GeneratedShot[] {
  const shots = raw && typeof raw === 'object' && Array.isArray((raw as { shots?: unknown }).shots) ? (raw as { shots: unknown[] }).shots : []
  const out: GeneratedShot[] = []
  for (const s of shots) {
    if (!s || typeof s !== 'object') continue
    const r = s as Record<string, unknown>
    const narration = String(r.visual ?? r.description ?? r.narration ?? '').trim()
    if (!narration) continue
    const dialogues = (Array.isArray(r.dialogues) ? r.dialogues : [])
      .map((d) => (d && typeof d === 'object' ? d as Record<string, unknown> : {}))
      .map((d) => ({ roleSlot: Number(d.role_slot ?? d.roleSlot), text: String(d.text ?? '').trim(), emotion: asEmotion(d.emotion) }))
      .filter((d): d is { roleSlot: RoleSlot; text: string; emotion: Emotion } => [1, 2, 3].includes(d.roleSlot) && !!d.text)
      .slice(0, 3)
    const dur = Number(r.duration_s)
    out.push({
      narration, ...(Number.isFinite(dur) && dur > 0 ? { durationSec: dur } : {}),
      shotSize: byWords(r.shot_size, asShotSize, SIZE_WORDS), cameraAngle: byWords(r.camera_angle, asCameraAngle, ANGLE_WORDS),
      cameraMovement: byWords(r.camera_movement ?? r.camera_move, asCameraMovement, MOVE_WORDS), dialogues,
    })
  }
  return out
}

export type GeneratedDialogue = { roleSlot: RoleSlot; text: string; voice: string; emotion: Emotion }

/** 生稿 → 鏡頭卡（生稿給的鏡位標為手動，不被預填覆蓋）＋每鏡台詞＋腳本文字。 */
export function applyGeneratedScript(gen: readonly GeneratedShot[], voiceFor: (slot: RoleSlot) => string) {
  const raw: DirectorShot[] = gen.map((g, i) => {
    const manual = (['shotSize', 'cameraAngle', 'cameraMovement'] as const).filter((k) => g[k] !== undefined)
    return { id: `shot-${i + 1}`, shot_no: i + 1, narration: g.narration, visual: '', durationSec: g.durationSec ?? 5, selected: true, shotSize: g.shotSize, cameraAngle: g.cameraAngle, cameraMovement: g.cameraMovement, manualFields: [...manual] }
  })
  const shots = prefillShotParams(raw)
  const dialogues: Record<string, GeneratedDialogue[]> = {}
  gen.forEach((g, i) => { if (g.dialogues.length) dialogues[shots[i].id] = g.dialogues.map((d) => ({ ...d, voice: voiceFor(d.roleSlot) })) })
  return { shots, dialogues, script: gen.map((g) => g.narration).join('\n') }
}

export const randomSeed = () => Math.floor(Math.random() * 2_147_483_647)

/** W4267：六顆常用 LoRA 的繁中用途文案（僅顯示用； LoRA 原名與實際傳輸 ID 不變）。 */
export const LORA_LABELS: Record<string, string> = {
  mvmt_h3_lora_v1_500: "讓人物動作更自然",
  "MMH3-Realism-V2-HyperFlow-ref2va": "加強畫面寫實感",
  "H3_Cinematic_V2.0": "加強電影感打光",
  Motion_Repair_V2: "改善動作連貫性",
  "H3_Image_Fidelity_E10": "加強三視圖人物一致性",
  superdetail_h3_v2: "加強皮膚與布料細節",
}

/** 由 LoRA 檔名取用途文案（去 .safetensors 副檔名比對；無文案回空字串）。 */
export function loraPurpose(name: string): string {
  const stem = String(name || "").replace(/\.safetensors$/i, "")
  return LORA_LABELS[stem] ?? ""
}
