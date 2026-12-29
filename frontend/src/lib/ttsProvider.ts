import type { TtsProviderId, TtsProviderOption, VoicePreset } from '../api'

/** 后端 tts_provider 缺省或未知值一律回到 edge（向后相容）。 */
export function normalizeTtsProvider(value: unknown): TtsProviderId {
  return value === 'qwen3_local' ? 'qwen3_local' : 'edge'
}

/** 当前引擎可选的音色；引擎清单未载入时退回通用音色列表。 */
export function voicesForProvider(providers: TtsProviderOption[], id: TtsProviderId, fallback: VoicePreset[]): VoicePreset[] {
  return providers.find(item => item.id === id)?.voices ?? fallback
}

/** 试听 / 保存时送给后端的音色：本机 Qwen3 必须带 provider 前缀，Edge 维持原样。 */
export function previewVoiceId(provider: TtsProviderId, key: string): string {
  return provider === 'qwen3_local' ? `qwen3_local:${key}` : key
}

/**
 * 切换引擎后要选的音色：目标引擎清单里已有就沿用；否则挑性别相同的第一个原生音色，再不行取第一个。
 * 不会回传目标引擎不认得的 id，避免后端回 400。
 */
export function pickVoiceForProvider(target: VoicePreset[], currentKey: string, currentVoices: VoicePreset[]): string {
  const key = (v: VoicePreset) => v.speaker || v.id
  if (!target.length) return currentKey
  if (target.some(v => key(v) === currentKey)) return currentKey
  const gender = currentVoices.find(v => key(v) === currentKey || v.id === currentKey)?.gender
  const same = gender ? target.find(v => v.gender === gender) : undefined
  return key(same ?? target[0])
}
