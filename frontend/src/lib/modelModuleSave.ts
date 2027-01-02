/**
 * W4364：模型頁「儲存此模組」的狀態判定與失敗說明（純函式）。
 * 一次儲存分三步：model-selection PUT → lora-settings PUT（細項）→ 兩者讀回比對；失敗時要講清楚哪一步、後端回了什麼。
 */
export type ModuleSaveState = 'unavailable' | 'saving' | 'error' | 'dirty' | 'unset' | 'saved'
export type SaveStep = 'model' | 'details' | 'readback'

export const SAVE_STATE_LABEL: Record<ModuleSaveState, string> = {
  unavailable: '無法儲存', saving: '儲存中…', error: '儲存失敗', dirty: '未儲存', unset: '尚未設定', saved: '已儲存',
}

export function moduleSaveState(s: {
  backendReady: boolean; saving: boolean; error: string | null; draft: boolean; selected: boolean
  detailsMatch: boolean; detailsNeverSaved: boolean; detailsAtDefault: boolean
}): ModuleSaveState {
  if (!s.backendReady) return 'unavailable'
  if (s.saving) return 'saving'
  if (s.error) return 'error'
  if (s.draft) return 'dirty'
  // 細項從沒存過、畫面也還是預設值：沒有東西要存，視同一致（否則一打開就滿頁「未儲存」）。
  const detailsOk = s.detailsMatch || (s.detailsNeverSaved && s.detailsAtDefault)
  if (!detailsOk) return 'dirty'
  return s.selected ? 'saved' : 'unset'
}

const httpPart = (cause: unknown) => {
  const status = (cause as { status?: number } | null)?.status
  const msg = cause instanceof Error ? cause.message.trim() : ''
  return [status ? `HTTP ${status}` : '', msg].filter(Boolean).join('：')
}

export function describeSaveError(e: { step: SaveStep; cause: unknown; modelWritten: boolean; mismatch?: string[] }): string {
  const status = (e.cause as { status?: number } | null)?.status
  if (e.step === 'readback') return `已送出，但讀回的設定與畫面不一致（${(e.mismatch ?? []).join('、') || '未知欄位'}）。請按重試；仍不一致請回報。`
  if (!status && e.cause instanceof TypeError) return `連不到後端（${e.step === 'model' ? '模型選擇' : '細項設定'}未送達）。確認後端在執行後按重試。`
  if (e.step === 'model') {
    if (status === 409) return '其他分頁或程序剛改過模型設定，已重新讀取最新版本，請按重試。'
    return `模型選擇儲存失敗（${httpPart(e.cause) || '未知錯誤'}）。按重試。`
  }
  const head = e.modelWritten ? '模型選擇已寫入，但細項設定（LoRA、比例、文字模型名）' : '細項設定（LoRA、比例、文字模型名）'
  const hint = status === 422 ? '後端拒收這組欄位；若後端程式剛更新而尚未重啟，請重啟後端後按重試。' : '按重試。'
  return `${head}儲存失敗（${httpPart(e.cause) || '未知錯誤'}）。${hint}`
}
