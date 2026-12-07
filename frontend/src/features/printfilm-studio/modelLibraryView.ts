import type { ModelLibraryModel } from './api'

export type ModelLibraryCategory = 'all' | 'image' | 'video' | 'audio' | 'llm' | '3d'

export function modelMatchesCategory(model: Pick<ModelLibraryModel, 'capabilities'>, category: ModelLibraryCategory): boolean {
  if (category === 'all') return true
  const capabilities = new Set(model.capabilities)
  if (category === 'image') return capabilities.has('image') || capabilities.has('vision')
  if (category === 'llm') return capabilities.has('llm') || capabilities.has('text')
  return capabilities.has(category)
}

export function filterModelLibraryModels(
  models: ModelLibraryModel[],
  category: ModelLibraryCategory,
  query: string,
): ModelLibraryModel[] {
  const needle = query.trim().toLocaleLowerCase()
  return models.filter(model => modelMatchesCategory(model, category) && (!needle || [
    model.id, model.name, model.version, model.family, model.architecture,
    ...model.capabilities, ...model.components.map(component => component.id),
  ].some(value => value.toLocaleLowerCase().includes(needle))))
}
