/** H3 S2 P3-2-C：restricted LoRA 分級確認卡 REST 客戶端（僅本機；後端最終裁決）。
 *
 *  目前沒有對應的 UI 元件：本模組只提供型別化呼叫，勾選／分級畫面尚未接線。
 *  放在 src/api/：director-console 目錄守衛禁止功能目錄內出現寫入呼叫。
 */
import { createJsonRequester } from './client'

export class LoraRatingCardError extends Error {
  code: string
  status: number

  constructor(message: string, code: string, status: number) {
    super(message)
    this.name = 'LoraRatingCardError'
    this.code = code
    this.status = status
  }
}

const jsonRequest = createJsonRequester((response, detail) => {
  const d = detail as { code?: unknown; message?: unknown } | null | undefined
  const known = d && typeof d === 'object'
  throw new LoraRatingCardError(
    String(known && d.message ? d.message : '分級確認卡請求失敗'),
    String(known && d.code ? d.code : `HTTP_${response.status}`),
    response.status,
  )
})

export type ContentRating = 'general' | 'sensitive' | 'nsfw'
export type LoraRatingCardItem = { id: string; name: string; sha256: string; rating_choices: ContentRating[] }
export type LoraRatingCard = { card_id: string; state: 'pending'; items: LoraRatingCardItem[] }
/** checked 必須是明確的 true、content_rating 必須由使用者逐項選定；任何一項缺漏後端就整張拒絕。 */
export type LoraRatingCardAnswer = { id: string; checked: boolean; content_rating: ContentRating }
export type LoraRatingCardConfirmed = {
  status: 'confirmed'
  card_id: string
  allow_restricted: true
  restricted_ack_ids: string[]
  recorded: Array<{ id: string; sha256: string; content_rating: ContentRating; decided_at: string; rating_decision_id: string }>
}

const BASE = '/api/lora/rating-cards'

export function openLoraRatingCard(ids: string[]): Promise<LoraRatingCard> {
  return jsonRequest<LoraRatingCard>(BASE, { method: 'POST', body: JSON.stringify({ ids }) })
}

export function confirmLoraRatingCard(cardId: string, items: LoraRatingCardAnswer[]): Promise<LoraRatingCardConfirmed> {
  return jsonRequest<LoraRatingCardConfirmed>(`${BASE}/${encodeURIComponent(cardId)}/confirm`, {
    method: 'POST',
    body: JSON.stringify({ items }),
  })
}

export function cancelLoraRatingCard(cardId: string): Promise<{ status: 'cancelled'; card_id: string }> {
  return jsonRequest(`${BASE}/${encodeURIComponent(cardId)}/cancel`, { method: 'POST', body: JSON.stringify({}) })
}
