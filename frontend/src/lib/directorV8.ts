/**
 * W4166 導演台 V8：鏡位下拉即時改寫畫面腳本前綴、生效 SKILL 提示詞、後端字串化的情緒與鏡位。純函式。
 */
import { asEmotion } from './directorV7.ts'
import { CAMERA_ANGLES, CAMERA_MOVEMENTS, SHOT_SIZES, type CameraAngle, type CameraMovement, type ShotSize } from './shotGrammar.ts'

export type CameraPick = { shotSize?: ShotSize; cameraAngle?: CameraAngle; cameraMovement?: CameraMovement }

const ANGLE_PREFIX: Record<CameraAngle, string> = { high: '俯拍', low: '仰拍', eye_level: '平視', dutch: '荷蘭角' }

/** H3 提示詞與後端欄位共用的鏡位中文（與 prompt 一致，後端保底併入時就不會重複）。 */
export const angleWord = (a: CameraAngle) => (CAMERA_ANGLES[a].endsWith('角') ? CAMERA_ANGLES[a] : `${CAMERA_ANGLES[a]}角`)
export const moveWord = (m: CameraMovement) => `${CAMERA_MOVEMENTS[m]}鏡`

// 只認鏡位詞組成的前綴（含生稿常見寫法），正文裡「小雨說：」這類冒號不會被當成前綴。
const PREFIX_WORDS = [...new Set([
  ...Object.values(SHOT_SIZES), '大特寫', '中近景', '遠景', '大遠景',
  ...Object.values(ANGLE_PREFIX), ...Object.values(CAMERA_ANGLES).map((a) => (a.endsWith('角') ? a : `${a}角`)), '平拍', '俯視', '仰視', '平視角', '低角度', '高角度',
  ...Object.values(CAMERA_MOVEMENTS), ...Object.values(CAMERA_MOVEMENTS).map((m) => `${m}鏡`), '跟拍', '跟', '推軌', '橫移',
])].sort((a, b) => b.length - a.length)
const esc = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
const WORD = `(?:${PREFIX_WORDS.map(esc).join('|')})`
const PREFIX_RE = new RegExp(`^\\s*${WORD}(?:\\s*[、，,／/]\\s*${WORD})*\\s*[：:]\\s*`)

/** 改鏡位下拉時同步畫面腳本開頭的鏡位前綴：替換舊前綴（不疊字）、正文原封不動；三項都沒選就拿掉前綴。 */
export function syncCameraPrefixToScript(narration: string, cam: CameraPick): string {
  const body = narration.replace(PREFIX_RE, '')
  const parts = [cam.shotSize && SHOT_SIZES[cam.shotSize], cam.cameraAngle && ANGLE_PREFIX[cam.cameraAngle], cam.cameraMovement && CAMERA_MOVEMENTS[cam.cameraMovement]].filter(Boolean)
  return parts.length ? `${parts.join('、')}：${body}` : body
}

export const NO_SUBTITLE_LINE = 'No subtitles, text overlays, or watermarks.'

/** 實際送進 /plan、/render 的提示詞：H3 逐鏡提示詞＋生稿回傳的 skill_prompt（第二行）＋無字幕護欄。 */
export function effectiveShotPrompt(h3: string, opts: { skillPrompt?: string; noSubtitles?: boolean }): string {
  const lines = h3.split('\n')
  const skill = opts.skillPrompt?.trim()
  if (skill && !h3.includes(skill)) lines.splice(1, 0, `SKILL: ${skill}`)
  if (opts.noSubtitles && !/no subtitles/i.test(h3)) lines.push(NO_SUBTITLE_LINE)
  return lines.join('\n')
}

/** 後端 ShotIn.emotions 是 list[str]：取有台詞的情緒、去重。 */
export function emotionLabels(lines: readonly { text: string; emotion?: string }[] | undefined): string[] {
  return [...new Set((lines ?? []).filter((l) => l.text.trim()).map((l) => asEmotion(l.emotion) as string))]
}

/** 生稿回傳的 skill_prompt：每鏡優先（shots[i].skill_prompt），否則用頂層共用；對到生稿後的鏡頭 id。 */
export function skillPromptsOf(raw: unknown, shots: readonly { id: string }[]): Record<string, string> {
  const r = raw && typeof raw === 'object' ? (raw as Record<string, unknown>) : {}
  const top = typeof r.skill_prompt === 'string' ? r.skill_prompt.trim() : ''
  const list = Array.isArray(r.shots) ? r.shots : []
  const out: Record<string, string> = {}
  shots.forEach((s, i) => {
    const own = list[i] && typeof list[i] === 'object' ? (list[i] as Record<string, unknown>).skill_prompt : undefined
    const v = typeof own === 'string' && own.trim() ? own.trim() : top
    if (v) out[s.id] = v
  })
  return out
}
