/**
 * W4161 導演台 V7：純聲線（頂部角色卡）與台詞情緒（每鏡）分家；鏡位＋情緒送出片的 422 降級。純函式。
 */
import type { DirectorPlanRequest } from './directorWorkflow.ts'

/** 純聲線：值直接用中文標籤（後端 _TTS_VOICE_ALIASES 對應到 Qwen3-TTS 音色）。 */
export const CAST_VOICES = [
  { id: '知性女聲', label: '知性女聲' },
  { id: '沉穩男聲', label: '沉穩男聲' },
  { id: '溫柔女聲', label: '溫柔女聲' },
  { id: '北京男聲', label: '北京男聲' },
  { id: '四川男聲', label: '四川男聲' },
] as const
const DEFAULT_BY_SLOT = ['知性女聲', '沉穩男聲', '溫柔女聲']

/** 角色鎖定聲線：不在純聲線清單內（含舊的冷靜旁白等）一律退回該角色預設。 */
export function castVoice(voice: string | undefined, slot: number): string {
  return CAST_VOICES.some((v) => v.id === voice) ? (voice as string) : DEFAULT_BY_SLOT[slot - 1] ?? DEFAULT_BY_SLOT[0]
}

export const EMOTIONS = [
  { label: '平靜', face: '神情平穩、呼吸自然' },
  { label: '開心', face: '嘴角上揚、眼神明亮' },
  { label: '生氣', face: '眉頭緊皺、咬字用力' },
  { label: '悲傷', face: '眼眶泛紅、語速放慢' },
  { label: '緊張低語', face: '壓低音量、眼神閃躲' },
  { label: '驚訝', face: '雙眼睜大、身體微微後仰' },
] as const
export type Emotion = (typeof EMOTIONS)[number]['label']

export function asEmotion(v: unknown): Emotion {
  return (EMOTIONS.find((e) => e.label === v)?.label ?? '平靜') as Emotion
}
export const emotionFace = (e: unknown) => EMOTIONS.find((x) => x.label === asEmotion(e))!.face

const V7_SHOT_FIELDS = ['shot_size', 'camera_angle', 'camera_move', 'emotions'] as const

/** 舊後端 ShotIn 不收鏡位／情緒欄位（extra=forbid → 422）：拿掉這四欄重試，prompt／seed／loras 保留。 */
export function withoutV7Fields<T extends Pick<DirectorPlanRequest, 'shots'>>(req: T): T {
  return { ...req, shots: req.shots.map((s) => { const c: Record<string, unknown> = { ...s }; for (const k of V7_SHOT_FIELDS) delete c[k]; return c as typeof s }) }
}
