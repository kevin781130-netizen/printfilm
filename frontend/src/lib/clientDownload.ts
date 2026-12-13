import { mediaFetchCredentials } from './mediaUrl.ts'
/** Client-side video download + zip (no server pack endpoint). */

import JSZip from 'jszip'

export function safeDownloadBasename(title: string, projectId: number): string {
  const raw = (title || '未命名作品').trim() || '未命名作品'
  const cleaned = raw
    .replace(/[<>:"/\\|?*\x00-\x1f]+/g, '_')
    .replace(/\s+/g, ' ')
    .trim()
    .slice(0, 60)
  return `${cleaned || '未命名作品'}_p${projectId}`
}

export function triggerBlobDownload(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  document.body.appendChild(a)
  a.click()
  a.remove()
  URL.revokeObjectURL(url)
}

export async function fetchMediaBlob(url: string): Promise<Blob> {
  // A gallery preview can cache a response without CORS headers. Request
  // a fresh, readable response without replacing the preview cache.
  const res = await fetch(url, { mode: 'cors', credentials: mediaFetchCredentials(url), cache: 'no-store' })
  if (!res.ok) {
    throw new Error(`下载失败（${res.status}）`)
  }
  return res.blob()
}

/**
 * 视频下载扩展名：依下载内容的真实 MIME（Blob.type，即 HTTP Content-Type）决定，
 * video/webm → webm、video/mp4 → mp4；其他或未知类型沿用既有扩展名（默认 mp4）。
 */
export function videoDownloadExtension(blob: Blob, fallback = 'mp4'): string {
  const mime = (blob.type || '').split(';')[0].trim().toLowerCase()
  if (mime === 'video/webm') return 'webm'
  if (mime === 'video/mp4') return 'mp4'
  return fallback
}

export async function downloadSingleVideo(opts: {
  url: string
  title: string
  projectId: number
}): Promise<void> {
  const blob = await fetchMediaBlob(opts.url)
  triggerBlobDownload(blob, `${safeDownloadBasename(opts.title, opts.projectId)}.${videoDownloadExtension(blob)}`)
}

export type ZipVideoItem = {
  id: number
  title: string
  url: string
}

export async function zipVideosClient(
  items: ZipVideoItem[],
  onProgress?: (done: number, total: number) => void,
): Promise<{ blob: Blob; filename: string }> {
  if (!items.length) {
    throw new Error('请选择已完成的项目')
  }
  const zip = new JSZip()
  const used = new Set<string>()
  const total = items.length

  for (let i = 0; i < items.length; i++) {
    const item = items[i]
    const blob = await fetchMediaBlob(item.url)
    const ext = videoDownloadExtension(blob)
    let base = `${safeDownloadBasename(item.title, item.id)}.${ext}`
    if (used.has(base)) {
      base = `${safeDownloadBasename(item.title, item.id)}_${i + 1}.${ext}`
    }
    used.add(base)
    zip.file(base, blob)
    onProgress?.(i + 1, total)
  }

  const out = await zip.generateAsync({ type: 'blob', compression: 'STORE' })
  const stamp = new Date().toISOString().slice(0, 10).replace(/-/g, '')
  return { blob: out, filename: `printfilm_videos_${stamp}_${items.length}.zip` }
}
