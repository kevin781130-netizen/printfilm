import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'

// FP180-FE4 試聽接線測試：LongstoryAndGatePanel「配音／字幕」頁籤的聲音預覽
// 經 toolsApi audio 真生成（runStudioTool(previewAudioPayload(voiceId, lyrics))；
// 計費行為由後端處理），不再走 A3 的非計費 api.previewVoice；
// 試聽結果以 <audio> 播放，失敗以警示文字降級；既有 GPU 閘門輪詢不得被弱化。

const panelSource = readFileSync(
  new URL('../src/features/printfilm-studio/canvas/LongstoryAndGatePanel.tsx', import.meta.url),
  'utf8',
)
const toolsSource = readFileSync(new URL('../src/api/tools.ts', import.meta.url), 'utf8')

test('聲音預覽經 toolsApi audio 真生成：runStudioTool(previewAudioPayload(voiceId, lyrics))', () => {
  assert.match(panelSource, /runStudioTool\(previewAudioPayload\(voiceId, lyrics\)\)/)
  // payload 契約：toolId 為 'audio'，voiceId 直接作為 voice 送出
  assert.match(panelSource, /export function previewAudioPayload\(voiceId: string, text: string\)/)
  assert.match(panelSource, /return \{ toolId: 'audio', prompt: text\.trim\(\), voice: voiceId \}/)
  assert.match(toolsSource, /export async function runStudioTool\(payload: ToolRunPayload\)/)
  // FE-4 取代 A3：面板不再呼叫非計費端點
  assert.doesNotMatch(panelSource, /api\.previewVoice\(voiceId\)/)
})

test('試聽結果以 <audio> 播放；請求失敗以警示文字降級，不中斷導演台', () => {
  assert.match(panelSource, /<audio[^>]*src=\{previewUrl\}/)
  assert.match(panelSource, /role="alert"/)
  assert.match(panelSource, /配音試聽產生失敗/)
})

test('音色 fail-closed：previewAudioPayload 僅接受後端 VOICES 清單，不再有 customEmotion 第三參數', () => {
  assert.match(panelSource, /if \(!backendIds\.includes\(voiceId\)\)/)
  assert.match(panelSource, /不支持的音色/)
  assert.doesNotMatch(panelSource, /previewAudioPayload\([^)]*customEmotion/)
  // 飛行中守衛：序號指紋，過期請求結果不得覆蓋目前狀態
  assert.match(panelSource, /mySeq !== seqRef\.current/)
})

test('既有 GPU 閘門唯讀輪詢未被弱化（端點與輪詢間隔保持）', () => {
  assert.match(panelSource, /\/api\/printfilm-studio\/gpu-gate\/status/)
  assert.match(panelSource, /GPU_GATE_POLL_MS = 15000/)
})
