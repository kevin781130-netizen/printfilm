import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from 'react'
import { applyLocale, detectLocale, type Locale } from './detect'
import { interpolate, lookupMessage, type TVars } from './lookup'
import { messages, type Messages } from './messages'
import { conversionActive, htmlLangFor, readStoredScript, writeStoredScript, type ChineseScript } from './chineseScript'
import { createScriptDom } from './scriptDom'
import { loadScriptConverter, preloadScriptConverter } from './scriptConverter'

export type TFunction = (path: string, vars?: TVars) => string

type I18nValue = {
  locale: Locale
  setLocale: (next: Locale) => void
  /** 中文字形（僅中文介面有效）：預設繁體，可在設定切回簡體。 */
  script: ChineseScript
  setScript: (next: ChineseScript) => void
  t: TFunction
  m: Messages
}

const I18nContext = createContext<I18nValue | null>(null)

// 模組載入時就開始下載繁體轉換字典（僅當目前會用到），縮短首屏仍顯示簡體的時間
if (typeof window !== 'undefined' && detectLocale() === 'zh' && readStoredScript() === 'zh-Hant') preloadScriptConverter()

// 同步 document title / description
function syncDocumentMeta(m: Messages) {
  if (typeof document === 'undefined') return
  document.title = m.meta.title
  const desc = document.querySelector('meta[name="description"]')
  if (desc) desc.setAttribute('content', m.meta.description)
}

/** 全站语言：浏览器自动识别，手动选择后写入 localStorage */
export function I18nProvider({ children }: { children: ReactNode }) {
  const [locale, setLocaleState] = useState<Locale>(() => {
    const next = detectLocale()
    applyLocale(next, false)
    return next
  })

  const [script, setScriptState] = useState<ChineseScript>(() => readStoredScript())
  const m = messages[locale]

  useEffect(() => {
    applyLocale(locale, false)
    syncDocumentMeta(m)
  }, [locale, m])

  // 繁體轉換：中文介面 + 繁體時，把頁面顯示由簡體轉為繁體（持續監聽之後的變動）；切回簡體或英文即還原
  useEffect(() => {
    if (typeof document === 'undefined') return
    document.documentElement.lang = htmlLangFor(locale, script)
    if (!conversionActive(locale, script)) return
    let cancelled = false
    let stop = () => {}
    void loadScriptConverter().then((convert) => {
      if (cancelled) return
      const real = createScriptDom({ convert })
      real.start()
      stop = () => real.stop()
    }).catch(() => { /* 字典載入失敗：維持簡體顯示，不影響功能 */ })
    return () => { cancelled = true; stop() }
  }, [locale, script])

  const setScript = useCallback((next: ChineseScript) => {
    writeStoredScript(next)
    setScriptState(next)
  }, [])

  const setLocale = useCallback((next: Locale) => {
    applyLocale(next, true)
    setLocaleState(next)
  }, [])

  const t = useCallback<TFunction>(
    (path, vars) => {
      const raw = lookupMessage(m, path)
      if (!raw) return path
      return interpolate(raw, vars)
    },
    [m],
  )

  const value = useMemo(() => ({ locale, setLocale, script, setScript, t, m }), [locale, setLocale, script, setScript, t, m])

  return <I18nContext.Provider value={value}>{children}</I18nContext.Provider>
}

export function useI18n(): I18nValue {
  const ctx = useContext(I18nContext)
  if (!ctx) throw new Error('useI18n must be used within I18nProvider')
  return ctx
}
