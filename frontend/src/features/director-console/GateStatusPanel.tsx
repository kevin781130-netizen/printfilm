import { CheckCircle2, Lock } from 'lucide-react'
import { blockerText, type GateBlocker } from '../../lib/directorConsole'

type Props = {
  title: string
  blockers: GateBlocker[]
  actionLabel?: string
  actionDisabled?: boolean
  onAction?: () => void
}

/** 閘門狀態：列出尚未滿足的條件；可選一顆明確的人工確認鈕（不會自動確認）。 */
export default function GateStatusPanel({ title, blockers, actionLabel, actionDisabled, onAction }: Props) {
  const ok = blockers.length === 0
  return (
    <section className="pf-card dc-gate" aria-label={title} data-gate-ok={ok ? 'true' : 'false'}>
      <p className={ok ? 'dc-gate-state is-ok' : 'dc-gate-state'}>
        {ok ? <CheckCircle2 size={16} aria-hidden /> : <Lock size={16} aria-hidden />} {title}：{ok ? '已全部確認' : '尚有條件未滿足'}
      </p>
      {!ok && (
        <ul className="dc-gate-list">
          {blockers.map((item) => (
            <li key={item}>{blockerText(item)}</li>
          ))}
        </ul>
      )}
      {actionLabel && onAction && (
        <button type="button" className="pf-btn pf-btn-lime" disabled={actionDisabled} onClick={onAction}>
          {actionLabel}
        </button>
      )}
    </section>
  )
}
