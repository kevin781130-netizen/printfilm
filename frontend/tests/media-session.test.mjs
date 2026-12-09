import test from 'node:test'
import assert from 'node:assert/strict'
import { isPrivateMediaUrl, mediaFetchCredentials, mediaCrossOrigin } from '../src/lib/mediaUrl.ts'

const PRIVATE = '/static/generated/p7/studio_' + 'a'.repeat(32) + '.png'

test('私有素材 URL 识别（含绝对地址与查询串），公开素材不受影响', () => {
  assert.equal(isPrivateMediaUrl(PRIVATE), true)
  assert.equal(isPrivateMediaUrl('http://localhost:8000' + PRIVATE + '?v=1'), true)
  assert.equal(isPrivateMediaUrl('/static/generated/p7/shot_1.png'), false)
  assert.equal(isPrivateMediaUrl('/static/generated/p7/studio_short.png'), false)
  assert.equal(isPrivateMediaUrl(null), false)
})

test('私有素材读取携带 Cookie，公开素材保持匿名', () => {
  assert.equal(mediaFetchCredentials(PRIVATE), 'include')
  assert.equal(mediaFetchCredentials('/static/generated/p7/shot_1.png'), 'omit')
  assert.equal(mediaCrossOrigin(PRIVATE), 'use-credentials')
  assert.equal(mediaCrossOrigin('/static/x.png'), 'anonymous')
})
