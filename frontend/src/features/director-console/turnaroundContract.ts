/** 導演台三視圖（角色正面／側面／背面）的純資料契約與轉換。
 *
 * 後端 A12 角色定稿契約 REQUIRED_VIEWS = ('front','side','back')
 *（backend/app/services/character_contract.py:49）。本檔只依據後端可返回的欄位；
 * 後端目前沒有可回傳三視圖圖的 API，因此缺圖一律標 MISSING_VIEW，不虛構 URL／視角。
 * 所有函式為純函式（無 React／網路），方便逐項測試與突變。
 */
import { TURNAROUND_VIEWS } from '../../lib/directorConsole.ts'
import type { DramaAsset } from '../../api/drama'

export const TURNAROUND_VIEW_KEYS = ['front', 'side', 'back'] as const
export type TurnaroundViewKey = (typeof TURNAROUND_VIEW_KEYS)[number]

export type TurnaroundViewStatus = 'ready' | 'missing'

export const BACKEND_NO_TURNAROUND_API = 'BACKEND_NO_TURNAROUND_API'
export const NO_CHARACTER_ASSET = 'NO_CHARACTER_ASSET'

export const VIEW_META = TURNAROUND_VIEWS.reduce<Record<TurnaroundViewKey, { label: string; hint: string }>>(
  (meta, view) => {
    meta[view.key] = { label: view.label, hint: view.hint }
    return meta
  },
  {} as Record<TurnaroundViewKey, { label: string; hint: string }>,
)

export type TurnaroundSlot = {
  view: TurnaroundViewKey
  label: string
  hint: string
  status: TurnaroundViewStatus
  version: string | null
  assetId: string | null
  url: string | null
  reason: string | null
}

export type CharacterTurnaround = {
  assetId: string
  name: string
  slots: Record<TurnaroundViewKey, TurnaroundSlot>
  /** 單張角色圖（非視圖專屬）；後端未標註視角時不可假設為任何一視圖。 */
  imageUrl: string | null
  imageVersionCount: number
  gap: string | null
}

export type TurnaroundLoadResult = {
  status: 'empty' | 'partial' | 'ready'
  characters: CharacterTurnaround[]
  gap: string | null
}

const ZERO_WIDTH_RE = /[\u00ad\u200b-\u200f\u2028\u2029\u202a-\u202e\u2060-\u206f\ufeff\ufff9-\ufffb]/
const CONTROL_RE = /[\u0000-\u001f\u007f-\u009f]/
const MAX_TEXT = 200
const MAX_URL = 2048

function cleanText(value: unknown, max = MAX_TEXT): string | null {
  if (typeof value !== 'string') return null
  const text = value.trim()
  if (!text || text.length > max) return null
  if (ZERO_WIDTH_RE.test(text) || CONTROL_RE.test(text)) return null
  return text
}

/** 只接受可安全顯示的媒體 URL；本機路徑／UNC／穿越／SVG／非圖 data URI 一律拒絕。 */
export function sanitizeMediaUrl(raw: unknown): string | null {
  if (typeof raw !== 'string') return null
  const value = raw.trim()
  if (!value || value.length > MAX_URL) return null
  if (CONTROL_RE.test(value) || value.includes('\\')) return null
  if (/^[A-Za-z]:/.test(value)) return null // Windows 磁碟本機路徑
  if (value.startsWith('//')) return null // UNC／protocol-relative
  if (/(^|\/)\.\.(\/|$)/.test(value)) return null // 路徑穿越
  // 雙重編碼（%252e…）一律拒：含 %25 即代表還有未解的一層編碼，不接受猜測。
  if (/%25/i.test(value)) return null
  // 編碼變體（%2e/%2f/%5c）：解碼至不動點（上限 3 次）再查；平面 `..` 仍由上方規則負責。
  // 解碼拋例外（畸形 %）時 fail-closed。
  try {
    let decoded = value
    for (let i = 0; i < 3; i++) {
      const next = decodeURIComponent(decoded)
      if (next === decoded) break
      decoded = next
    }
    if (decoded !== value && (decoded.includes('\\') || /(^|\/)\.\.(\/|$)/.test(decoded))) return null
  } catch {
    return null
  }
  if (/^(file|ftp|ftps|javascript|vbs|data:text)/i.test(value)) return null
  if (value.startsWith('data:image/')) {
    return /^data:image\/(png|jpeg|webp|gif);base64,[A-Za-z0-9+/=]+$/.test(value) ? value : null
  }
  if (/^https?:\/\//i.test(value)) return value
  // 站內相對路徑只允許前端已知的靜態/API 前綴，避免把本機檔案路徑當成 URL。
  if (/^\/(static|api|media|uploads|generated|assets)\//i.test(value)) return value
  return null
}

function readImageVersionCount(asset: DramaAsset): number {
  const raw = (asset.params as Record<string, unknown> | null | undefined)?.image_versions
  if (!Array.isArray(raw)) return 0
  return raw.length
}

function missingSlot(view: TurnaroundViewKey): TurnaroundSlot {
  const meta = VIEW_META[view]
  return {
    view,
    label: meta.label,
    hint: meta.hint,
    status: 'missing',
    version: null,
    assetId: null,
    url: null,
    reason: BACKEND_NO_TURNAROUND_API,
  }
}

/** 把既有角色素材（DramaAsset）轉成三視圖呈現；後端未提供視圖圖時三格皆 missing。 */
export function describeCharacterAsset(asset: DramaAsset | null | undefined): CharacterTurnaround | null {
  if (!asset) return null
  const type = String(asset.type ?? '').toLowerCase()
  const assetType = String((asset as { asset_type?: string }).asset_type ?? '').toLowerCase()
  if (type !== 'character' && assetType !== 'character') return null
  const slots = {
    front: missingSlot('front'),
    side: missingSlot('side'),
    back: missingSlot('back'),
  } as Record<TurnaroundViewKey, TurnaroundSlot>
  return {
    assetId: String(asset.id),
    name: cleanText(asset.name) ?? `角色 #${asset.id}`,
    slots,
    imageUrl: sanitizeMediaUrl(asset.cover ?? asset.url ?? null),
    imageVersionCount: readImageVersionCount(asset),
    gap: BACKEND_NO_TURNAROUND_API,
  }
}

export function buildTurnaroundFromAssets(
  assets: readonly DramaAsset[] | null | undefined,
): TurnaroundLoadResult {
  const list = Array.isArray(assets) ? assets : []
  const characters = list
    .map(describeCharacterAsset)
    .filter((character): character is CharacterTurnaround => character !== null)
  if (characters.length === 0) {
    return { status: 'empty', characters, gap: NO_CHARACTER_ASSET }
  }
  const ready = characters.some((character) =>
    TURNAROUND_VIEW_KEYS.some((view) => character.slots[view].status === 'ready'),
  )
  return {
    status: ready ? 'ready' : 'partial',
    characters,
    gap: ready ? null : BACKEND_NO_TURNAROUND_API,
  }
}

/** 最新請求守衛：只接受最新一次 load 的結果，舊請求（成功或失敗）不得寫入。 */
export type LoadGuard = {
  /** 開始一次載入，遞增並回傳本次 token。 */
  next(): number
  /** token 是否仍為最新且未被失效。 */
  isCurrent(token: number): boolean
  /** 失效全部在途請求（元件卸載／切換時呼叫）。 */
  invalidate(): void
}

export function createLoadGuard(): LoadGuard {
  let latest = 0
  let invalidated = false
  return {
    next() {
      invalidated = false
      return ++latest
    },
    isCurrent(token) {
      return !invalidated && token === latest
    },
    invalidate() {
      invalidated = true
      latest += 1
    },
  }
}

/* ── 計費預估（POST /api/tools/estimate） ───────────────────────────── */

/** 後端 ToolEstimateRequest.tool_id 僅限 t2v／v2v（schemas_tools.py:36）。 */
export type EstimateToolId = 't2v' | 'v2v'
export const ESTIMATE_SUPPORTED_TOOLS = ['t2v', 'v2v'] as const

export const ESTIMATE_IMAGE_UNSUPPORTED = 'ESTIMATE_IMAGE_UNSUPPORTED'
export const MODEL_ID_REQUIRED = 'MODEL_ID_REQUIRED'
export const INVALID_DURATION = 'INVALID_DURATION'
export type EstimateGapReason =
  | typeof ESTIMATE_IMAGE_UNSUPPORTED
  | typeof MODEL_ID_REQUIRED
  | typeof INVALID_DURATION

export type TurnaroundEstimateRequest = {
  tool_id: 't2v'
  model_id: string
  resolution: string
  ratio: string
  duration: string
  video_mode: 'text_to_video'
  references: []
}

export type RegenerationEstimate =
  | { ok: true; request: TurnaroundEstimateRequest }
  | { ok: false; reason: EstimateGapReason }

export function canEstimateTool(toolId: string): toolId is EstimateToolId {
  return (ESTIMATE_SUPPORTED_TOOLS as readonly string[]).includes(toolId)
}

/** 圖像重生無法用 /api/tools/estimate 估價（後端 schema 不接受 t2i），不送出無效請求。 */
export function buildRegenerationEstimate(input: {
  kind: 'image' | 'video'
  modelId: string
  durationSec: number
}): RegenerationEstimate {
  if (input.kind !== 'video') return { ok: false, reason: ESTIMATE_IMAGE_UNSUPPORTED }
  const modelId = input.modelId.trim()
  if (!modelId) return { ok: false, reason: MODEL_ID_REQUIRED }
  const seconds = Math.floor(input.durationSec)
  if (!Number.isFinite(seconds) || seconds < 1) return { ok: false, reason: INVALID_DURATION }
  return {
    ok: true,
    request: {
      tool_id: 't2v',
      model_id: modelId,
      resolution: '480p',
      ratio: '16:9',
      duration: `${seconds}s`,
      video_mode: 'text_to_video',
      references: [],
    },
  }
}

export type StudioToolEstimate = {
  estimate_fen: number
  estimate_yuan: number
  billing_enabled: boolean
}

/** 嚴格解析估價回應；缺欄位／型別錯誤／分與元不一致一律丟錯，不補假數字。 */
export function parseEstimateResponse(raw: unknown): StudioToolEstimate {
  const record = (raw && typeof raw === 'object' ? raw : {}) as Record<string, unknown>
  const fen = record.estimate_fen
  if (typeof fen !== 'number' || !Number.isFinite(fen) || fen < 0) {
    throw new Error('估價回應缺少有效的 estimate_fen')
  }
  const yuan = record.estimate_yuan
  if (typeof yuan !== 'number' || !Number.isFinite(yuan) || yuan < 0) {
    throw new Error('估價回應缺少有效的 estimate_yuan')
  }
  if (typeof record.billing_enabled !== 'boolean') {
    throw new Error('估價回應缺少 billing_enabled')
  }
  if (Math.abs(yuan * 100 - fen) > 1) throw new Error('估價回應的分與元不一致')
  return { estimate_fen: fen, estimate_yuan: yuan, billing_enabled: record.billing_enabled }
}

export function describeEstimateGap(reason: EstimateGapReason | null): string {
  if (reason === ESTIMATE_IMAGE_UNSUPPORTED) {
    return '後端 /api/tools/estimate 僅支援 t2v／v2v，圖像重生無法估價（後端缺口），尚未觸發生成。'
  }
  if (reason === MODEL_ID_REQUIRED) return '缺少模型 ID，無法取得計費預估。'
  if (reason === INVALID_DURATION) return '生成秒數無效，無法取得計費預估。'
  return '無法取得計費預估。'
}

/* ── 核准卡狀機（通過／重生／轉動畫；重複點擊與違法轉換一律不變） ───────── */

export type ApprovalPhase =
  | 'idle'
  | 'approving'
  | 'approved'
  | 'regenerating'
  | 'estimate_ready'
  | 'estimate_gap'
  | 'error'

export type ApprovalState = {
  phase: ApprovalPhase
  rotating: boolean
  beforeRotate: 'idle' | 'approved'
  estimate: StudioToolEstimate | null
  request: TurnaroundEstimateRequest | null
  gapReason: EstimateGapReason | null
  errorMessage: string | null
}

export type ApprovalAction =
  | { type: 'APPROVE' }
  | { type: 'CONFIRM_APPROVE'; at: number }
  | { type: 'CANCEL_APPROVE' }
  | { type: 'START_REGENERATE'; kind: 'image' | 'video'; modelId: string; durationSec: number }
  | { type: 'ESTIMATE_SUCCESS'; estimate: StudioToolEstimate; request: TurnaroundEstimateRequest }
  | { type: 'ESTIMATE_GAP'; reason: EstimateGapReason }
  | { type: 'ESTIMATE_ERROR'; message: string }
  | { type: 'TOGGLE_ROTATE'; allowed: boolean }
  | { type: 'RESET' }

export function idleApproval(): ApprovalState {
  return {
    phase: 'idle',
    rotating: false,
    beforeRotate: 'idle',
    estimate: null,
    request: null,
    gapReason: null,
    errorMessage: null,
  }
}

export function approvalReducer(state: ApprovalState, action: ApprovalAction): ApprovalState {
  switch (action.type) {
    case 'APPROVE':
      if (state.phase === 'approved' || state.phase === 'approving') return state
      return { ...state, phase: 'approving' }
    case 'CONFIRM_APPROVE':
      return state.phase === 'approving' ? { ...state, phase: 'approved', rotating: false } : state
    case 'CANCEL_APPROVE':
      return state.phase === 'approving' ? idleApproval() : state
    case 'START_REGENERATE': {
      if (state.phase === 'regenerating' || state.phase === 'estimate_ready' || state.phase === 'estimate_gap' || state.phase === 'error') {
        return state
      }
      const built = buildRegenerationEstimate(action)
      if (!built.ok) {
        return { ...state, phase: 'estimate_gap', gapReason: built.reason, estimate: null, request: null }
      }
      return { ...state, phase: 'regenerating', request: built.request, estimate: null, gapReason: null, errorMessage: null }
    }
    case 'ESTIMATE_SUCCESS':
      return state.phase === 'regenerating'
        ? { ...state, phase: 'estimate_ready', estimate: action.estimate }
        : state
    case 'ESTIMATE_GAP':
      return state.phase === 'regenerating'
        ? { ...state, phase: 'estimate_gap', gapReason: action.reason }
        : state
    case 'ESTIMATE_ERROR':
      return state.phase === 'regenerating'
        ? { ...state, phase: 'error', errorMessage: action.message }
        : state
    case 'TOGGLE_ROTATE':
      if (!action.allowed) return state
      if (state.rotating) return { ...state, rotating: false }
      return { ...state, rotating: true, beforeRotate: state.phase === 'approved' ? 'approved' : 'idle' }
    case 'RESET':
      return idleApproval()
  }
}