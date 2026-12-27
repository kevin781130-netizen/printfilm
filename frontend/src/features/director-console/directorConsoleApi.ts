/**
 * 導演台後端讀取層（FE-1）：只讀 production `status`，把後端鏡頭映射為導演台本地鏡頭。
 * 不重複造輪子：正式環境注入既有 `productionApi.view`（features/printfilm-studio/production/productionClient.ts）；
 * 映射函式為純函式，可離線單元測試。FE-1 不新增任何存檔 API——本機編輯一律標「未存檔」。
 */
import type { ProductionShot, ProductionView } from '../printfilm-studio/production/productionModel'
import type { DirectorShot } from '../../lib/directorConsole'
import { asCameraAngle, asCameraMovement, asShotSize, parseBeatTable, type BeatTable, type ShotGrammar } from '../../lib/shotGrammar.ts'

/** 僅在有合法值時才帶鍵（舊資料映射結果與 H3-1 之前逐位元相同）。 */
function grammarOf(shot: ProductionShot): ShotGrammar {
  const size = asShotSize(shot.shot_size)
  const angle = asCameraAngle(shot.camera_angle)
  const movement = asCameraMovement(shot.camera_movement)
  return {
    ...(size ? { shotSize: size } : {}),
    ...(angle ? { cameraAngle: angle } : {}),
    ...(movement ? { cameraMovement: movement } : {}),
    ...(typeof shot.beat_id === 'string' && shot.beat_id ? { beatId: shot.beat_id } : {}),
  }
}

/** 後端 ProductionShot → 導演台 DirectorShot（依 order 排序）。 */
export function productionShotsToDirectorShots(shots: readonly ProductionShot[]): DirectorShot[] {
  return [...shots]
    .sort((a, b) => a.order - b.order)
    .map((shot, index) => ({
      id: shot.shot_id,
      shot_no: index + 1,
      narration: shot.title || shot.prompt || shot.shot_id,
      visual: shot.prompt || '',
      durationSec: shot.target_duration_sec ?? shot.duration ?? 5,
      selected: shot.execution_mode !== 'skip',
      // H3-1：只映射合法列舉值；未知值視為未標註（不猜、不透傳）。
      ...grammarOf(shot),
    }))
}

export type ProductionViewLoader = (projectId: number, signal?: AbortSignal) => Promise<ProductionView>

/** 讀取專案 production status 並回傳導演台鏡頭（空專案回傳空陣列，呼叫端保留本機範例）。 */
export async function fetchDirectorShots(
  projectId: number,
  loadView: ProductionViewLoader,
  signal?: AbortSignal,
): Promise<DirectorShot[]> {
  const view = await loadView(projectId, signal)
  return productionShotsToDirectorShots(Object.values(view.shots ?? {}))
}

/** H3-1：讀取節拍表（缺失／損壞 fail-closed 為 not_built／invalid，不假裝已建表）。 */
export async function fetchDirectorBeats(
  projectId: number,
  loadView: ProductionViewLoader,
  signal?: AbortSignal,
): Promise<BeatTable> {
  const view = await loadView(projectId, signal)
  return parseBeatTable(view.beats)
}
