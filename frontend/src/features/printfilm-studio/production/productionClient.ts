/** 正式環境的 Production API 實例：帶登入 token，錯誤保留後端機器碼；402 沿用全站計費提示。 */
import { createJsonRequester } from '../../../api/client'
import { notifyBillingErrorIfNeeded } from '../../../lib/billingError'
import { reportStudioUnauthorized, STUDIO_SESSION_EXPIRED } from '../workspaceAccess'
import { createProductionApi, productionErrorFromResponse } from './productionApi'

const jsonRequest = createJsonRequester((response, detail) => {
  const error = productionErrorFromResponse(response.status, detail, response.statusText)
  notifyBillingErrorIfNeeded(response.status, error.message)
  throw error
})

export const productionApi = createProductionApi(async <T,>(path: string, init?: RequestInit) => {
  const token = localStorage.getItem('token')
  try { return await jsonRequest<T>(path, init) }
  catch (cause) {
    reportStudioUnauthorized(cause, token, () => localStorage.getItem('token'), () => window.dispatchEvent(new Event(STUDIO_SESSION_EXPIRED)))
    throw cause
  }
})
