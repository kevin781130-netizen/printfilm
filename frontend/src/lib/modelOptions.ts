/** 模型自選：六大能力的純資料層（解析後端回應、離線預設清單、選擇驗證）。不依賴網路。 */

export const MODEL_CAPABILITIES = [
  { key: 'llm', label: '腳本 LLM' },
  { key: 'image', label: '影像（三視圖）' },
  { key: 'video', label: '影片' },
  { key: 'tts', label: '語音 TTS' },
  { key: 'upscale', label: '超分' },
  { key: 'music', label: '配樂' },
] as const

export type CapabilityKey = (typeof MODEL_CAPABILITIES)[number]['key']

export interface ModelOptionItem {
  id: string
  name: string
  available: boolean
  note: string
}

export interface ModelCapability {
  capability: CapabilityKey
  /** 主模型（後端單值）；未選為 null。 */
  selected: string | null
  /** 複選：主模型在最前面，其後為額外模型；舊資料沒有此欄位時視為 [selected]。 */
  selectedIds?: string[]
  options: ModelOptionItem[]
}

export interface ModelOverview {
  revision: number
  capabilities: ModelCapability[]
}

const KEYS = new Set<string>(MODEL_CAPABILITIES.map((item) => item.key))

/** 後端尚未回傳時的離線預設（與後端內建清單一致；TTS 僅 indextts2 預設可用）。 */
export const DEFAULT_MODEL_OVERVIEW: ModelOverview = {
  revision: 0,
  capabilities: [
    { capability: 'llm', selected: null, options: [{ id: 'openai-compatible-router', name: 'OpenAI 相容（邏輯模型路由）', available: true, note: '' }] },
    {
      capability: 'image',
      selected: null,
      options: [
        { id: 'minimax-h3-image', name: 'MiniMax-H3 Image（三視圖預設）', available: true, note: '' },
        { id: 'fineview-h3i-v2', name: 'FineView H3I v2.0（寫實三視圖）', available: true, note: 'int8，寫實三視圖主力' },
        { id: 'aisha-qwen-21-nsfw', name: 'Aisha Qwen 2.1（動漫／NSFW）', available: true, note: 'int8，動漫／NSFW 三視圖主力' },
      ],
    },
    {
      capability: 'video',
      selected: null,
      options: [
        { id: 'minimax-h3-ref2va', name: 'MiniMax-H3 Ref2VA', available: true, note: '' },
        { id: 'minimax-h3-fl2va', name: 'MiniMax-H3 FL2VA', available: true, note: '' },
        { id: 'h3-singularity-v3-ref2va', name: 'H3 SingularityV3（真實風 Ref2VA）', available: true, note: 'int8，真實風' },
        { id: 'h3-handtie-v2-turbo', name: 'H3 Handtie V2 Turbo（8 步）', available: true, note: 'int8，8 步 turbo' },
        { id: 'h3-sakura-hybrid', name: 'H3 Sakura Hybrid（2D 動漫）', available: true, note: 'bf16，2D 動漫風' },
        { id: 'h3-redmix-a2a-nsfw', name: 'RedCraft H3 A2A-RED (NSFW)', available: true, note: 'int8，8 步 Lightning8' },
      ],
    },
    {
      capability: 'tts',
      selected: null,
      options: [
        { id: 'indextts2', name: 'IndexTTS-2', available: true, note: '離線預設（尚未取得後端狀態）' },
        // W4352：id 與後端一致（qwen3-tts）；離線預設不代表服務狀態，連上後端後以後端清單為準。
        { id: 'qwen3-tts', name: 'Qwen3-TTS', available: false, note: '尚未取得後端狀態（離線預設）' },
        { id: 'cosyvoice3', name: 'CosyVoice 3', available: false, note: '尚未取得後端狀態（離線預設）' },
        { id: 'voxcpm2', name: 'VoxCPM2', available: false, note: '尚未取得後端狀態（離線預設）' },
        { id: 'gpt_sovits', name: 'GPT-SoVITS', available: false, note: '尚未取得後端狀態（離線預設）' },
      ],
    },
    { capability: 'upscale', selected: null, options: [{ id: 'seedvr2', name: 'SeedVR2', available: true, note: '' }] },
    { capability: 'music', selected: null, options: [{ id: 'ace-step', name: 'ACE-Step', available: true, note: '' }] },
  ],
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

/** selected 可為 null／字串／字串陣列（複選），另可帶 selected_ids；形狀不符回傳 null。 */
function parseSelectedIds(selected: unknown, selectedIds: unknown): string[] | null {
  const fromArray = (value: unknown): string[] | null =>
    Array.isArray(value) && value.every((v) => typeof v === 'string') ? [...new Set(value as string[])] : null
  let ids: string[]
  if (selected === null || selected === undefined) ids = []
  else if (typeof selected === 'string') ids = [selected]
  else {
    const arr = fromArray(selected)
    if (!arr) return null
    ids = arr
  }
  if (selectedIds !== undefined) {
    const extra = fromArray(selectedIds)
    if (!extra) return null
    if (ids.length === 0 || extra[0] === ids[0]) ids = extra
  }
  return ids
}

/** 嚴格解析後端 overview；形狀不符回傳 null（呼叫端改用離線預設，不崩潰）。 */
export function parseModelOverview(raw: unknown): ModelOverview | null {
  if (!isRecord(raw) || !Number.isInteger(raw.revision) || !Array.isArray(raw.capabilities)) return null
  const seen = new Set<string>()
  const capabilities: ModelCapability[] = []
  for (const item of raw.capabilities) {
    if (!isRecord(item) || typeof item.capability !== 'string' || !KEYS.has(item.capability) || seen.has(item.capability)) return null
    if (!Array.isArray(item.options)) return null
    const ids = parseSelectedIds(item.selected, item.selected_ids)
    if (!ids) return null
    const options: ModelOptionItem[] = []
    for (const opt of item.options) {
      if (!isRecord(opt) || typeof opt.id !== 'string' || typeof opt.name !== 'string' || typeof opt.available !== 'boolean') return null
      options.push({ id: opt.id, name: opt.name, available: opt.available, note: typeof opt.note === 'string' ? opt.note : '' })
    }
    seen.add(item.capability)
    capabilities.push({ capability: item.capability as CapabilityKey, selected: ids[0] ?? null, selectedIds: ids, options })
  }
  return seen.size === MODEL_CAPABILITIES.length ? { revision: raw.revision as number, capabilities } : null
}

export type SelectResult =
  | { ok: true; overview: ModelOverview }
  | { ok: false; code: 'UNKNOWN_CAPABILITY' | 'UNKNOWN_OPTION' | 'OPTION_UNAVAILABLE' | 'IS_PRIMARY' }

/** 目前勾選的 id 清單（主模型在前）；舊資料沒有 selectedIds 時退回 [selected]。 */
export function selectedIdsOf(cap: ModelCapability): string[] {
  return cap.selectedIds ?? (cap.selected ? [cap.selected] : [])
}

/** 本機切換選擇：只接受該能力存在且可用的選項；失敗不改動原資料。 */
export function selectModel(overview: ModelOverview, capability: string, optionId: string): SelectResult {
  const cap = overview.capabilities.find((item) => item.capability === capability)
  if (!cap) return { ok: false, code: 'UNKNOWN_CAPABILITY' }
  const opt = cap.options.find((item) => item.id === optionId)
  if (!opt) return { ok: false, code: 'UNKNOWN_OPTION' }
  if (!opt.available) return { ok: false, code: 'OPTION_UNAVAILABLE' }
  return {
    ok: true,
    overview: {
      ...overview,
      capabilities: overview.capabilities.map((item) =>
        item === cap ? { ...item, selected: optionId, selectedIds: [optionId, ...selectedIdsOf(item).filter((id) => id !== optionId)] } : item,
      ),
    },
  }
}

/** 勾選／取消「額外模型」（主模型之外）；主模型本身不可在此切換。失敗不改動原資料。 */
export function toggleExtraModel(overview: ModelOverview, capability: string, optionId: string): SelectResult {
  const cap = overview.capabilities.find((item) => item.capability === capability)
  if (!cap) return { ok: false, code: 'UNKNOWN_CAPABILITY' }
  const opt = cap.options.find((item) => item.id === optionId)
  if (!opt) return { ok: false, code: 'UNKNOWN_OPTION' }
  if (!opt.available) return { ok: false, code: 'OPTION_UNAVAILABLE' }
  const primary = effectiveSelection(cap).id
  if (optionId === primary) return { ok: false, code: 'IS_PRIMARY' }
  const current = selectedIdsOf(cap).filter((id) => id !== primary)
  const extras = current.includes(optionId) ? current.filter((id) => id !== optionId) : [...current, optionId]
  const ids = primary ? [primary, ...extras] : extras
  return {
    ok: true,
    overview: { ...overview, capabilities: overview.capabilities.map((item) => (item === cap ? { ...item, selected: primary, selectedIds: ids } : item)) },
  }
}

/** 顯示用：所有已選模型；未選時回傳第一個可用選項（標示為預設）。 */
export function effectiveSelections(cap: ModelCapability): { ids: string[]; isDefault: boolean } {
  const ids = selectedIdsOf(cap)
  if (ids.length) return { ids, isDefault: false }
  const first = cap.options.find((item) => item.available)
  return { ids: first ? [first.id] : [], isDefault: true }
}

/** 顯示用：目前選擇；未選時回傳第一個可用選項（標示為預設）。 */
export function effectiveSelection(cap: ModelCapability): { id: string | null; isDefault: boolean } {
  if (cap.selected) return { id: cap.selected, isDefault: false }
  const first = cap.options.find((item) => item.available)
  return { id: first?.id ?? null, isDefault: true }
}
