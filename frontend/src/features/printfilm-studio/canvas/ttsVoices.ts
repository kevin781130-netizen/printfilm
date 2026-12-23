/**
 * FE-FU1 單一音色來源（兩面板共用）。
 *
 * TODO（後端優先，尚未接線）：後端已提供
 *   - GET /voices（backend/app/api/projects.py、backend/app/api/drama/generation.py）
 *   - getGenerationConfig()（backend/app/api/tools.py，含 audio_models）
 * 將此清單改為由上述端點載入（失敗時回退到本常數），並以 config 的 label 顯示。
 * 完成前保留明確清單以防止 UI 空白；標籤不得含品牌名（IndexTTS 等）。
 */
export interface TtsVoiceOption {
  id: string
  label: string
}

export const TTS_VOICES: readonly TtsVoiceOption[] = [
  { id: 'narrator_calm', label: '冷靜旁白' },
  { id: 'warm_storyteller', label: '溫暖說書' },
  { id: 'teacher_clear', label: '清晰教師' },
]

export const TTS_VOICE_IDS: readonly string[] = TTS_VOICES.map((option) => option.id)

/** 僅後端三值通過；舊前端值（preset-*／custom-emotion）與未知值 → null。 */
export function normalizeTtsVoice(voice: string): string | null {
  return TTS_VOICE_IDS.includes(voice) ? voice : null
}

/** 試圖從後端載入音色清單；失敗時回退到本常數（僅供開發/構建階段使用，
 * 實際請求由後端代理在運行時處理）。 */
export function getVoicesFromBackend(): readonly TtsVoiceOption[] {
  // TODO: 實際プロダクション環境中此處應呼叫 GET /voices 或 getGenerationConfig()
  // 失敗時回退到 TTS_VOICES 常數
  return TTS_VOICES
}