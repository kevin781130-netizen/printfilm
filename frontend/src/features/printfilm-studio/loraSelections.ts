// 多 LoRA 選擇的純函數：順序即注入順序；停用的項目保留在設定中但不注入；權重 0～2。
export type LoraSelection = { id: string; weight: number; enabled?: boolean }
export type LoraChoice = { id: string; name: string; configurable?: boolean; dispatchable?: boolean; dispatch_blocker?: string | null; selection_blocker?: string | null }

export const MAX_LORAS = 8
export const clampWeight = (value: number): number => (Number.isFinite(value) ? Math.min(2, Math.max(0, Math.round(value * 100) / 100)) : 1)

/** 勾選／取消：新增的排在最後；已達上限時不新增。 */
export function toggleLora(current: LoraSelection[], id: string, on: boolean): LoraSelection[] {
  if (!on) return current.filter((item) => item.id !== id)
  if (current.some((item) => item.id === id) || current.length >= MAX_LORAS) return current
  return [...current, { id, weight: 1, enabled: true }]
}

/** 往前（-1）或往後（+1）移動一格，邊界不動。 */
export function moveLora(current: LoraSelection[], id: string, delta: -1 | 1): LoraSelection[] {
  const index = current.findIndex((item) => item.id === id)
  const target = index + delta
  if (index < 0 || target < 0 || target >= current.length) return current
  const next = [...current]
  ;[next[index], next[target]] = [next[target], next[index]]
  return next
}

export const setLoraWeight = (current: LoraSelection[], id: string, weight: number): LoraSelection[] =>
  current.map((item) => (item.id === id ? { ...item, weight: clampWeight(weight) } : item))

export const setLoraEnabled = (current: LoraSelection[], id: string, enabled: boolean): LoraSelection[] =>
  current.map((item) => (item.id === id ? { ...item, enabled } : item))

/** 還原已儲存的設定（重新開啟專案）：只丟棄格式錯誤與重複項，順序、權重、停用狀態原樣保留。
 *  不依目前清單過濾——Catalog 可能尚未載入或 Runtime 暫時離線；不可用的項目由派發前檢查指出，而不是被悄悄刪掉。 */
export function restoreLoraSelections(saved: unknown): LoraSelection[] {
  if (!Array.isArray(saved)) return []
  const seen = new Set<string>()
  const result: LoraSelection[] = []
  for (const item of saved) {
    if (!item || typeof item !== 'object') continue
    const { id, weight, enabled } = item as { id?: unknown; weight?: unknown; enabled?: unknown }
    if (typeof id !== 'string' || typeof weight !== 'number' || seen.has(id)) continue
    seen.add(id)
    result.push({ id, weight: clampWeight(weight), enabled: enabled !== false })
  }
  return result.slice(0, MAX_LORAS)
}

/** 派發前檢查：只檢查「啟用」的項目；回傳第一個不相容項目（繁體中文原因），沒有問題回傳 null。 */
export function firstIncompatible(selections: LoraSelection[], options: LoraChoice[]): { index: number; name: string; reason: string } | null {
  for (const [index, selection] of selections.entries()) {
    if (selection.enabled === false) continue
    const option = options.find((item) => item.id === selection.id)
    if (!option) return { index, name: selection.id, reason: '此 LoRA 不在目前模型的可用清單中' }
    if (!option.dispatchable) return { index, name: option.name, reason: option.dispatch_blocker || option.selection_blocker || '目前的 Workflow 或 Runtime 尚未驗證可注入此 LoRA' }
  }
  return null
}

/** 送給後端的格式：依清單順序，附上 enabled。 */
export const toRequestSelections = (selections: LoraSelection[]) => selections.map((item) => ({ id: item.id, weight: item.weight, enabled: item.enabled !== false }))
