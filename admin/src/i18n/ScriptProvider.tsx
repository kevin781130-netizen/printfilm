import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import { conversionActive, htmlLangFor, readStoredScript, writeStoredScript, type ChineseScript } from "./chineseScript";
import { createScriptDom } from "./scriptDom";
import { loadScriptConverter, preloadScriptConverter } from "./scriptConverter";

/**
 * 管理後台的中文字形切換（與用戶端相同機制）：原始碼文案為簡體，預設以 OpenCC（台灣用語）在顯示時轉為繁體。
 * 只改顯示，不改 API 欄位、模型 ID、路徑或使用者輸入（input／textarea／[data-no-convert]／code 不轉換）。
 */
type ScriptValue = { script: ChineseScript; setScript: (next: ChineseScript) => void };

const ScriptContext = createContext<ScriptValue | null>(null);

// 模組載入即開始下載字典，縮短首屏仍顯示簡體的時間
if (typeof window !== "undefined" && readStoredScript() === "zh-Hant") preloadScriptConverter();

/** 包住整個後台（含登入頁），依偏好啟用繁體轉換。 */
export function ScriptProvider({ children }: { children: ReactNode }) {
  const [script, setScriptState] = useState<ChineseScript>(() => readStoredScript());

  useEffect(() => {
    document.documentElement.lang = htmlLangFor("zh", script);
    if (!conversionActive("zh", script)) return;
    let cancelled = false;
    let stop = () => {};
    void loadScriptConverter().then((convert) => {
      if (cancelled) return;
      const dom = createScriptDom({ convert });
      dom.start();
      stop = () => dom.stop();
    }).catch(() => { /* 字典載入失敗：維持原文顯示，不影響功能 */ });
    return () => { cancelled = true; stop(); };
  }, [script]);

  const setScript = useCallback((next: ChineseScript) => {
    writeStoredScript(next);
    setScriptState(next);
  }, []);

  return <ScriptContext.Provider value={{ script, setScript }}>{children}</ScriptContext.Provider>;
}

/** 取得目前字形與切換函式。 */
export function useChineseScript(): ScriptValue {
  const value = useContext(ScriptContext);
  if (!value) throw new Error("useChineseScript 必須在 ScriptProvider 內使用");
  return value;
}

/** 頂欄的「繁／简」切換按鈕。按鈕文字固定不轉換，讓使用者在兩種模式都能辨識。 */
export function ScriptToggle({ className }: { className?: string }) {
  const { script, setScript } = useChineseScript();
  const next = script === "zh-Hant" ? "zh-Hans" : "zh-Hant";
  const label = script === "zh-Hant" ? "切換為简体中文" : "切换为繁體中文";
  return (
    <button type="button" className={className} title={label} aria-label={label} data-no-convert onClick={() => setScript(next)}>
      {script === "zh-Hant" ? "繁" : "简"}
    </button>
  );
}
