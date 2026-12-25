/** 三視圖資料載入與計費預估的網路層（pure contract 見 turnaroundContract.ts）。 */
import { dramaApi, type DramaAsset } from '../../api/drama'
import { productionApi } from '../printfilm-studio/production/productionClient'
import {
  buildTurnaroundFromAssets,
  buildRegenerationEstimate,
  parseEstimateResponse,
  type EstimateGapReason,
  type StudioToolEstimate,
  type TurnaroundLoadResult,
} from './turnaroundContract'

export type EstimateResult =
  | { ok: true; estimate: StudioToolEstimate }
  | { ok: false; reason: EstimateGapReason | 'REQUEST_FAILED'; message?: string }

/** 讀取專案角色素材並映射成三視圖；後端無三視圖 API 時三格缺圖（不虛構）。 */
export async function loadTurnaround(projectId: number): Promise<TurnaroundLoadResult> {
  const assets: DramaAsset[] = await dramaApi.listAssets(projectId)
  return buildTurnaroundFromAssets(assets)
}

/** 重生前只讀估價（不建立任務、不計費）。圖像重生後端不支援，明確回缺口而非送 t2i。 */
export async function estimateRegeneration(
  input: { kind: 'image' | 'video'; modelId: string; durationSec: number },
  signal?: AbortSignal,
): Promise<EstimateResult> {
  const built = buildRegenerationEstimate(input)
  if (!built.ok) return { ok: false, reason: built.reason }
  try {
    const raw = await productionApi.estimateTool(built.request, signal)
    return { ok: true, estimate: parseEstimateResponse(raw) }
  } catch (cause) {
    return {
      ok: false,
      reason: 'REQUEST_FAILED',
      message: cause instanceof Error ? cause.message : '估價請求失敗',
    }
  }
}