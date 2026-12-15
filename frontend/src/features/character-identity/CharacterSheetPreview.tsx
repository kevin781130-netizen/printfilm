import { useEffect, useState } from 'react'
import { printfilmStudioApi as studio } from '../printfilm-studio/api'
import type { Look } from './identity'
import { inspectSheet } from './media'

type Sheet = Look['canonical_sheet']

/** 整图预览：读取私有原图并与后端 SHA256 比对，不裁切、不分割。onReady 仅在比对一致后为 true。 */
export function CharacterSheetPreview({ projectId, sheet, onReady }: { projectId: number; sheet: Sheet; onReady: (ready: boolean) => void }) {
  const [preview, setPreview] = useState<{ url: string; width: number; height: number }>()
  const [error, setError] = useState('')
  const [zoom, setZoom] = useState(false)
  const [attempt, setAttempt] = useState(0)
  const { asset_id: assetId, sha256, layout } = sheet
  useEffect(() => {
    setPreview(undefined); setError(''); setZoom(false); onReady(false)
    const controller = new AbortController()
    let url = ''
    void studio.readMedia(projectId, assetId, controller.signal).then(async blob => {
      const info = await inspectSheet(blob)
      if (controller.signal.aborted) return
      if (info.hash !== sha256) throw new Error('原图与服务器记录不一致，请重新核对')
      url = URL.createObjectURL(blob)
      setPreview({ width: info.width, height: info.height, url }); onReady(true)
    }).catch(cause => { if (!controller.signal.aborted) setError(cause instanceof Error ? cause.message : '原图读取失败') })
    return () => { controller.abort(); if (url) URL.revokeObjectURL(url) }
  }, [projectId, assetId, sha256, attempt, onReady])
  return <>
    {error ? <p role="alert">{error} <button type="button" onClick={() => setAttempt(value => value + 1)}>重新读取原图</button></p> : preview ?
      <button type="button" className={'ci-image' + (zoom ? ' zoom' : '')} onClick={() => setZoom(!zoom)} aria-label={zoom ? '缩小原图' : '放大原图'}>
        <img src={preview.url} alt="角色三视图完整母版" />
      </button> : <p role="status">正在校验原图…</p>}
    <small>{layout === 'front_left_right' ? '正面 / 左侧 / 右侧' : '正面 / 侧面 / 背面'} · {preview ? preview.width + ' × ' + preview.height + ' px · 点击图片缩放' : '未校验'}</small>
    <code>SHA256 {sha256}</code>
  </>
}
