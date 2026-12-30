/** 簡→繁轉換器（OpenCC，台灣用語 twp）：動態載入，只有繁體模式才下載字典；載入一次後重用。 */
import type { Convert } from './scriptDom'

let pending: Promise<Convert> | null = null

/** 載入（或取得已載入的）簡→繁轉換器。 */
export function loadScriptConverter(): Promise<Convert> {
  pending ??= import('opencc-js/cn2t').then(({ Converter }) => {
    const base = Converter({ from: 'cn', to: 'twp' }) as Convert
    // 台灣用語後處理（OpenCC twp 的 IT 詞彙對本產品語意錯誤）：
    //  - 「賬」→「帳」：台灣慣用帳號／帳戶／帳單
    //  - 「引數」→「參數」：本產品的「参数」指生成／設定參數（parameter），不是函式引數（argument）
    //  - 「解除安裝」→「卸載」：本產品的「卸载」指模型自 GPU 卸載（unload），不是解除安裝軟體
    //  - 「指令碼」→「腳本」：OpenCC twp 把 script 譯成 IT 詞「指令碼」，本產品的「脚本」是劇本／分鏡腳本（screenplay）
    //  - 「三檢視」→「三視圖」：角色設定圖的固定稱呼，不是介面檢視（view）
    return ((text: string) => base(text).replace(/賬/g, '帳').replace(/引數/g, '參數').replace(/解除安裝/g, '卸載').replace(/三檢視/g, '三視圖').replace(/指令碼/g, '腳本')) as Convert
  })
  return pending
}

/** 預先載入（模組載入時呼叫，縮短首屏仍顯示簡體的時間）。失敗時允許下次重試。 */
export function preloadScriptConverter(): void {
  loadScriptConverter().catch(() => { pending = null })
}
