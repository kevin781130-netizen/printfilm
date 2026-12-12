// Shared in-memory model-library request cache for the Studio workspace.
import { printfilmStudioApi } from './api'
import type { ModelLibraryCatalog } from './api'

const CACHE_MS = 30_000
let cached: ModelLibraryCatalog | null = null
let cachedAt = 0
let pending: Promise<ModelLibraryCatalog> | null = null
let generation = 0

export async function getModelLibraryCatalog(force = false): Promise<ModelLibraryCatalog> {
  if (!force && cached && Date.now() - cachedAt < CACHE_MS) return cached
  if (!force && pending) return pending

  const request = printfilmStudioApi.modelLibrary()
  const currentGeneration = ++generation
  pending = request
  try {
    const result = await request
    if (currentGeneration === generation) {
      cached = result
      cachedAt = Date.now()
    }
    if (currentGeneration !== generation) throw new Error("模型目錄已更新，請重新讀取")
    return result
  } finally {
    if (pending === request) pending = null
  }
}

export function invalidateModelLibraryCatalog(): void {
  generation += 1
  cached = null
  cachedAt = 0
  pending = null
}
