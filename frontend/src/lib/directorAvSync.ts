// W4377：導演台音畫連貫修正（純函式）——
// ② 分鏡標題不進送引擎的提示詞；③ 每鏡只送有出場角色的鎖臉圖、有指派場景必帶場景圖；
// ④ 鏡長預設＝台詞長度＋1.5 秒（5–15 秒），不覆寫使用者手動值。
import type { MediaItem } from './shotMedia.ts'
import { placeSceneMedia, type SceneSlot, type ShotScene } from './directorV10.ts'

const TITLE_PREFIX = /^([^：:，,。/\s]{1,12})[：:]\s*/u
// 有人物但沒點名時（例「一位女人走進店裡」）沿用舊行為送全部角色，避免臉失鎖
const PERSON_HINT = /角色|主角|人物|少[女年]|男[人孩子]|女[人孩子]|老[人婦翁太先]|[他她]|店員|顧客|客人|兩人|雙人/u

/** 去掉開頭的分鏡標題（「細銀戒指：…」）；開頭若是角色名（像台詞標記「阿明：」）則保留。 */
export function stripShotTitle(narration: string, castNames: readonly string[]): string {
  const m = narration.match(TITLE_PREFIX)
  if (!m || castNames.includes(m[1])) return narration
  const rest = narration.slice(m[0].length)
  return rest.trim() ? rest : narration
}

export type CastPresence = { slot: number; name: string; urls: readonly string[] }
type ShotText = { narration: string; visual?: string }

/** 這鏡有出場的角色槽：有台詞的角色＋提示詞點名的角色；有人物但沒點名→全部；純物件鏡→無。 */
export function presentCastSlots(shot: ShotText, cast: readonly CastPresence[], dialogues: readonly { roleSlot: number; text: string }[]): number[] {
  const text = `${shot.narration} ${shot.visual ?? ''}`
  const slots = new Set<number>()
  for (const d of dialogues) if (d.text.trim()) slots.add(d.roleSlot)
  for (const c of cast) if (c.name && text.includes(c.name)) slots.add(c.slot)
  if (!slots.size && PERSON_HINT.test(text)) cast.forEach((c) => slots.add(c.slot))
  return cast.map((c) => c.slot).filter((s) => slots.has(s))
}

/** 送出前的單鏡素材：移除沒出場角色的自動鎖臉圖；有指派場景時確保場景圖在（手動素材原封不動）。 */
export function mediaForSend(items: readonly MediaItem[], shot: ShotText, ctx: {
  cast: readonly CastPresence[]; dialogues: readonly { roleSlot: number; text: string }[]; scenes: readonly SceneSlot[]; shotScene: ShotScene | undefined
}): MediaItem[] {
  const present = new Set(presentCastSlots(shot, ctx.cast, ctx.dialogues))
  const keepUrls = new Set(ctx.cast.filter((c) => present.has(c.slot)).flatMap((c) => c.urls))
  const kept = items.filter((it) => it.origin !== 'character_auto' || keepUrls.has(it.url))
  if (!ctx.shotScene?.slot) return kept
  return placeSceneMedia(kept, ctx.scenes, ctx.shotScene).items
}

export const SHOT_MIN_S = 5
export const SHOT_MAX_S = 15
export const DIALOGUE_PAD_S = 1.5

export function defaultShotSeconds(dialogueSeconds: number): number {
  const raw = Math.ceil(Math.max(0, dialogueSeconds) + DIALOGUE_PAD_S)
  return Math.min(SHOT_MAX_S, Math.max(SHOT_MIN_S, raw))
}

/** PCM WAV 長度（秒）；讀不到標頭回 null。 */
export function wavSeconds(buf: ArrayBuffer): number | null {
  if (buf.byteLength < 44) return null
  const v = new DataView(buf)
  const tag = (o: number) => String.fromCharCode(v.getUint8(o), v.getUint8(o + 1), v.getUint8(o + 2), v.getUint8(o + 3))
  if (tag(0) !== 'RIFF' || tag(8) !== 'WAVE') return null
  let byteRate = 0
  for (let o = 12; o + 8 <= buf.byteLength;) {
    const id = tag(o), size = v.getUint32(o + 4, true)
    if (id === 'fmt ') byteRate = v.getUint32(o + 16, true)
    if (id === 'data') return byteRate ? Math.round((size / byteRate) * 1000) / 1000 : null
    o += 8 + size + (size % 2)
  }
  return null
}

/** 依各鏡台詞總長套預設鏡長；manual 內的鏡（使用者改過秒數）一律不動。 */
export function applyDialogueDurations<T extends { id: string; durationSec: number }>(shots: readonly T[], dialogueSecondsById: Readonly<Record<string, number>>, manual: ReadonlySet<string>): T[] {
  return shots.map((s) => {
    const sec = dialogueSecondsById[s.id]
    if (sec === undefined || manual.has(s.id)) return s
    const next = defaultShotSeconds(sec)
    return next === s.durationSec ? s : { ...s, durationSec: next }
  })
}
