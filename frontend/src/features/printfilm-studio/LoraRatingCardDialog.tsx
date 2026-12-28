import { useEffect, useState } from 'react'
import type { LoraRatingCard, LoraRatingCardConfirmed } from '../../api/loraRatingCards'
import { RATING_CHOICES, buildAnswers, canConfirm, grantFromConfirmed, initDraft, setChecked, setRating, type Draft, type LoraGrant } from './loraRatingCardLogic'

/** API 以 props 注入（對應 src/api/loraRatingCards.ts 的 open／confirm／cancel），元件本身不發任何請求。 */
export type LoraRatingCardApi = {
  open: (ids: string[]) => Promise<LoraRatingCard>
  confirm: (cardId: string, items: NonNullable<ReturnType<typeof buildAnswers>>) => Promise<LoraRatingCardConfirmed>
  cancel: (cardId: string) => Promise<unknown>
}

const errorText = (error: unknown): string => {
  const e = error as { code?: unknown; message?: unknown }
  return `${typeof e?.code === 'string' ? `${e.code}：` : ''}${typeof e?.message === 'string' ? e.message : '分級確認失敗'}`
}

/** restricted LoRA 分級確認卡：逐項勾選＋選擇分級，全部完成才可按「確認」；取消不寫入。
 *  確認成功後把授權（allow_restricted＋restricted_ack_ids）交給 onGranted，由生成流程帶入 runStudioTool。 */
export function LoraRatingCardDialog({ ids, api, onGranted, onClose }: {
  ids: string[]; api: LoraRatingCardApi; onGranted: (grant: LoraGrant) => void; onClose: () => void
}) {
  const [card, setCard] = useState<LoraRatingCard | null>(null)
  const [draft, setDraft] = useState<Draft>({})
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    let alive = true
    api.open(ids).then((opened) => { if (alive) { setCard(opened); setDraft(initDraft(opened)) } },
      (e) => { if (alive) setError(errorText(e)) })
    return () => { alive = false }
  }, [api, ids])

  const ready = !!card && canConfirm(card, draft) && !busy

  async function confirm() {
    const answers = card ? buildAnswers(card, draft) : null
    if (!card || !answers) { setError('請逐項勾選並選擇分級'); return }
    setBusy(true); setError('')
    try {
      const grant = grantFromConfirmed(await api.confirm(card.card_id, answers), ids)
      if (!grant) { setError('後端回應無效，未取得授權'); return }
      onGranted(grant)
    } catch (e) { setError(errorText(e)) } finally { setBusy(false) }
  }

  async function cancel() {
    setBusy(true)
    try { if (card) await api.cancel(card.card_id) } catch { /* 取消失敗也不授權；卡片會逾時 */ } finally { setBusy(false); onClose() }
  }

  return (
    <div className="pf-lora-rating-card" role="dialog" aria-label="LoRA 分級確認">
      <p>以下 LoRA 為受限內容。請逐項勾選確認並選擇分級；確認後才會建立授權紀錄，取消則不寫入且維持拒絕。</p>
      {card?.items.map((item) => (
        <article key={item.id} data-testid={`rating-${item.id}`}>
          <label>
            <input type="checkbox" checked={draft[item.id]?.checked === true} aria-label={`確認 ${item.name}`}
              onChange={(event) => setDraft((d) => setChecked(d, item.id, event.target.checked))} />
            <b>{item.name}</b> <small>{item.id} · {item.sha256.slice(0, 12)}</small>
          </label>
          <select value={draft[item.id]?.content_rating ?? ''} aria-label={`${item.name} 分級`}
            onChange={(event) => setDraft((d) => setRating(d, item.id, event.target.value))}>
            <option value="">請選擇分級</option>
            {RATING_CHOICES.filter((r) => item.rating_choices.includes(r)).map((r) => <option key={r} value={r}>{r}</option>)}
          </select>
        </article>
      ))}
      {error ? <p role="alert">{error}</p> : null}
      <button type="button" disabled={!ready} onClick={confirm}>確認</button>
      <button type="button" disabled={busy} onClick={cancel}>取消</button>
    </div>
  )
}
