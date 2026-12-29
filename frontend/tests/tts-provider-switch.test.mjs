import assert from 'node:assert/strict'
import test from 'node:test'
import { normalizeTtsProvider, voicesForProvider } from '../src/lib/ttsProvider.ts'

const providers = [
  { id: 'edge', label: 'Edge 語音（快速免費）', voices: [{ id: 'a', label: 'A', gender: 'female', speaker: 'a' }] },
  { id: 'qwen3_local', label: 'Qwen3-TTS（本機 1.7B）', voices: [{ id: 'Vivian', label: 'Vivian', gender: 'female', speaker: 'Vivian' }] },
]

test('unknown or missing provider falls back to edge', () => {
  assert.equal(normalizeTtsProvider(undefined), 'edge')
  assert.equal(normalizeTtsProvider('cloud'), 'edge')
  assert.equal(normalizeTtsProvider('qwen3_local'), 'qwen3_local')
})

test('voice list follows the selected engine and falls back before providers load', () => {
  assert.equal(voicesForProvider(providers, 'qwen3_local', [])[0].id, 'Vivian')
  assert.equal(voicesForProvider(providers, 'edge', [])[0].id, 'a')
  assert.deepEqual(voicesForProvider([], 'qwen3_local', [{ id: 'z' }]), [{ id: 'z' }])
})

test('both locales label the engine dropdown', async () => {
  const { readFileSync } = await import('node:fs')
  for (const loc of ['zh', 'en']) {
    const text = readFileSync(new URL(`../src/i18n/locales/${loc}/shortVideoCreate.ts`, import.meta.url), 'utf8')
    for (const key of ['ttsProvider', 'ttsEdge', 'ttsQwen3']) assert.match(text, new RegExp(`${key}:`))
  }
})

import { pickVoiceForProvider, previewVoiceId } from '../src/lib/ttsProvider.ts'
import { readFileSync } from 'node:fs'

const edgeVoices = [
  { id: 'zh_female_cancan_uranus_bigtts', label: '灿灿', gender: 'female', speaker: 'zh_female_cancan_uranus_bigtts' },
  { id: 'zh_male_m191_uranus_bigtts', label: '云舟', gender: 'male', speaker: 'zh_male_m191_uranus_bigtts' },
]
const qwenVoices = [
  { id: 'Vivian', label: 'Vivian（知性女聲）', gender: 'female', speaker: 'Vivian' },
  { id: 'Serena', label: 'Serena（溫柔女聲）', gender: 'female', speaker: 'Serena' },
  { id: 'Uncle_Fu', label: 'Uncle_Fu（沉穩男聲）', gender: 'male', speaker: 'Uncle_Fu' },
]

test('switching engine keeps a still-valid voice, otherwise picks a same-gender native voice', () => {
  assert.equal(pickVoiceForProvider(qwenVoices, 'zh_female_cancan_uranus_bigtts', edgeVoices), 'Vivian')
  assert.equal(pickVoiceForProvider(qwenVoices, 'zh_male_m191_uranus_bigtts', edgeVoices), 'Uncle_Fu')
  assert.equal(pickVoiceForProvider(qwenVoices, 'Serena', edgeVoices), 'Serena')
  assert.equal(pickVoiceForProvider(edgeVoices, 'Uncle_Fu', qwenVoices), 'zh_male_m191_uranus_bigtts')
  assert.equal(pickVoiceForProvider(qwenVoices, 'unknown-id', edgeVoices), 'Vivian')
  assert.equal(pickVoiceForProvider([], 'x', []), 'x')
})

test('preview id carries the provider prefix only for local Qwen3', () => {
  assert.equal(previewVoiceId('qwen3_local', 'Vivian'), 'qwen3_local:Vivian')
  assert.equal(previewVoiceId('edge', 'zh_female_cancan_uranus_bigtts'), 'zh_female_cancan_uranus_bigtts')
})

test('StyleConfigPage loads providers, saves tts_provider with voice_id and previews through the prefix', () => {
  const src = readFileSync(new URL('../src/pages/studio/StyleConfigPage.tsx', import.meta.url), 'utf8')
  assert.match(src, /api\.voiceProviders\(\)/)
  assert.match(src, /voice_id: voiceId,\s*\n\s*tts_provider: ttsProvider,/)
  assert.match(src, /api\.previewVoice\(previewVoiceId\(ttsProvider, vid\)\)/)
  assert.match(src, /switchProvider\(normalizeTtsProvider\(e\.target\.value\)\)/)
  assert.doesNotMatch(src, /api\.previewVoice\(vid\)/)
})
