import { useEffect, useState } from 'react'
import { ShieldCheck } from 'lucide-react'
import { cardsUrl } from './turnaroundWire'
import {
  confirmationCardEmptyText,
  parseConfirmationCardStatus,
  type ConfirmationCardStatusView,
} from './confirmationCardStatus'

type Props = {
  projectId: number | null
  /** 目前待查確認卡 id；未傳時只顯示空狀態（後端無列出端點，不虛構）。 */
  cardId?: string | null
}

/**
 * 人類確認卡面板（唯讀）：只以 GET 查看既有卡狀態，不建卡、不核准、不簽發 token。
 * 核准仍只經人類 REST 流程；本面板不承載任何寫入呼叫。
 */
export default function ConfirmationCardPanel({ projectId, cardId }: Props) {
  const [view, setView] = useState<ConfirmationCardStatusView | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (!projectId || !cardId) {
      setView(null)
      setError(null)
      return
    }
    let cancelled = false
    fetch(`${cardsUrl(projectId)}/${encodeURIComponent(cardId)}`)
      .then(async (response) => {
        if (!response.ok) throw new Error(`HTTP_${response.status}`)
        return parseConfirmationCardStatus(await response.json())
      })
      .then((parsed) => {
        if (cancelled) return
        if (!parsed) setError('確認卡狀態無法辨識')
        else setView(parsed)
      })
      .catch(() => {
        if (!cancelled) setError('確認卡讀取失敗，請稍後再試')
      })
    return () => {
      cancelled = true
    }
  }, [projectId, cardId])

  return (
    <section className="pf-card dc-confirmation-card" aria-label="人類確認卡">
      <div className="pf-section-head">
        <h2>
          <ShieldCheck size={18} aria-hidden /> 人類確認卡
        </h2>
        <p>生成前的人類核准關卡；未核准絕不入列生成。</p>
      </div>
      {error ? (
        <p className="dc-hint" role="alert">
          {error}
        </p>
      ) : view ? (
        <p className="dc-lock-state" role="status">
          卡片 {view.cardId} · 狀態 {view.status}
          {view.operation ? ` · 操作 ${view.operation}` : ''}
          {view.expiresAt ? ` · 到期 ${view.expiresAt}` : ''}
        </p>
      ) : (
        <p className="dc-hint">{confirmationCardEmptyText()}</p>
      )}
    </section>
  )
}
