// H3 S2 P3-2-C：restricted LoRA 分級確認卡的純函數（前端只做「先擋一道」；後端仍是最終裁決）。
import type { ContentRating, LoraRatingCard, LoraRatingCardAnswer } from '../../api/loraRatingCards'

export const RATING_CHOICES = ['general', 'sensitive', 'nsfw'] as const

export type DraftItem = { checked: boolean; content_rating: ContentRating | '' }
export type Draft = Record<string, DraftItem>
export type LoraGrant = { allowRestricted: true; restrictedAckIds: string[] }

const isRating = (value: unknown): value is ContentRating => typeof value === 'string' && (RATING_CHOICES as readonly string[]).includes(value)

/** 初始草稿：全部未勾、未選分級。 */
export function initDraft(card: LoraRatingCard): Draft {
  return Object.fromEntries(card.items.map((item) => [item.id, { checked: false, content_rating: '' as const }]))
}

export const setChecked = (draft: Draft, id: string, checked: boolean): Draft => ({
  ...draft,
  [id]: { content_rating: draft[id]?.content_rating ?? '', checked },
})

export const setRating = (draft: Draft, id: string, rating: unknown): Draft => ({
  ...draft,
  [id]: { checked: draft[id]?.checked ?? false, content_rating: isRating(rating) ? rating : '' },
})

/** 每一項都必須明確勾選（=== true）且分級在列舉內；空卡不可送。 */
export function canConfirm(card: LoraRatingCard, draft: Draft): boolean {
  if (!card.items.length) return false
  return card.items.every((item) => {
    const d = draft[item.id]
    return !!d && d.checked === true && isRating(d.content_rating)
  })
}

/** 未通過 canConfirm 一律回 null（前端拒送）。 */
export function buildAnswers(card: LoraRatingCard, draft: Draft): LoraRatingCardAnswer[] | null {
  if (!canConfirm(card, draft)) return null
  return card.items.map((item) => ({ id: item.id, checked: true, content_rating: draft[item.id].content_rating as ContentRating }))
}

/** 只有 confirm 結果嚴格有效（allow_restricted 真 true、ack ids 為非空字串陣列）才轉成生成授權；否則 null＝維持拒絕。
 *  帶入 expectedIds（伺服器查詢出的 restricted id）時，ack 集合必須與其完全一致（不多、不少、不重複），否則一律拒絕。 */
export function grantFromConfirmed(result: unknown, expectedIds?: readonly string[]): LoraGrant | null {
  if (!result || typeof result !== 'object') return null
  const r = result as { status?: unknown; allow_restricted?: unknown; restricted_ack_ids?: unknown }
  if (r.status !== 'confirmed' || r.allow_restricted !== true) return null
  const ids = r.restricted_ack_ids
  if (!Array.isArray(ids) || !ids.length || !ids.every((i) => typeof i === 'string' && i.length > 0)) return null
  if (expectedIds !== undefined) {
    const expected = new Set(expectedIds)
    const acked = new Set<string>(ids)
    if (!expected.size || acked.size !== ids.length || expected.size !== acked.size || ![...expected].every((id) => acked.has(id))) return null
  }
  return { allowRestricted: true, restrictedAckIds: [...ids] }
}

/** 授權是否涵蓋所有被選用的 restricted id（選擇變動後須重新確認）。 */
export function grantCovers(grant: LoraGrant | null, restrictedIds: string[]): boolean {
  if (!restrictedIds.length) return true
  return !!grant && restrictedIds.every((id) => grant.restrictedAckIds.includes(id))
}
