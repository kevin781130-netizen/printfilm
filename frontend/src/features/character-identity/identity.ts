export type Role = { id: number; name?: string | null; project_id: number }
export type Look = {
  look_revision: number
  status: 'REVIEW_REQUIRED' | 'LOCKED'
  canonical_sheet: { asset_id: number; layout: 'front_left_right' | 'front_side_back'; sha256: string }
  appearance: string
  style: string
  costume: string
}
export type Target = { kind: 'canvas'; project_id: number; node_id: string; document_version: number }
  | { kind: 'short'; project_id: number; shot_id: number; shot_version: number }
export type Identity = {
  revision: number
  character_id?: string
  looks?: Record<string, Look[]>
  locked_revisions?: Record<string, number | null>
  bindings?: { look_id: string; look_revision: number; target: Target; stale: boolean }[]
  receipt?: { look_id: string; look_revision: number }
}

/** 按目标类型组装 KNIFE 02 绑定命令。 */
export function bindCommand(t: Target) {
  return t.kind === 'short'
    ? { action: 'bind_short', short_project_id: t.project_id, shot_id: t.shot_id, shot_version: t.shot_version }
    : { action: 'bind_canvas', node_id: t.node_id, document_version: t.document_version }
}

/** 取某一节点或镜头的最后一次绑定，并按当前目标版本判断过期。 */
export function bindingsAt(state: Identity, target: Target) {
  return (state.bindings ?? []).flatMap(b => {
    const t = b.target
    if (t.project_id !== target.project_id) return []
    if (t.kind === 'canvas' && target.kind === 'canvas' && t.node_id === target.node_id)
      return [{ ...b, stale: b.stale || t.document_version !== target.document_version }]
    if (t.kind === 'short' && target.kind === 'short' && t.shot_id === target.shot_id)
      return [{ ...b, stale: b.stale || t.shot_version !== target.shot_version }]
    return []
  }).filter((_, i, all) => i === all.length - 1)
}

/** 角色卡摘要：各造型的锁定版与待确认版。 */
export function identityLabel(state?: Identity) {
  if (!state) return '状态未知'
  return Object.entries(state.looks ?? {}).map(([id, history], i) => {
    const locked = state.locked_revisions?.[id]
    const review = history.at(-1)?.status === 'REVIEW_REQUIRED'
    return '造型 ' + (i + 1) + (locked ? ' · R' + locked + ' 已锁定' : '') + (review ? ' · R' + history.length + ' 待确认' : '')
  }).join(' / ') || '未定型'
}

/** 三视图专用提示词模板，只要求单张整图。 */
export function sheetPrompt(name: string, appearance: string, costume: string, style: string) {
  return [
    '仅输出一张横向三栏角色设定图。从左至右为正面、左侧面、右侧面，全身从头到脚完整，三栏互不重叠。',
    '同一人物、相同服装、发型、身体比例和画风。中性表情，均匀光线，简洁纯色背景，无文字、水印、装饰。',
    '角色 ' + name, '外观 ' + appearance, '服装 ' + costume, '画风 ' + style,
  ].join('\n')
}

/** 与后端一致的母版前置校验；后端仍会重新校验。 */
export function validateSheet(type: string, size: number, width: number, height: number) {
  if (!['image/png', 'image/jpeg', 'image/webp'].includes(type)) throw new Error('请选择 PNG、JPEG 或 WebP 静态图片')
  if (!size || size > 20 * 1024 * 1024) throw new Error('图片不能为空或超过 20 MiB')
  if (width <= height || height < 1 || width * height > 40000000) throw new Error('请选择不超过 4000 万像素的横向整图')
}

type Binding = NonNullable<Identity['bindings']>[number]

/** 同一目标只取最后一次绑定，用于换版影响清单；历史快照仍由后端保留。 */
export function latestBindings(state: Identity, look: string) {
  const latest = new Map<string, Binding>()
  for (const item of state.bindings ?? []) {
    const t = item.target
    latest.set(t.kind === 'canvas' ? 'canvas:' + t.node_id : 'short:' + t.project_id + ':' + t.shot_id, item)
  }
  return [...latest.values()].filter(item => item.look_id === look)
}

/** 绑定是否仍可直接沿用：换版、目标改动均需人工核对。 */
export function bindingStatus(state: Identity, binding: Pick<Binding, 'look_id' | 'look_revision' | 'stale'>) {
  const locked = state.locked_revisions?.[binding.look_id]
  if (locked && locked > binding.look_revision) return { tone: 'outdated', text: '已有 R' + locked + '，需更新' } as const
  if (binding.stale) return { tone: 'review', text: '引用待复核' } as const
  return { tone: 'locked', text: '已锁定' } as const
}

/** 造型在界面中的稳定序号，与角色定型对话框一致。 */
export function lookLabel(state: Identity, look: string) {
  return '造型 ' + (Object.keys(state.looks ?? {}).indexOf(look) + 1)
}

/** 引用目标的可读名称。 */
export function targetLabel(t: Target) {
  return t.kind === 'canvas' ? '画布 / 分镜 ' + t.node_id : '短片 #' + t.project_id + ' 镜头 #' + t.shot_id
}
