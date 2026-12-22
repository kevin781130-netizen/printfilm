import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'

// FP180-A3 接線測試：LongstoryAndGatePanel「配音／字幕」頁籤的聲音預覽
// 必須連到既有後端試聽端點（api.previewVoice → POST /api/voices/preview，非計費），
// 且不得為自訂情感音色送出無契約的 voice_id；既有 GPU 閘門輪詢不得被弱化。

const panelSource = readFileSync(
  new URL('../src/features/printfilm-studio/canvas/LongstoryAndGatePanel.tsx', import.meta.url),
  'utf8',
)
const apiSource = readFileSync(new URL('../src/api.ts', import.meta.url), 'utf8')

test('聲音預覽已接真實後端：TtsAsrPanel 呼叫 api.previewVoice（既有端點 POST /api/voices/preview）', () => {
  assert.match(panelSource, /api\.previewVoice\(voiceId\)/)
  // 既有契約不變：端點路徑與回傳 {url, voice_id}
  assert.match(apiSource, /previewVoice\(voiceId: string\)/)
  assert.match(apiSource, /'\/api\/voices\/preview'/)
})

test('試聽結果以 <audio> 播放；請求失敗以警示文字降級，不中斷導演台', () => {
  assert.match(panelSource, /<audio[^>]*src=\{previewUrl\}/)
  assert.match(panelSource, /role="alert"/)
  assert.match(panelSource, /試聽失敗/)
})

test('自訂情感音色無後端 voice_id 契約：不得送出試聽請求（guard）', () => {
  assert.match(panelSource, /if \(!voice \|\| voice\.customEmotion\) return/)
  assert.match(panelSource, /Boolean\(voice\.customEmotion\)/)
})

test('既有 GPU 閘門唯讀輪詢未被弱化（端點與輪詢間隔保持）', () => {
  assert.match(panelSource, /\/api\/printfilm-studio\/gpu-gate\/status/)
  assert.match(panelSource, /GPU_GATE_POLL_MS = 15000/)
})
