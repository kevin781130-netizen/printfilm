/** 模型自選 REST 層（對齊後端 GET model-options / PUT model-selection）。
 *  放在 src/api/：導演台目錄守衛禁止功能目錄內出現寫入呼叫。 */
import { createJsonRequester } from './client'
import { parseModelOverview, selectedIdsOf, type CapabilityKey, type ModelOverview } from '../lib/modelOptions'

const request = createJsonRequester()

export class ModelOptionsApiError extends Error {}

const base = (projectId: number) => `/api/projects/${encodeURIComponent(String(projectId))}`

/** 後端 PUT /model-selection 目前只收單值（能力 → 一個 id）：複選時主模型（第一個）寫後端，
 *  額外模型保存在瀏覽器（localStorage），重新載入時只在主模型仍一致時套回。需要跨裝置共用時再請後端支援清單。 */
const multiKey = (projectId: number) => `pf-model-multi:${projectId}`

function readExtras(projectId: number): Partial<Record<CapabilityKey, string[]>> {
  try {
    const raw = globalThis.localStorage?.getItem(multiKey(projectId))
    const parsed = raw ? JSON.parse(raw) : null
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed : {}
  } catch {
    return {}
  }
}

function writeExtras(projectId: number, capability: string, ids: string[]): void {
  try {
    const next = { ...readExtras(projectId), [capability]: ids }
    globalThis.localStorage?.setItem(multiKey(projectId), JSON.stringify(next))
  } catch {
    /* 瀏覽器不允許儲存時，複選只在本次畫面有效 */
  }
}

/** 把本機保存的額外模型套回 overview：必須和後端主模型一致，且每個 id 都是可用選項。 */
function withLocalExtras(projectId: number, overview: ModelOverview): ModelOverview {
  const stored = readExtras(projectId)
  return {
    ...overview,
    capabilities: overview.capabilities.map((cap) => {
      const ids = stored[cap.capability]
      const valid = Array.isArray(ids) && ids.length > 0 && ids[0] === cap.selected &&
        ids.every((id) => typeof id === 'string' && cap.options.some((opt) => opt.id === id && opt.available))
      return valid ? { ...cap, selectedIds: [...new Set(ids as string[])] } : { ...cap, selectedIds: selectedIdsOf(cap) }
    }),
  }
}

export async function fetchModelOptions(projectId: number): Promise<ModelOverview> {
  const parsed = parseModelOverview(await request<unknown>(`${base(projectId)}/model-options`))
  if (!parsed) throw new ModelOptionsApiError('MODEL_OPTIONS_UNRECOGNIZED')
  return withLocalExtras(projectId, parsed)
}

/** optionIds 可為單一 id 或清單（複選，主模型在前）。 */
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
      body: JSON.stringify({ selection: { [capability]: ids[0] }, expected_revision: expectedRevision }),
    }),
  )
  if (!parsed) throw new ModelOptionsApiError('MODEL_OPTIONS_UNRECOGNIZED')
  writeExtras(projectId, capability, [...new Set(ids)])
  return withLocalExtras(projectId, parsed)
}
