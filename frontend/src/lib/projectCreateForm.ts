import type { ImageStyleId } from './dramaImageStyles'

export type ProjectCreateKind = 'drama' | 'canvas'

/** 作品形态：漫剧（默认）或短剧；后端以项目 params.production_type 保存，仅短剧写入。 */
export type ProductionType = 'drama' | 'short_drama'
export const PRODUCTION_TYPES: { value: ProductionType; label: string; hint: string }[] = [
  { value: 'drama', label: '漫剧', hint: '多集漫画风格剧集' },
  { value: 'short_drama', label: '短剧', hint: '竖屏短剧，节奏更快' },
]

export function normalizeProductionType(value: unknown): ProductionType {
  return value === 'short_drama' ? 'short_drama' : 'drama'
}

/** 创建项目时随请求带上的扩展 params；漫剧不写入，保持与旧项目一致。 */
export function productionParams(type: ProductionType): Record<string, unknown> | undefined {
  return type === 'short_drama' ? { production_type: 'short_drama' } : undefined
}

export type ProjectCreateValues = {
  title: string
  source: string
  description: string
  episodeCount: number
  imageStyleId: ImageStyleId | ''
  productionType: ProductionType
}

export type ProjectCreateDraft = Omit<ProjectCreateValues, 'episodeCount' | 'productionType'> & { episodeCount: string; productionType?: ProductionType }
export type ProjectCreateErrors = Partial<Record<'title' | 'source' | 'description' | 'episodeCount', string>>

/** 与个人和团队创建接口的集数边界保持一致。 */
export const PROJECT_EPISODE_MAX = 120

export type ProjectCreateConstraints = {
  kind: ProjectCreateKind
  titleRequired?: boolean
  titleMaxLength?: number
  sourceMaxLength?: number
}

/** 校验故事、名称与分集规划；自由画布不使用分集和画风参数。 */
export function validateProjectCreate(
  draft: ProjectCreateDraft,
  { kind, titleRequired = false, titleMaxLength = 80, sourceMaxLength = 2000 }: ProjectCreateConstraints,
): { values: ProjectCreateValues; errors: ProjectCreateErrors } {
  const title = draft.title.trim()
  const source = draft.source.trim()
  const description = draft.description.trim()
  const episodeCount = Number(draft.episodeCount)
  const errors: ProjectCreateErrors = {}

  if ((kind === 'canvas' || titleRequired) && !title) errors.title = kind === 'canvas' ? '请填写画布名称' : '请填写项目名称'
  else if (title.length > titleMaxLength) errors.title = `名称请控制在 ${titleMaxLength} 字以内`
  if (description.length > 500) errors.description = '简介请控制在 500 字以内'
  if (kind === 'drama') {
    if (source.length < 20) errors.source = '故事内容至少 20 字，请补充人物、情节或冲突'
    else if (source.length > sourceMaxLength) errors.source = `故事内容请控制在 ${sourceMaxLength} 字以内`
    if (!Number.isInteger(episodeCount) || episodeCount < 1 || episodeCount > PROJECT_EPISODE_MAX) errors.episodeCount = `请输入 1–${PROJECT_EPISODE_MAX} 之间的整数集数`
  }

  return {
    values: { title, source: kind === 'canvas' ? '' : source, description, episodeCount: kind === 'canvas' ? 1 : episodeCount, imageStyleId: kind === 'canvas' ? '' : draft.imageStyleId, productionType: kind === 'canvas' ? 'drama' : normalizeProductionType(draft.productionType) },
    errors,
  }
}
