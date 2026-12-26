/** 模型自選 REST 層（對齊後端 GET model-options / PUT model-selection）。
 *  放在 src/api/：導演台目錄守衛禁止功能目錄內出現寫入呼叫。 */
import { createJsonRequester } from './client'
import { parseModelOverview, type ModelOverview } from '../lib/modelOptions'

const request = createJsonRequester()

export class ModelOptionsApiError extends Error {}

const base = (projectId: number) => `/api/projects/${encodeURIComponent(String(projectId))}`

export async function fetchModelOptions(projectId: number): Promise<ModelOverview> {
  const parsed = parseModelOverview(await request<unknown>(`${base(projectId)}/model-options`))
  if (!parsed) throw new ModelOptionsApiError('MODEL_OPTIONS_UNRECOGNIZED')
  return parsed
}

export async function saveModelSelection(
  projectId: number,
  capability: string,
  optionId: string,
  expectedRevision: number,
): Promise<ModelOverview> {
  const parsed = parseModelOverview(
    await request<unknown>(`${base(projectId)}/model-selection`, {
      method: 'PUT',
      body: JSON.stringify({ selection: { [capability]: optionId }, expected_revision: expectedRevision }),
    }),
  )
  if (!parsed) throw new ModelOptionsApiError('MODEL_OPTIONS_UNRECOGNIZED')
  return parsed
}
