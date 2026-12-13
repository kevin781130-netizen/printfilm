import test from 'node:test'
import assert from 'node:assert/strict'
import JSZip from 'jszip'
import { fetchMediaBlob, videoDownloadExtension, downloadSingleVideo, zipVideosClient, triggerBlobDownload } from '../src/lib/clientDownload.ts'

test('gallery downloads bypass cached previews while preserving media credentials', async t => {
  const request = t.mock.method(globalThis, 'fetch', async () => new Response('media'))
  for (const [path, credentials] of [['shot.png', 'omit'], ['studio_' + 'a'.repeat(32) + '.mp4', 'include']]) {
    const url = 'http://127.0.0.1:8000/static/generated/p0/' + path
    assert.equal(await (await fetchMediaBlob(url)).text(), 'media')
    assert.deepEqual(request.mock.calls.at(-1).arguments, [url, { mode: 'cors', credentials, cache: 'no-store' }])
  }
})

/** 伪造 fetch（回应的 Content-Type 即 Blob.type）与最小 DOM，记录触发下载时的文件名 */
function withDownloadEnv(responses, fn) {
  const saved = { fetch: globalThis.fetch, document: globalThis.document, create: URL.createObjectURL, revoke: URL.revokeObjectURL }
  const downloads = []
  globalThis.fetch = async (url) => {
    const item = responses[url]
    if (item.nodeZipBytes) {
      // Node 版 JSZip 不接受 Node 的 Blob（浏览器可以）：打包用例改回带 type 的字节，MIME 语义不变
      return { ok: true, status: 200, blob: async () => Object.assign(new TextEncoder().encode(item.body), { type: item.type }) }
    }
    return new Response(item.body, { status: 200, headers: { 'Content-Type': item.type } })
  }
  globalThis.document = {
    createElement: () => ({ href: '', download: '', click() { downloads.push({ name: this.download, href: this.href }) }, remove() {} }),
    body: { appendChild() {} },
  }
  URL.createObjectURL = () => 'blob:test'
  URL.revokeObjectURL = () => {}
  return Promise.resolve(fn(downloads)).finally(() => {
    globalThis.fetch = saved.fetch
    globalThis.document = saved.document
    URL.createObjectURL = saved.create
    URL.revokeObjectURL = saved.revoke
  })
}

test('video/webm 的 Blob 下载扩展名为 webm（含 codecs 参数）', () => {
  assert.equal(videoDownloadExtension(new Blob(['x'], { type: 'video/webm' })), 'webm')
  assert.equal(videoDownloadExtension(new Blob(['x'], { type: 'video/webm; codecs="vp8, opus"' })), 'webm')
})

test('video/mp4 的 Blob 下载扩展名为 mp4', () => {
  assert.equal(videoDownloadExtension(new Blob(['x'], { type: 'video/mp4' })), 'mp4')
})

test('未知或缺失 MIME 沿用既有扩展名（默认 mp4，可指定回退值）', () => {
  for (const type of ['', 'application/octet-stream', 'video/quicktime']) {
    assert.equal(videoDownloadExtension(new Blob(['x'], { type })), 'mp4')
  }
  assert.equal(videoDownloadExtension(new Blob(['x'], { type: '' }), 'mov'), 'mov')
})

test('单片下载依 HTTP Content-Type 决定扩展名，而非 URL 字符串；文件名清理规则不变', async () => {
  await withDownloadEnv({
    '/static/a.mp4': { body: 'webm-bytes', type: 'video/webm' }, // URL 写 .mp4，实际内容为 WebM
    '/static/b.webm': { body: 'mp4-bytes', type: 'video/mp4' },
    '/static/c': { body: 'raw', type: 'application/octet-stream' },
  }, async (downloads) => {
    await downloadSingleVideo({ url: '/static/a.mp4', title: '我的:作品?', projectId: 7 })
    await downloadSingleVideo({ url: '/static/b.webm', title: 'clip', projectId: 8 })
    await downloadSingleVideo({ url: '/static/c', title: '', projectId: 9 })
    assert.deepEqual(downloads.map((d) => d.name), ['我的_作品__p7.webm', 'clip_p8.mp4', '未命名作品_p9.mp4'])
  })
})

test('打包下载中每个文件依各自 MIME 取扩展名，重名去重规则不变', async () => {
  await withDownloadEnv({
    '/v1': { body: 'webm', type: 'video/webm', nodeZipBytes: true },
    '/v2': { body: 'mp4', type: 'video/mp4', nodeZipBytes: true },
    '/v3': { body: 'webm2', type: 'video/webm', nodeZipBytes: true },
  }, async () => {
    const { blob, filename } = await zipVideosClient([
      { id: 1, title: 'A', url: '/v1' },
      { id: 2, title: 'B', url: '/v2' },
      { id: 1, title: 'A', url: '/v3' },
    ])
    assert.match(filename, /^printfilm_videos_\d{8}_3\.zip$/)
    const zip = await JSZip.loadAsync(await blob.arrayBuffer())
    assert.deepEqual(Object.keys(zip.files).sort(), ['A_p1.webm', 'A_p1_3.webm', 'B_p2.mp4'])
  })
})

test('一般文件下载不受影响：文件名原样使用', async () => {
  await withDownloadEnv({}, async (downloads) => {
    triggerBlobDownload(new Blob(['# skill'], { type: 'text/markdown;charset=utf-8' }), 'skill.md')
    triggerBlobDownload(new Blob(['img'], { type: 'image/png' }), 'printfilm_image_3.png')
    assert.deepEqual(downloads.map((d) => d.name), ['skill.md', 'printfilm_image_3.png'])
  })
})
