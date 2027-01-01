/** 白模預演契約（對齊後端 services/blocking/schema.py）：預設走位由鏡頭推導，並提供與後端標準化結果比對的工具。
 *  注意：此為「預設佈局」佔位走位（兩名角色相向＋緩推鏡頭），尚非可編輯的走位編排器。 */
import { selectedShots, type DirectorShot } from './directorConsole.ts'

export const BLOCKING_FPS = 24
export const BLOCKING_MIN_SEC = 1
export const BLOCKING_MAX_SEC = 12

export type BlockingSpec = Record<string, unknown>

export interface BlockingPreviewMeta {
  job_id: string
  created_at?: string | number
  frame_count: number
  duration_sec: number
  spec: BlockingSpec
}

/** 預覽秒數：已選鏡頭秒數總和，夾在 [1,12]，取到小數 2 位以便與後端 float 化結果嚴格相等。 */
export function blockingDurationSec(shots: DirectorShot[]): number {
  const total = selectedShots(shots).reduce((sum, s) => sum + (Number.isFinite(s.durationSec) ? s.durationSec : 0), 0)
  const clamped = Math.min(BLOCKING_MAX_SEC, Math.max(BLOCKING_MIN_SEC, total))
  return Math.round(clamped * 100) / 100
}

export function buildDefaultBlockingSpec(shots: DirectorShot[]): BlockingSpec {
  const duration = blockingDurationSec(shots)
  const last = Math.max(1, Math.round(duration * BLOCKING_FPS) - 1)
  return {
    fps: BLOCKING_FPS,
    duration_sec: duration,
    resolution: { width: 1024, height: 576 },
    scene: { width_m: 8, depth_m: 6 },
    // W4280 場景雕塑：三面具長方塊牆＋紙箱（z0 底面高度）——「帶入白模」產出含場景。
    props: [
      { position: [-4, 0], size_m: [0.2, 6, 2.5], z0: 0, name: 'wall_left', color: '#b8b8b8' },
      { position: [4, 0], size_m: [0.2, 6, 2.5], z0: 0, name: 'wall_right', color: '#b8b8b8' },
      { position: [0, 3], size_m: [8.2, 0.2, 2.5], z0: 0, name: 'wall_back', color: '#c0c0c0' },
      { position: [0, 2], size_m: [0.6, 0.6, 0.5], z0: 0, name: 'prop_crate', color: '#c8b89a' },
    ],
    characters: [
      { id: 'A', color: '#8fbf8f', path: [
        { frame: 0, position: [-1.2, -0.8], yaw_deg: 20 },
        { frame: last, position: [-0.6, -0.4], yaw_deg: 35 },
      ] },
      { id: 'B', color: '#b48fbf', path: [
        { frame: 0, position: [1.2, 0.8], yaw_deg: 200 },
        { frame: last, position: [0.6, 0.4], yaw_deg: 215 },
      ] },
    ],
    camera: {
      lens_mm: 35,
      path: [
        { frame: 0, position: [0, -4.5, 1.5], yaw_deg: 0, pitch_deg: -4 },
        { frame: last, position: [0, -3.2, 1.5], yaw_deg: 0, pitch_deg: -4 },
      ],
    },
  }
}

/** 深度比對：數字以 1e-9 容差、物件鍵集合必須完全相同。 */
export function specsEqual(a: unknown, b: unknown): boolean {
  if (typeof a === 'number' && typeof b === 'number') return Math.abs(a - b) < 1e-9
  if (Array.isArray(a) || Array.isArray(b)) {
    return Array.isArray(a) && Array.isArray(b) && a.length === b.length && a.every((v, i) => specsEqual(v, b[i]))
  }
  if (a && b && typeof a === 'object' && typeof b === 'object') {
    const ka = Object.keys(a as object).sort()
    const kb = Object.keys(b as object).sort()
    return ka.length === kb.length && ka.every((k, i) => k === kb[i] && specsEqual((a as Record<string, unknown>)[k], (b as Record<string, unknown>)[k]))
  }
  return a === b
}

export function parseBlockingMeta(raw: unknown): BlockingPreviewMeta | null {
  if (!raw || typeof raw !== 'object') return null
  const r = raw as Record<string, unknown>
  if (typeof r.job_id !== 'string' || !/^[0-9a-f]{32}$/.test(r.job_id)) return null
  if (!r.spec || typeof r.spec !== 'object' || Array.isArray(r.spec)) return null
  if (typeof r.frame_count !== 'number' || typeof r.duration_sec !== 'number') return null
  return { job_id: r.job_id, created_at: typeof r.created_at === 'string' || typeof r.created_at === 'number' ? r.created_at : undefined, frame_count: r.frame_count, duration_sec: r.duration_sec, spec: r.spec as BlockingSpec }
}
