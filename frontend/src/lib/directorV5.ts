/**
 * W4155 導演台 V5 黃金三角：獨立台詞→音訊 1/2/3、MiniMax-H3 逐鏡提示詞（防搶話、防白模材質污染、繼承上鏡尾幀）。
 * 全部是純函式。
 */
import { stripShotTitle } from './directorAvSync.ts'
import { canAdd, type MediaItem } from './shotMedia.ts'
import { SCENE_GUARD, SCENE_WHITE_BG_GUARD } from './directorV10.ts'
import { asEmotion, type Emotion } from './directorV7.ts'
import { syncCameraPrefixToScript } from './directorV8.ts'
import { type CameraAngle, type CameraMovement, type ShotSize } from './shotGrammar.ts'

export type RoleSlot = 1 | 2 | 3
export type DialogueLine = { roleSlot: RoleSlot; text: string; voice?: string; /** W4161：台詞情緒（平靜／開心…），預設平靜。 */ emotion?: string }
export type CastRef = { slot: number; name: string; urls: readonly string[]; traits?: string }

const SHOT_DIRECTION: Record<ShotSize, string> = { close_up: 'close-up', medium_close: 'medium close-up', medium: 'medium shot', wide: 'wide shot' }
const ANGLE_DIRECTION: Record<CameraAngle, string> = { high: 'high angle', low: 'low angle', eye_level: 'eye level', dutch: 'Dutch angle' }
const MOVE_DIRECTION: Record<CameraMovement, string> = { static: 'locked-off', push_in: 'push in', pull_out: 'pull back', pan: 'pan', track: 'tracking shot' }
const DELIVERY: Record<Emotion, string> = {
  平靜: 'calm', 開心: 'cheerful', 生氣: 'angry', 悲傷: 'sad', 緊張低語: 'tense whisper', 驚訝: 'surprised',
}

const audioOrder = (it: MediaItem) => it.dialogueSlot ?? 9

/** 把台詞音訊放進音訊列：同角色覆蓋，依角色 1/2/3 排在音訊前段；超出上限回 ok=false。 */
export function placeDialogueAudio(items: readonly MediaItem[], item: MediaItem): { ok: boolean; items: MediaItem[]; reason?: string } {
  const others = items.filter((it) => !(it.kind === 'audio' && it.dialogueSlot === item.dialogueSlot))
  const gate = canAdd(others, 'audio')
  if (!gate.ok) return { ok: false, items: [...items], reason: gate.reason }
  const audio = [...others.filter((it) => it.kind === 'audio'), item].sort((a, b) => audioOrder(a) - audioOrder(b))
  return { ok: true, items: [...others.filter((it) => it.kind !== 'audio'), ...audio] }
}

/** 音訊格徽章：實際送出位置＋說話角色，例如「音訊1·角色1」。 */
export function dialogueBadge(items: readonly MediaItem[], item: MediaItem): string | null {
  if (!item.dialogueSlot) return null
  const pos = items.filter((it) => it.kind === 'audio').findIndex((it) => it.id === item.id) + 1
  return `音訊${pos}·角色${item.dialogueSlot}`
}

export type H3ShotInput = {
  shotNo: number
  narration: string
  media: readonly MediaItem[]
  cast: readonly CastRef[]
  dialogues: readonly DialogueLine[]
  inheritPrev?: boolean
  /** W4157：鏡頭大小／機位角度／運鏡（不含節拍）。 */
  camera?: { shotSize?: ShotSize; cameraAngle?: CameraAngle; cameraMovement?: CameraMovement }
  /** W4173：鏡位跟隨影片 1（白模）時，改強調構圖、機位、運鏡嚴格跟隨 <Video 1>。 */
  followBlockout?: boolean
  /** W4453：場景槽光影句（英文，見 directorV10.sceneDirection）；沒綁場景為 null／省略。 */
  sceneDirection?: string | null
}

/** 依 MiniMax-H3 結構化格式把單鏡寫成提示詞，內建防搶話與防白模污染護欄。 */
export function formatH3ShotPrompt(input: H3ShotInput): string {
  const images = input.media.filter((it) => it.kind === 'image')
  const audios = input.media.filter((it) => it.kind === 'audio')
  const videos = input.media.filter((it) => it.kind === 'video')
  const pictureOf = (c: CastRef) => images.findIndex((it) => c.urls.includes(it.url)) + 1
  // W4377：分鏡標題（「她已經知道：」）不進送引擎的提示詞，避免被畫成燒入字幕。
  const lines: string[] = [`[Shot ${input.shotNo}] ${stripShotTitle(syncCameraPrefixToScript(input.narration, {}).trim(), input.cast.map((c) => c.name))}`]
  const cam = input.camera
  const camParts = cam ? [cam.shotSize && SHOT_DIRECTION[cam.shotSize], cam.cameraAngle && ANGLE_DIRECTION[cam.cameraAngle], cam.cameraMovement && MOVE_DIRECTION[cam.cameraMovement]].filter(Boolean) : []
  if (camParts.length) lines.push(`Camera: ${camParts.join(', ')}.`)
  if (input.sceneDirection) lines.push(input.sceneDirection)
  images.forEach((it, i) => {
    // W4176：場景定稿空景（含光影標籤）＋防黏背景融合護欄
    if (it.origin === 'scene_auto') {
      lines.push(`<Picture ${i + 1}>: locked environment reference.`)
      lines.push(`<Picture ${i + 1}> ${SCENE_GUARD}`)
      return
    }
    const c = input.cast.find((x) => x.urls.includes(it.url))
    lines.push(`<Picture ${i + 1}>: ${c ? `identity reference for character ${c.slot}` : 'environment or prop reference'}.`)
  })
  // W4195：有場景定稿圖時併入防白底護欄，讓「檢視生效 SKILL 提示詞」即時可見。
  if (images.some((it) => it.origin === 'scene_auto')) lines.push(SCENE_WHITE_BG_GUARD)
  for (const d of input.dialogues) {
    if (!d.text.trim()) continue
    const c = input.cast.find((x) => x.slot === d.roleSlot)
    const pic = c ? pictureOf(c) : 0
    const pos = audios.findIndex((it) => it.dialogueSlot === d.roleSlot) + 1
    if (!pos) continue
    const actor = pic ? `character ${d.roleSlot} in <Picture ${pic}>` : `character ${d.roleSlot}`
    lines.push(`Lip sync: ${actor} to <Audio ${pos}> only. Delivery: ${DELIVERY[asEmotion(d.emotion)]}. Keep all other mouths closed.`)
  }
  if (videos.length) {
    lines.push(input.followBlockout
      ? 'Match framing, camera angle, and movement to <Video 1>. Ignore blockout materials; use image references for cinematic realism.'
      : 'Use <Video 1> for blocking and camera movement only. Ignore blockout materials; use image references for cinematic realism.')
  }
  if (input.inheritPrev) lines.push('Match the previous final frame; continue character positions, movement, and lighting.')
  return lines.join('\n')
}

/** 本機占位音檔（靜音 16-bit PCM WAV），後端台詞合成不可用時讓 UI 不卡。 */
export function placeholderWav(seconds = 0.5, rate = 8000): Uint8Array<ArrayBuffer> {
  const samples = Math.max(1, Math.round(seconds * rate))
  const buf = new Uint8Array(44 + samples * 2)
  const v = new DataView(buf.buffer)
  const str = (o: number, s: string) => { for (let i = 0; i < s.length; i++) buf[o + i] = s.charCodeAt(i) }
  str(0, 'RIFF'); v.setUint32(4, buf.length - 8, true); str(8, 'WAVE'); str(12, 'fmt ')
  v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true); v.setUint32(24, rate, true)
  v.setUint32(28, rate * 2, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true); str(36, 'data'); v.setUint32(40, samples * 2, true)
  return buf
}
