/**
 * W4144 H3 融合版導演台：單鏡多模態參考條、一鍵貼合角色三視圖、腳本自動預填 4 參數、新增／刪除鏡頭。
 * 全部是純函式；上限對齊 MiniMax-H3：圖 ≤9、音 ≤3、影 ≤3，三類合計 ≤12。
 */
import type { DirectorShot } from './directorConsole.ts'
import type { BeatTable, CameraAngle, CameraMovement, ShotSize } from './shotGrammar.ts'

export type MediaKind = 'image' | 'audio' | 'video'
/** character_auto＝一鍵貼合寫入的角色鎖臉槽；manual＝導演手動加入（永不被貼合覆蓋）。 */
/** W4176：scene_auto＝分鏡綁定的場景定稿空景（永遠排在圖片列尾端）。 */
export type MediaOrigin = 'character_auto' | 'manual' | 'scene_auto'
export type MediaItem = { id: string; kind: MediaKind; url: string; origin: MediaOrigin; label: string; /** W4155：獨立台詞產生的音訊，對應角色 1/2/3。 */ dialogueSlot?: 1 | 2 | 3 }
export type ShotMediaMap = Record<string, MediaItem[]>

export const MEDIA_LIMITS = { image: 9, audio: 3, video: 3, total: 12 } as const
export const MEDIA_KIND_LABELS: Record<MediaKind, string> = { image: '圖片', audio: '音頻', video: '視頻' }
/** 一鍵貼合寫入的角色槽數（鎖入每鏡最前面（最多 3 角色共 6 張））。 */
export const CHARACTER_SLOTS = 6

export function countMedia(items: readonly MediaItem[]): { image: number; audio: number; video: number; total: number } {
  const c = { image: 0, audio: 0, video: 0, total: items.length }
  for (const it of items) c[it.kind] += 1
  return c
}

/** 能不能再加一個指定類型；不行時 reason 就是要給導演看的鎖死提示。 */
export function canAdd(items: readonly MediaItem[], kind: MediaKind): { ok: boolean; reason?: string } {
  const c = countMedia(items)
  if (c.total >= MEDIA_LIMITS.total) return { ok: false, reason: `已達 MiniMax-H3 單鏡上限 ${MEDIA_LIMITS.total}（圖＋音＋影合計），請先移除一項再新增。` }
  if (c[kind] >= MEDIA_LIMITS[kind]) return { ok: false, reason: `${MEDIA_KIND_LABELS[kind]}已達上限 ${MEDIA_LIMITS[kind]}。` }
  return { ok: true }
}

export function addMedia(items: readonly MediaItem[], item: MediaItem): { ok: boolean; items: MediaItem[]; reason?: string } {
  const gate = canAdd(items, item.kind)
  if (!gate.ok) return { ok: false, items: [...items], reason: gate.reason }
  if (!item.url.startsWith('/static/') && !item.url.startsWith('blob:')) return { ok: false, items: [...items], reason: '位址必須以 /static/ 開頭（後端不收外部網址）。' }
  if (items.some((it) => it.url === item.url)) return { ok: false, items: [...items], reason: '這個素材已在此鏡中。' }
  return { ok: true, items: [...items, item] }
}

export function removeMedia(items: readonly MediaItem[], id: string): MediaItem[] {
  return items.filter((it) => it.id !== id)
}

const CHARACTER_HINT = /角色|主角|人物|少[女年]|男[人孩子]|女[人孩子]|[他她]/
const EMPTY_HINT = /空[鏡镜]|無人|无人|純風景|纯风景|純景|空景/

/** 純空鏡：提示詞標了空鏡／無人／純風景，而且沒有提到角色。 */
export function isEmptyShot(shot: Pick<DirectorShot, 'narration' | 'visual'>): boolean {
  const text = `${shot.narration} ${shot.visual}`
  return EMPTY_HINT.test(text) && !CHARACTER_HINT.test(text)
}

export type FitResult = { media: ShotMediaMap; skippedEmpty: string[]; skippedFull: string[]; fittedShots: number }

/**
 * 一鍵貼合：把勾選角色的鎖臉圖（頭肩＋三視圖，最多 6 張）鎖入每鏡最前面，標為 character_auto。
 * 先移除該鏡舊的自動槽再重寫（可重複按、不堆疊）；手動素材原封不動；空鏡不塞；永遠不超過單類與總上限。
 */
export function fitCharacterRefs(media: ShotMediaMap, shots: readonly DirectorShot[], characterUrls: readonly string[]): FitResult {
  const next: ShotMediaMap = { ...media }
  const skippedEmpty: string[] = []
  const skippedFull: string[] = []
  let fittedShots = 0
  const urls = [...new Set(characterUrls.filter((u) => u.startsWith('/static/') || u.startsWith('blob:')))]
  for (const shot of shots) {
    const manual = (media[shot.id] ?? []).filter((it) => it.origin !== 'character_auto')
    if (isEmptyShot(shot)) {
      next[shot.id] = manual
      skippedEmpty.push(shot.id)
      continue
    }
    const manualUrls = new Set(manual.map((it) => it.url))
    const candidates = urls.filter((u) => !manualUrls.has(u)).slice(0, CHARACTER_SLOTS)
    const c = countMedia(manual)
    const room = Math.max(0, Math.min(MEDIA_LIMITS.image - c.image, MEDIA_LIMITS.total - c.total))
    const take = candidates.slice(0, room)
    if (take.length < candidates.length) skippedFull.push(shot.id)
    const auto: MediaItem[] = take.map((url, i) => ({ id: `auto-${shot.id}-${i + 1}`, kind: 'image', url, origin: 'character_auto', label: `角色圖 ${i + 1}` }))
    next[shot.id] = [...auto, ...manual]
    if (auto.length) fittedShots += 1
  }
  return { media: next, skippedEmpty, skippedFull, fittedShots }
}

/** 單鏡素材 → /plan 請求：自動角色槽走 character_refs（排最前）、手動圖片走 refs；
 *  W4166：音訊／影片依格子順序走 audio_refs／video_refs（只送 /static，本機占位 blob 不送）。 */
export function mediaToPlanRefs(items: readonly MediaItem[]): { characterRefs: string[]; refs: string[]; audioRefs: string[]; videoRefs: string[] } {
  const urls = (kind: MediaKind) => items.filter((it) => it.kind === kind && it.url.startsWith('/static/')).map((it) => it.url)
  return {
    audioRefs: urls('audio'),
    videoRefs: urls('video'),
    characterRefs: items.filter((it) => it.url.startsWith('/static/') && it.kind === 'image' && it.origin === 'character_auto').map((it) => it.url),
    // W4176：手動圖與場景空景都走 refs，維持素材列順序（場景在尾端）。
    refs: items.filter((it) => it.url.startsWith('/static/') && it.kind === 'image' && it.origin !== 'character_auto').map((it) => it.url),
  }
}

// ───────── 腳本自動預填 4 參數 ─────────

type Grammar = { shotSize?: ShotSize; cameraAngle?: CameraAngle; cameraMovement?: CameraMovement }

function inferSize(text: string): ShotSize {
  if (/大?特寫|特写|眼睛|眼神|表情|淚|泪/.test(text)) return 'close_up'
  if (/近景|胸像|肩/.test(text)) return 'medium_close'
  if (/遠景|远景|全景|空[鏡镜]|風景|风景|天際|天际|夜空|俯瞰|鳥瞰|鸟瞰|航拍/.test(text)) return 'wide'
  return 'medium'
}
function inferAngle(text: string): CameraAngle {
  if (/荷蘭|荷兰|傾斜|倾斜/.test(text)) return 'dutch'
  if (/仰拍|仰視|仰视|仰角/.test(text)) return 'low'
  if (/俯拍|俯瞰|俯視|俯视|鳥瞰|鸟瞰|航拍|高角度/.test(text)) return 'high'
  return 'eye_level'
}
function inferMovement(text: string): CameraMovement {
  if (/固定|靜止|静止|定鏡|定镜/.test(text)) return 'static'
  if (/推近|推鏡|推镜|推進|推进|前推|推向/.test(text)) return 'push_in'
  if (/拉遠|拉远|拉鏡|拉镜|拉開|拉开|後拉|后拉/.test(text)) return 'pull_out'
  if (/搖|摇|橫掃|横扫|掃視|扫视/.test(text)) return 'pan'
  if (/跟拍|跟隨|跟随|移鏡|移镜|平移|追隨|追随|追拍/.test(text)) return 'track'
  return 'static'
}

const GRAMMAR_FIELDS = ['shotSize', 'cameraAngle', 'cameraMovement', 'beatId'] as const

const isManual = (shot: DirectorShot, field: (typeof GRAMMAR_FIELDS)[number]) => shot.manualFields?.includes(field) === true

/**
 * 依每鏡文字關鍵字與鏡序預填 鏡頭大小／機位角度／運鏡／所屬節拍，當作可微調的範例。
 * 只填「尚未有值且導演沒手動動過」的欄位；有節拍表時依鏡序等比分配節拍。回傳新陣列。
 */
export function prefillShotParams(shots: readonly DirectorShot[], beats?: BeatTable): DirectorShot[] {
  const list = beats && beats.status === 'ready' ? beats.beats : []
  return shots.map((shot, index) => {
    const text = `${shot.narration} ${shot.visual}`
    const patch: Grammar & { beatId?: string } = {}
    if (shot.shotSize === undefined && !isManual(shot, 'shotSize')) patch.shotSize = inferSize(text)
    if (shot.cameraAngle === undefined && !isManual(shot, 'cameraAngle')) patch.cameraAngle = inferAngle(text)
    if (shot.cameraMovement === undefined && !isManual(shot, 'cameraMovement')) patch.cameraMovement = inferMovement(text)
    if (shot.beatId === undefined && !isManual(shot, 'beatId') && list.length) {
      patch.beatId = list[Math.min(list.length - 1, Math.floor((index * list.length) / shots.length))].beat_id
    }
    return { ...shot, ...patch }
  })
}

/** 記錄導演手動改過的欄位，之後預填與腳本重解析都不得覆蓋。 */
export function markManual(shot: DirectorShot, fields: readonly string[]): DirectorShot {
  return { ...shot, manualFields: [...new Set([...(shot.manualFields ?? []), ...fields])] }
}

/**
 * 腳本文字重新解析後與舊鏡頭依序合併：保留舊鏡的 id（素材條跟著走）、秒數、勾選、描述與手動欄位；
 * 非手動的鏡位參數依新文字重新預填；多出來的行補上新 id。
 */
export function mergeParsedShots(prev: readonly DirectorShot[], parsed: readonly DirectorShot[], beats?: BeatTable): DirectorShot[] {
  const used = new Set(prev.slice(0, parsed.length).map((s) => s.id))
  let seq = 0
  const freshId = () => {
    do { seq += 1 } while (used.has(`shot-${seq}`))
    used.add(`shot-${seq}`)
    return `shot-${seq}`
  }
  const merged = parsed.map((p, i) => {
    const old = prev[i]
    if (!old) return { ...p, id: freshId() }
    const keep: Partial<DirectorShot> = {}
    for (const f of GRAMMAR_FIELDS) if (isManual(old, f)) (keep as Record<string, unknown>)[f] = old[f]
    return { ...p, id: old.id, durationSec: old.durationSec, selected: old.selected, visual: old.visual, videoUrl: old.videoUrl, manualFields: old.manualFields, ...keep }
  })
  return prefillShotParams(merged, beats)
}

// ───────── 新增／刪除鏡頭 ─────────

/** 尾端新增一個空白鏡頭（不設鏡數上限）；id 與鏡號都取目前最大值＋1，不會撞號。 */
export function addShot(shots: readonly DirectorShot[]): DirectorShot[] {
  const maxNo = shots.reduce((m, s) => Math.max(m, s.shot_no), 0)
  const maxId = shots.reduce((m, s) => Math.max(m, Number(/^shot-(\d+)$/.exec(s.id)?.[1] ?? 0)), 0)
  const last = shots[shots.length - 1]
  const fresh: DirectorShot = { id: `shot-${Math.max(maxId, shots.length) + 1}`, shot_no: maxNo + 1, narration: '新鏡頭：請輸入畫面描述', visual: '', durationSec: last?.durationSec ?? 5, selected: true }
  return prefillShotParams([...shots, fresh])
}

/** 刪除單鏡並把鏡號重排成連續的 1..n（id 不變，素材條跟著鏡頭走）。 */
export function removeShot(shots: readonly DirectorShot[], id: string): DirectorShot[] {
  return shots.filter((s) => s.id !== id).map((s, i) => ({ ...s, shot_no: i + 1 }))
}
