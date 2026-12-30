/**
 * W4155 導演台 V5 黃金三角：獨立台詞→音訊 1/2/3、MiniMax-H3 逐鏡提示詞（防搶話、防白模材質污染、繼承上鏡尾幀）。
 * 全部是純函式。
 */
import { canAdd, type MediaItem } from './shotMedia.ts'
import { SCENE_GUARD, SCENE_WHITE_BG_GUARD } from './directorV10.ts'
import { asEmotion, emotionFace } from './directorV7.ts'
import { angleWord, moveWord } from './directorV8.ts'
import { SHOT_SIZES, type CameraAngle, type CameraMovement, type ShotSize } from './shotGrammar.ts'

export type RoleSlot = 1 | 2 | 3
export type DialogueLine = { roleSlot: RoleSlot; text: string; voice?: string; /** W4161：台詞情緒（平靜／開心…），預設平靜。 */ emotion?: string }
export type CastRef = { slot: number; name: string; urls: readonly string[]; traits?: string }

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
}

/** 依 MiniMax-H3 結構化格式把單鏡寫成提示詞，內建防搶話與防白模污染護欄。 */
export function formatH3ShotPrompt(input: H3ShotInput): string {
  const images = input.media.filter((it) => it.kind === 'image')
  const audios = input.media.filter((it) => it.kind === 'audio')
  const videos = input.media.filter((it) => it.kind === 'video')
  const pictureOf = (c: CastRef) => images.findIndex((it) => c.urls.includes(it.url)) + 1
  const lines: string[] = [`[Shot ${input.shotNo}] ${input.narration.trim()}`]
  const cam = input.camera
  const camParts = cam ? [cam.shotSize && SHOT_SIZES[cam.shotSize], cam.cameraAngle && angleWord(cam.cameraAngle), cam.cameraMovement && moveWord(cam.cameraMovement)].filter(Boolean) : []
  if (camParts.length) lines.push(`鏡位：${camParts.join('／')}`)
  images.forEach((it, i) => {
    // W4176：場景定稿空景（含光影標籤）＋防黏背景融合護欄
    if (it.origin === 'scene_auto') {
      lines.push(`<Picture ${i + 1}>：場景定稿空景（${it.label}）`)
      lines.push(`<Picture ${i + 1}> ${SCENE_GUARD}`)
      return
    }
    const c = input.cast.find((x) => x.urls.includes(it.url))
    lines.push(`<Picture ${i + 1}>：${c ? `${c.name} 鎖臉參考${c.traits ? `（${c.traits}）` : ''}` : '場景／道具參考'}`)
  })
  // W4195：有場景定稿圖時併入防白底護欄，讓「檢視生效 SKILL 提示詞」即時可見。
  if (images.some((it) => it.origin === 'scene_auto')) lines.push(SCENE_WHITE_BG_GUARD)
  for (const d of input.dialogues) {
    if (!d.text.trim()) continue
    const c = input.cast.find((x) => x.slot === d.roleSlot)
    const name = c?.name ?? `角色 ${d.roleSlot}`
    const pic = c ? pictureOf(c) : 0
    const look = [pic ? `<Picture ${pic}>` : '', c?.traits ? `外觀：${c.traits}` : ''].filter(Boolean).join('，')
    const pos = audios.findIndex((it) => it.dialogueSlot === d.roleSlot) + 1
    const who = `${name}${look ? `（${look}）` : ''}`
    lines.push(`${pos ? `<Audio ${pos}>：僅由` : '台詞：由'}${who}以「${asEmotion(d.emotion)}」情緒（${emotionFace(d.emotion)}）開口說「${d.text.trim()}」，其他角色保持閉口不搶話。`)
  }
  if (videos.length) {
    lines.push(input.followBlockout
      ? '構圖、機位與運鏡嚴格跟隨 <Video 1>，完全忽略灰模材質，外觀嚴格取自參考圖片，採電影寫實攝影。'
      : '僅參考 <Video 1> 的人物走位與鏡頭運鏡，完全忽略灰模材質，外觀嚴格取自參考圖片，採電影寫實攝影。')
  }
  if (input.inheritPrev) lines.push('首幀必須與上一鏡尾幀完全一致，人物位置、動作與光線自然接續。')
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
