import type { TtsProviderId, TtsProviderOption, VoicePreset } from '../api'

/** 后端 tts_provider 缺省或未知值一律回到 edge（向后相容）。 */
export function normalizeTtsProvider(value: unknown): TtsProviderId {
  return value === 'qwen3_local' ? 'qwen3_local' : 'edge'
}

/** 当前引擎可选的音色；引擎清单未载入时退回通用音色列表。 */
export function voicesForProvider(providers: TtsProviderOption[], id: TtsProviderId, fallback: VoicePreset[]): VoicePreset[] {
  return providers.find(item => item.id === id)?.voices ?? fallback
}
