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
