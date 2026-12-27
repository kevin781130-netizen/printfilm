import { SLOT_ROLE_LABELS, parseSlotView, slotSummary } from '../../../lib/slotAllocation'

/** H3-4：單鏡 9/3/3 參考槽位分配結果（唯讀；寫入走 PUT reference-bundle）。 */
export function SlotAllocationPanel({ raw }: { raw: unknown }) {
  const view = parseSlotView(raw)
  const a = view.allocation
  return <fieldset className="pf-production-slots" data-slot-status={view.status}>
    <legend>H3 參考槽位（9 圖／3 影／3 音）</legend>
    <p role={view.status === 'invalid' ? 'alert' : undefined} className={view.status === 'invalid' ? 'pf-error' : 'pf-muted'}>{slotSummary(view)}</p>
    {a && <ul>
      {[...a.pictures, ...a.videos, ...a.audios].map((i) => <li key={`${i.kind}:${i.ref}`}>
        {i.kind === 'picture' ? '圖' : i.kind === 'video' ? '影' : '音'}・{SLOT_ROLE_LABELS[i.role] ?? i.role}{i.primary ? '（主角）' : ''}：{i.ref}
      </li>)}
    </ul>}
    {a && a.decision_log.length > 0 && <details><summary>降級決策紀錄（{a.decision_log.length}）</summary>
      <ul>{a.decision_log.map((d) => <li key={`${d.kind}:${d.ref}`}>已砍 {SLOT_ROLE_LABELS[d.role] ?? d.role}：{d.ref}（超出槽位上限）</li>)}</ul>
    </details>}
  </fieldset>
}
