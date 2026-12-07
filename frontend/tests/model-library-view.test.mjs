import test from 'node:test'
import assert from 'node:assert/strict'
import { filterModelLibraryModels, modelMatchesCategory } from '../src/features/printfilm-studio/modelLibraryView.ts'

const model = (id, capabilities, extra = {}) => ({
  id, name: id.toUpperCase(), version: 'v1', family: 'test', architecture: 'test.arch',
  capabilities, status: 'ADAPTER_REQUIRED', discovery_status: 'DISCOVERED', adapter_status: 'ADAPTER_REQUIRED',
  adapter_id: null, runtime_compatibility: 'NOT_VERIFIED', selectable: false,
  selection_blocker: 'RUNTIME_NOT_VERIFIED', components: [{ id: 'detail-lora', kind: 'lora', required: false,
    depends_on: ['weights'], status: 'PRESENT', size_bytes: 10, sha256: null }], errors: [], ...extra,
})

const models = [
  model('wan-video', ['video']),
  model('qwen-image', ['image', 'vision']),
  model('local-llm', ['llm', 'text']),
  model('audio-gen', ['audio']),
  model('scene-3d', ['3d']),
]

test('模型中心分類涵蓋 image/vision、video、audio、llm/text 與 3D', () => {
  assert.deepEqual(filterModelLibraryModels(models, 'image', '').map(item => item.id), ['qwen-image'])
  assert.deepEqual(filterModelLibraryModels(models, 'video', '').map(item => item.id), ['wan-video'])
  assert.deepEqual(filterModelLibraryModels(models, 'audio', '').map(item => item.id), ['audio-gen'])
  assert.deepEqual(filterModelLibraryModels(models, 'llm', '').map(item => item.id), ['local-llm'])
  assert.deepEqual(filterModelLibraryModels(models, '3d', '').map(item => item.id), ['scene-3d'])
})

test('搜尋可匹配模型 ID、架構、版本及 LoRA 元件 ID', () => {
  assert.equal(filterModelLibraryModels(models, 'all', 'WAN').length, 1)
  assert.equal(filterModelLibraryModels(models, 'all', 'test.arch').length, 5)
  assert.equal(filterModelLibraryModels(models, 'all', 'detail-lora').length, 5)
  assert.equal(filterModelLibraryModels(models, 'video', 'image').length, 0)
})

test('模型分類只代表宣告能力，不會把未驗證模型標成可推論', () => {
  const video = models[0]
  assert.equal(modelMatchesCategory(video, 'video'), true)
  assert.equal(video.selectable, false)
  assert.equal(video.runtime_compatibility, 'NOT_VERIFIED')
})
