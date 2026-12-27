/** H3-1：鏡位三維（鏡頭大小／機位角度／運鏡）與節拍表的前端契約（值域須與 backend shot_grammar.py 一致）。 */

export const SHOT_SIZES = { close_up: '特寫', medium_close: '近景', medium: '中景', wide: '全景' } as const
export const CAMERA_ANGLES = { high: '俯', low: '仰', eye_level: '平', dutch: '荷蘭角' } as const
export const CAMERA_MOVEMENTS = { static: '固定', push_in: '推', pull_out: '拉', pan: '搖', track: '移' } as const
export const BEAT_FUNCTIONS = ['setup', 'inciting', 'rising', 'turn', 'climax', 'resolution'] as const

export type ShotSize = keyof typeof SHOT_SIZES
export type CameraAngle = keyof typeof CAMERA_ANGLES
export type CameraMovement = keyof typeof CAMERA_MOVEMENTS
export type BeatFunction = (typeof BEAT_FUNCTIONS)[number]

export type ShotGrammar = {
  shotSize?: ShotSize
  cameraAngle?: CameraAngle
  cameraMovement?: CameraMovement
  beatId?: string
}

export type Beat = {
  beat_id: string
  sequence: number
  scene: string
  summary: string
  duration_sec: number
  function: BeatFunction
  emotion: string
}

/** not_built＝尚未建表（誠實顯示，絕不當成「空表已完成」）；invalid＝後端資料損壞。 */
export type BeatTable =
  | { status: 'not_built'; revision: 0; beats: [] }
  | { status: 'invalid'; revision: number; beats: [] }
  | { status: 'ready'; revision: number; beats: Beat[] }

const has = (table: object, key: string) => Object.prototype.hasOwnProperty.call(table, key)

/** 僅放行精確列舉值（不 trim、不轉大小寫）；其餘一律 undefined。 */
export function asShotSize(value: unknown): ShotSize | undefined {
  return typeof value === 'string' && has(SHOT_SIZES, value) ? (value as ShotSize) : undefined
}
export function asCameraAngle(value: unknown): CameraAngle | undefined {
  return typeof value === 'string' && has(CAMERA_ANGLES, value) ? (value as CameraAngle) : undefined
}
export function asCameraMovement(value: unknown): CameraMovement | undefined {
  return typeof value === 'string' && has(CAMERA_MOVEMENTS, value) ? (value as CameraMovement) : undefined
}

function isBeat(raw: unknown): raw is Beat {
  if (!raw || typeof raw !== 'object') return false
  const b = raw as Record<string, unknown>
  return (
    typeof b.beat_id === 'string' && b.beat_id !== '' &&
    typeof b.sequence === 'number' && Number.isInteger(b.sequence) &&
    typeof b.scene === 'string' && typeof b.summary === 'string' && typeof b.emotion === 'string' &&
    typeof b.duration_sec === 'number' && Number.isFinite(b.duration_sec) && b.duration_sec > 0 &&
    typeof b.function === 'string' && (BEAT_FUNCTIONS as readonly string[]).includes(b.function)
  )
}

/** 解析後端 beats 視圖；缺少／損壞時 fail-closed，不會回傳「看似完成的空表」。 */
export function parseBeatTable(raw: unknown): BeatTable {
  if (!raw || typeof raw !== 'object') return { status: 'not_built', revision: 0, beats: [] }
  const r = raw as { status?: unknown; revision?: unknown; beats?: unknown }
  if (r.status === 'ready' && Array.isArray(r.beats) && r.beats.length > 0 && r.beats.every(isBeat)) {
    const ids = new Set(r.beats.map((b) => b.beat_id))
    if (ids.size === r.beats.length) {
      return { status: 'ready', revision: typeof r.revision === 'number' ? r.revision : 0, beats: [...r.beats] }
    }
  }
  if (r.status === 'not_built') return { status: 'not_built', revision: 0, beats: [] }
  return { status: 'invalid', revision: typeof r.revision === 'number' ? r.revision : 0, beats: [] }
}

export function grammarComplete(shot: ShotGrammar): boolean {
  return Boolean(shot.shotSize && shot.cameraAngle && shot.cameraMovement)
}

export function beatLabel(table: BeatTable, beatId: string | undefined): string | null {
  if (table.status !== 'ready' || !beatId) return null
  const beat = table.beats.find((b) => b.beat_id === beatId)
  return beat ? `${beat.sequence}. ${beat.summary}` : null
}

/** 任一鏡可回溯＝三維齊全且 beatId 指向現行節拍表。回傳未達標鏡頭 id 供 UI 列出。 */
export function beatTraceReport(shots: ReadonlyArray<ShotGrammar & { id: string }>, table: BeatTable) {
  const ids = table.status === 'ready' ? new Set(table.beats.map((b) => b.beat_id)) : new Set<string>()
  const untraceable = shots
    .filter((s) => !(grammarComplete(s) && s.beatId !== undefined && ids.has(s.beatId)))
    .map((s) => s.id)
  return { total: shots.length, untraceable, allTraceable: shots.length > 0 && untraceable.length === 0 }
}
