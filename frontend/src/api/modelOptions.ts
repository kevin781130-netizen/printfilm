/** 模型自選 REST 層（對齊後端 GET model-options / PUT model-selection）。
 *  放在 src/api/：導演台目錄守衛禁止功能目錄內出現寫入呼叫。 */
import { createJsonRequester } from './client'
import { parseModelOverview, type ModelOverview } from '../lib/modelOptions'

const request = createJsonRequester()

export class ModelOptionsApiError extends Error {}

const base = (projectId: number) => `/api/projects/${encodeURIComponent(String(projectId))}`

/** 後端 PUT /model-selection 收單值或清單（主模型在前）；複選整個清單送後端同步，不使用 localStorage。 */

export async function fetchModelOptions(projectId: number): Promise<ModelOverview> {
  const parsed = parseModelOverview(await request<unknown>(`${base(projectId)}/model-options`))
  if (!parsed) throw new ModelOptionsApiError('MODEL_OPTIONS_UNRECOGNIZED')
  return parsed
}

/** optionIds 可為單一 id 或清單（複選，主模型在前）；一律以清單送後端。 */
export async function saveModelSelection(
  projectId: number,
  capability: string,
  optionIds: string | string[],
  expectedRevision: number,
): Promise<ModelOverview> {
  const ids = Array.isArray(optionIds) ? optionIds : [optionIds]
  if (!ids.length || ids.some((id) => typeof id !== 'string' || !id)) throw new ModelOptionsApiError('MODEL_SELECTION_EMPTY')
  const parsed = parseModelOverview(
    await request<unknown>(`${base(projectId)}/model-selection`, {
      method: 'PUT',
      body: JSON.stringify({ selection: { [capability]: [...new Set(ids)] }, expected_revision: expectedRevision }),
    }),
  )
  if (!parsed) throw new ModelOptionsApiError('MODEL_OPTIONS_UNRECOGNIZED')
  return parsed
}