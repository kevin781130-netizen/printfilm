/**
 * 中文字形偏好（繁體 / 簡體）。純函式，無 React／DOM 依賴。
 * 介面文案原始碼為簡體；繁體模式在顯示時以 OpenCC（台灣用語）轉換，簡體模式不轉換。
 * 預設繁體；偏好存在瀏覽器，僅在介面語言為中文時生效。
 */

export type ChineseScript = 'zh-Hant' | 'zh-Hans'

export const SCRIPT_STORAGE_KEY = 'printfilm.chineseScript'
export const DEFAULT_SCRIPT: ChineseScript = 'zh-Hant'

type StorageLike = Pick<Storage, 'getItem' | 'setItem'>

/** 是否為受支援的字形代碼。 */
export function isScript(value: unknown): value is ChineseScript {
  return value === 'zh-Hant' || value === 'zh-Hans'
}

/** 讀取已儲存的字形偏好；沒有紀錄或儲存空間不可用時為預設（繁體）。 */
export function readStoredScript(storage?: StorageLike | null): ChineseScript {
  try {
    const store = storage === undefined ? (typeof localStorage === 'undefined' ? null : localStorage) : storage
    const raw = store?.getItem(SCRIPT_STORAGE_KEY)
    return isScript(raw) ? raw : DEFAULT_SCRIPT
  } catch {
    return DEFAULT_SCRIPT
  }
}

/** 寫入字形偏好；私密模式或配額錯誤時靜默失敗（本次工作階段仍生效）。 */
export function writeStoredScript(script: ChineseScript, storage?: StorageLike | null): void {
  try {
    const store = storage === undefined ? (typeof localStorage === 'undefined' ? null : localStorage) : storage
    store?.setItem(SCRIPT_STORAGE_KEY, script)
  } catch { /* ignore quota / private mode */ }
}

/** 只有「中文介面 + 繁體」才需要轉換；英文介面與簡體一律不轉換。 */
export function conversionActive(locale: string, script: ChineseScript): boolean {
  return locale === 'zh' && script === 'zh-Hant'
}

/** html lang：繁體為 zh-TW，簡體為 zh-CN，英文為 en。 */
export function htmlLangFor(locale: string, script: ChineseScript): string {
  if (locale !== 'zh') return 'en'
  return script === 'zh-Hant' ? 'zh-TW' : 'zh-CN'
}
