/** 簡→繁轉換器（OpenCC，台灣用語 twp）：動態載入，只有繁體模式才下載字典；載入一次後重用。 */
import type { Convert } from './scriptDom'

let pending: Promise<Convert> | null = null

/** 載入（或取得已載入的）簡→繁轉換器。 */
export function loadScriptConverter(): Promise<Convert> {
  pending ??= import('opencc-js/cn2t').then(({ Converter }) => {
    const base = Converter({ from: 'cn', to: 'twp' }) as Convert
    // 台灣慣用「帳」（帳號／帳戶／帳單），OpenCC 預設輸出「賬」，在此統一修正
    return ((text: string) => base(text).replace(/賬/g, '帳')) as Convert
  })
  return pending
}

/** 預先載入（模組載入時呼叫，縮短首屏仍顯示簡體的時間）。失敗時允許下次重試。 */
export function preloadScriptConverter(): void {
  loadScriptConverter().catch(() => { pending = null })
}
