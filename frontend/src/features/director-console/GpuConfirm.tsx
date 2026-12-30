import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { Cpu } from 'lucide-react'

type Ask = { message: string; resolve: (ok: boolean) => void }

/**
 * W4189：GPU 動作的頁內確認框，取代瀏覽器原生確認框。
 * 內嵌瀏覽器或封鎖原生彈窗的環境裡，原生確認框會直接回 false，按鈕看起來就像沒反應。
 * 回傳 [ask, node]：ask(message) 會回傳 Promise<boolean>；node 要放進元件的 JSX（用 portal 掛到 body）。
 */
export function useGpuConfirm(): [(message: string) => Promise<boolean>, ReactNode] {
  const [req, setReq] = useState<Ask | null>(null)
  const ask = useCallback((message: string) => new Promise<boolean>((resolve) => setReq({ message, resolve })), [])
  const answer = (ok: boolean) => { req?.resolve(ok); setReq(null) }
  const node = req && typeof document !== 'undefined' ? createPortal(<GpuConfirmDialog message={req.message} onAnswer={answer} />, document.body) : null
  return [ask, node]
}

function GpuConfirmDialog({ message, onAnswer }: { message: string; onAnswer: (ok: boolean) => void }) {
  const okRef = useRef<HTMLButtonElement>(null)
  useEffect(() => {
    okRef.current?.focus()
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onAnswer(false) }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onAnswer])
  return (
    <div className="dc-confirm-backdrop" onClick={(e) => { if (e.target === e.currentTarget) onAnswer(false) }}>
      <div className="dc-confirm" role="dialog" aria-modal="true" aria-labelledby="dc-confirm-title" data-testid="gpu-confirm">
        <span className="dc-confirm-icon" aria-hidden><Cpu size={20} /></span>
        <h2 id="dc-confirm-title">使用本機 GPU</h2>
        <p>{message}</p>
        <div className="dc-confirm-actions">
          <button type="button" className="dc-confirm-cancel" data-testid="gpu-confirm-cancel" onClick={() => onAnswer(false)}>取消</button>
          <button type="button" ref={okRef} className="dc-confirm-ok" data-testid="gpu-confirm-ok" onClick={() => onAnswer(true)}>確定送出</button>
        </div>
      </div>
    </div>
  )
}

/** 重生成失敗提示：帶上後端回傳的真實原因；拿不到原因時才用通用文字。 */
export function regenErrorText(cause: unknown): string {
  const msg = cause instanceof Error ? cause.message.trim() : typeof cause === 'string' ? cause.trim() : ''
  return msg ? `重生成失敗：${msg}` : '重生成失敗，請稍後再試。'
}
