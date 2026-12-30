/**
 * W4191：角色聲線清單跟著「模型自選設定」選的 TTS 引擎走。純函式。
 * 後端 GET /api/director-workflow/tts-voices?engine=… 回 { engine, voices: [{ id, label }] }；
 * 有後端回應就完全採用後端清單，後端沒有或離線時用下面的內建表。
 */
import type { CastSlot } from './castSlots.ts'

export type Voice = { id: string; label: string }

const QWEN: Voice[] = [
  { id: '知性女聲', label: '知性女聲' },
  { id: '沉穩男聲', label: '沉穩男聲' },
  { id: '溫柔女聲', label: '溫柔女聲' },
  { id: '北京男聲', label: '北京男聲' },
  { id: '四川男聲', label: '四川男聲' },
]

export const FALLBACK_VOICES: Record<string, Voice[]> = {
  'qwen3-tts': QWEN,
  // IndexTTS-2 走後端同一組中文聲線別名。
  indextts2: QWEN,
  'edge-tts': [
    { id: 'zh-TW-HsiaoChenNeural', label: '曉臻・台灣女聲（Edge）' },
    { id: 'zh-TW-YunJheNeural', label: '雲哲・台灣男聲（Edge）' },
    { id: 'zh-TW-HsiaoYuNeural', label: '曉雨・台灣女聲（Edge）' },
    { id: 'zh-CN-XiaoxiaoNeural', label: '曉曉・普通話女聲（Edge）' },
    { id: 'zh-CN-YunxiNeural', label: '雲希・普通話男聲（Edge）' },
  ],
}

const DEFAULT_BY_SLOT = ['知性女聲', '沉穩男聲', '溫柔女聲']

/** 引擎 id 正規化：底線換連字號、轉小寫；空值當 Qwen3。 */
export function engineKey(engine: string | null | undefined): string {
  const k = (engine ?? '').trim().toLowerCase().replace(/_/g, '-')
  return k || 'qwen3-tts'
}

export function voicesForEngine(engine: string | null | undefined): Voice[] {
  return FALLBACK_VOICES[engineKey(engine)] ?? FALLBACK_VOICES['qwen3-tts']
}

/** 後端回應 → 聲線清單；格式不對或空清單回 null（呼叫端改用內建表）。 */
export function parseVoiceList(raw: unknown): Voice[] | null {
  const list = (raw as { voices?: unknown })?.voices
  if (!Array.isArray(list)) return null
  const out = list.flatMap((v) => {
    const id = (v as { id?: unknown })?.id
    if (typeof id !== 'string' || !id.trim()) return []
    const label = (v as { label?: unknown }).label
    return [{ id, label: typeof label === 'string' && label.trim() ? label : id }]
  })
  return out.length ? out : null
}

/** W4285：後端回應 → TTS 是否已啟動；available:false→false，缺欄位（舊後端）或 true→true。 */
export function parseTtsAvailable(raw: unknown): boolean {
  return (raw as { available?: unknown })?.available === false ? false : true
}

/** 角色實際使用的聲線：在清單內照用；否則退該角色預設（若在清單內），再不行用清單第一項。 */
export function resolveVoice(voice: string | undefined, voices: readonly Voice[], slot: number): string {
  if (voice && voices.some((v) => v.id === voice)) return voice
  const def = DEFAULT_BY_SLOT[slot - 1] ?? DEFAULT_BY_SLOT[0]
  if (voices.some((v) => v.id === def)) return def
  return voices[0]?.id ?? def
}

export function voiceLabel(id: string, voices: readonly Voice[]): string {
  return voices.find((v) => v.id === id)?.label ?? id
}

/** 換引擎後：聲線不在新清單的角色換成新清單第一項並解除鎖定；其他角色不動。沒變就回原陣列。 */
export function reconcileCastVoices(cast: CastSlot[], voices: readonly Voice[]): { cast: CastSlot[]; changed: string[] } {
  if (!voices.length) return { cast, changed: [] }
  const changed: string[] = []
  const next = cast.map((c) => {
    if (!c.voice || voices.some((v) => v.id === c.voice)) return c
    changed.push(c.name)
    return { ...c, voice: voices[0].id, voiceLocked: false }
  })
  return changed.length ? { cast: next, changed } : { cast, changed }
}
