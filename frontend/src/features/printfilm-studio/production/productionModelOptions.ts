/**
 * Production 面板的影片模型選項（純函式）：資料只來自 modelLibrary API（GET /model-library）。
 * 模型 id／名稱一律取自後端目錄，不寫死任何模型名或檔名路徑，模型庫替換模型後選單自動跟著變。
 */
import type { ModelLibraryCatalog, ModelLibraryModel } from '../api'
import { modelMatchesCategory } from '../modelLibraryView.ts'

export type ProductionModelOption = { id: string; label: string; disabled: boolean; hint: string }

const enabled = (model: ModelLibraryModel) => Boolean(model.configurable ?? model.selectable)

/** 模型庫中具 video 能力的模型；不可選者保留但標 disabled 並附原因。 */
export function productionVideoModelOptions(catalog: ModelLibraryCatalog | null): ProductionModelOption[] {
  return (catalog?.models || [])
    .filter((model) => modelMatchesCategory(model, 'video'))
    .map((model) => ({
      id: model.id,
      label: model.name || model.id,
      disabled: !enabled(model),
      hint: model.dispatchable ? '已驗證' : enabled(model) ? '待實機驗證' : model.selection_blocker || model.dispatch_blocker || '不可選',
    }))
}

/** 目前選擇仍可選就保留；否則落到第一個可選模型；沒有可選模型回空字串（不得送出派發）。 */
export function resolveProductionModelId(current: string, options: ProductionModelOption[]): string {
  if (current && options.some((option) => option.id === current && !option.disabled)) return current
  return options.find((option) => !option.disabled)?.id ?? ''
}
