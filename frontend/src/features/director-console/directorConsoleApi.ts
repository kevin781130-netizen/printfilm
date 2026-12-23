/**
 * 導演台後端讀取層（FE-1）：只讀 production `status`，把後端鏡頭映射為導演台本地鏡頭。
 * 不重複造輪子：正式環境注入既有 `productionApi.view`（features/printfilm-studio/production/productionClient.ts）；
 * 映射函式為純函式，可離線單元測試。FE-1 不新增任何存檔 API——本機編輯一律標「未存檔」。
 */
import type { ProductionShot, ProductionView } from '../printfilm-studio/production/productionModel'
import type { DirectorShot } from '../../lib/directorConsole'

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
