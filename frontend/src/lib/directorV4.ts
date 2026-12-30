/**
 * W4151 導演台 V4：三排素材列、單鏡重生成請求、逐鏡確認進度。全部是純函式。
 */
import { MEDIA_LIMITS, canAdd, countMedia, type MediaItem, type MediaKind } from './shotMedia.ts'
import type { DirectorPlanRequest } from './directorWorkflow.ts'

export const ROW_LABELS: Record<MediaKind, string> = { image: '圖片', audio: '音訊', video: '影片' }
const ROW_ORDER: MediaKind[] = ['image', 'audio', 'video']

export type MediaRow = { kind: MediaKind; label: string; count: number; limit: number; items: MediaItem[]; canAdd: boolean; reason?: string }

/** 固定三排：圖片／音訊／影片，各自帶已放素材與能否再加。 */
export function mediaRows(items: readonly MediaItem[]): MediaRow[] {
  return ROW_ORDER.map((kind) => {
    const gate = canAdd(items, kind)
    const own = items.filter((it) => it.kind === kind)
    return { kind, label: ROW_LABELS[kind], count: own.length, limit: MEDIA_LIMITS[kind], items: own, canAdd: gate.ok, reason: gate.reason }
  })
}

export function quotaLine(items: readonly MediaItem[]): string {
  const total = countMedia(items).total
  return `已用 ${total}/${MEDIA_LIMITS.total} · 尚可加 ${Math.max(0, MEDIA_LIMITS.total - total)} 格`
}

export type RenderRequest = Omit<DirectorPlanRequest, 'audio_mode'> & { confirm_gpu: true }

/** 只送單一鏡頭的 /render 請求；後端 render 不收 audio_mode，必須帶 confirm_gpu。找不到該鏡回 null。 */
export function buildSingleShotRender(req: DirectorPlanRequest | null, shotNo: number): RenderRequest | null {
  if (!req) return null
  const shots = req.shots.filter((s) => s.shot_no === shotNo)
  if (!shots.length) return null
  const { audio_mode: _a, ...rest } = req
  void _a
  return { ...rest, shots, confirm_gpu: true }
}

/** 逐鏡確認進度：只算勾選進成片的鏡頭。 */
export function confirmProgress(shots: readonly { id: string; selected: boolean }[], confirmed: Readonly<Record<string, boolean>>) {
  const active = shots.filter((s) => s.selected)
  const done = active.filter((s) => confirmed[s.id]).length
  return { done, total: active.length, complete: active.length > 0 && done === active.length, label: `已確認 ${done}/${active.length} 鏡` }
}
