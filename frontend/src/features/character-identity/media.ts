import { printfilmStudioApi as studio } from '../printfilm-studio/api'
import { queryStudioTasks, runStudioTool } from '../../api/tools'
import type { MediaModelOption } from '../../api'
import { validateSheet } from './identity'

/** 读取原图尺寸与内容摘要；仅校验，不改写图片。 */
export async function inspectSheet(blob: Blob) {
  if (blob.size > 20 * 1024 * 1024) throw new Error('母图不能超过 20 MiB')
  const bitmap = await createImageBitmap(blob)
  const { width, height } = bitmap
  bitmap.close()
  validateSheet(blob.type, blob.size, width, height)
  const hash = await crypto.subtle.digest('SHA-256', await blob.arrayBuffer())
  return { width, height, hash: Array.from(new Uint8Array(hash), b => b.toString(16).padStart(2, '0')).join('') }
}

/** 沿用画布图片估价与生成接口，提交一张完整三视图任务。 */
export async function generateSheet(projectId: number, model: MediaModelOption, prompt: string,
  resolution: string, ratio: string, headers?: HeadersInit) {
  const quote = await studio.estimateImage(projectId, { model_id: model.id, resolution, ratio, count: 1 })
  if (!window.confirm('使用 ' + model.label + ' 生成一张完整三视图？预计 ¥' + quote.estimate_yuan + '，按实际用量结算。')) return
  const result = await runStudioTool({ projectId, modelId: model.id, toolId: 't2i', prompt, ratio,
    resolution, pack: '1', editHeaders: headers })
  if (!result.task_id) throw new Error('生成未返回任务编号，请先核查生成历史，避免重复提交')
  return result.task_id
}

/** 等待同一任务完成并取回唯一产物；中止只停止等待，不取消上游任务。 */
export async function generatedFile(projectId: number, task: string, signal: AbortSignal) {
  while (!signal.aborted) {
    const { data } = await queryStudioTasks([task], projectId)
    const item = data.find(row => row.id === task)
    if (!item) throw new Error('未找到任务，请核对生成历史')
    if (['failed', 'cancelled', 'canceled'].includes(item.status)) throw new Error(item.error || '任务失败或已取消')
    if (item.status === 'succeeded') {
      if (!item.asset_id || item.result?.urls?.length !== 1) throw new Error('未返回唯一的项目图片，请在生成历史核对')
      const blob = await studio.readMedia(projectId, item.asset_id, signal)
      return new File([blob], 'character-sheet.' + blob.type.split('/')[1], { type: blob.type })
    }
    await new Promise(resolve => setTimeout(resolve, 2500))
  }
  throw new DOMException('已停止等待', 'AbortError')
}
