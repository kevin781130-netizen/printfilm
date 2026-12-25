/** 人類確認卡狀態純解析（唯讀；不發任何寫入請求）。 */

export type ConfirmationCardStatusView = {
  cardId: string
  status: string
  operation: string
  expiresAt: string | null
}

const asRecord = (value: unknown): Record<string, unknown> | null =>
  value !== null && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null

/** 解析 GET /confirmation-cards/{id} 回應；結構不符回 null（不猜狀態）。 */
export function parseConfirmationCardStatus(raw: unknown): ConfirmationCardStatusView | null {
  const record = asRecord(raw)
  if (!record) return null
  const cardId = record.card_id
  const status = record.status
  if (typeof cardId !== 'string' || !cardId || typeof status !== 'string' || !status) return null
  return {
    cardId,
    status,
    operation: typeof record.operation === 'string' ? record.operation : '',
    expiresAt: typeof record.expires_at === 'string' ? record.expires_at : null,
  }
}

/** 後端尚無可列出的確認卡端點：未傳 card_id 時面板顯示誠實的空狀態，不虛構卡片。 */
export function confirmationCardEmptyText(): string {
  return '尚無待核准確認卡——生成前由系統建立卡片，人類核准後才可派發。'
}
