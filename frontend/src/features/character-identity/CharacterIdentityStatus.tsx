import { lazy, Suspense, useContext, useState } from 'react'
import { UserRoundCheck } from 'lucide-react'
import { IdentityScopeContext } from './IdentityScope'
import { useMediaModelsCatalog } from '../../hooks/useMediaModelsCatalog'
import { bindingsAt, bindingStatus, identityLabel, lookLabel, referenceNotices, type Role, type Target } from './identity'
import { refreshIdentity, useIdentityMap } from './identityStore'
import './identity.css'

const Dialog = lazy(() => import('./CharacterIdentityDialog').then(module => ({ default: module.CharacterIdentityDialog })))
type Generation = { model?: string; resolution?: string }

/** 角色卡入口：显示服务端定型状态并打开共用对话框。 */
export function RoleIdentity({ role, writable = true, className = 'pf-btn pf-btn-sm', target, prepare, ...generation }: Generation & {
  role: Role; writable?: boolean; className?: string; target?: Target; prepare?: (target: Target) => Promise<Target>
}) {
  const [open, setOpen] = useState(false)
  const entry = useIdentityMap()(role.id)
  const label = entry?.state ? identityLabel(entry.state) : entry?.error ? entry.status === 404 ? '仅项目所有者可管理' : '读取失败，点击重试' : '读取中…'
  return <span className="ci-entry nodrag nopan">
    <button type="button" className={className} title={entry?.error || label} disabled={entry?.status === 404}
      aria-label={'角色定型 ' + (role.name || role.id) + '：' + label}
      onClick={event => { event.stopPropagation(); if (entry?.error) void refreshIdentity(role.id); else setOpen(true) }}>
      <UserRoundCheck size={14} aria-hidden="true" />角色定型
    </button>
    <small data-identity-role={role.id}>{label}</small>
    {open && <Suspense fallback={null}><Dialog role={role} writable={writable} target={target} prepare={prepare} {...generation} close={() => setOpen(false)} /></Suspense>}
  </span>
}

/** 已绑定角色时提示所选模型能否接收母版，避免提交后才发现。 */
function ReferenceSupport({ models }: { models: (string | null | undefined)[] }) {
  const catalog = useMediaModelsCatalog()
  return referenceNotices([...(catalog?.image_models ?? []), ...(catalog?.video_models ?? [])], models).map(item =>
    <small key={item.id} role="note" className={'ci-support' + (item.blocked ? ' is-blocked' : '')}>{item.text}</small>)
}

/** 镜头或节点的角色造型：列出各角色当前绑定，可打开同一对话框新增或更新。 */
export function TargetIdentity({ target, picker = true, models = [] }: { target: Target; picker?: boolean; models?: (string | null | undefined)[] }) {
  const scope = useContext(IdentityScopeContext)
  const identity = useIdentityMap()
  const [role, setRole] = useState<Role>()
  if (!scope) return null
  const bound = scope.roles.flatMap(item => {
    const state = identity(item.id)?.state
    return state ? bindingsAt(state, target).map(binding => ({ role: item, state, binding })) : []
  })
  const failed = scope.roles.filter(item => { const entry = identity(item.id); return entry?.error && entry.status !== 404 })
  const usable = scope.roles.filter(item => identity(item.id)?.status !== 404)
  if (!picker && !bound.length) return null
  return <div className="ci-target nodrag nopan" onClick={event => event.stopPropagation()}>
    {bound.map(({ role: item, state, binding }) => {
      const status = bindingStatus(state, binding)
      return <button type="button" key={item.id} className={'ci-chip is-' + status.tone} onClick={() => setRole(item)}>
        {item.name || '角色 #' + item.id} · {lookLabel(state, binding.look_id)} R{binding.look_revision}<em>{status.text}</em>
      </button>
    })}
    {picker && (scope.error ? <button type="button" className="ci-chip" onClick={scope.retry}>角色加载失败，重试</button>
      : failed.length ? <button type="button" className="ci-chip" onClick={() => failed.forEach(item => void refreshIdentity(item.id))}>{failed.length} 个角色读取失败，重试</button>
        : scope.loading ? <small role="status">读取角色…</small>
          : !usable.length ? <small>暂无可用角色，请先在漫剧项目资产库创建</small>
            : scope.writable && <select aria-label="绑定角色造型" value="" onChange={event => setRole(usable.find(item => item.id === Number(event.target.value)))}>
              <option value="">{bound.length ? '更换或添加角色造型…' : '绑定角色造型…'}</option>
              {usable.map(item => <option key={item.id} value={item.id}>{item.name || '角色'} #{item.id}</option>)}
            </select>)}
    {bound.length > 0 && models.some(Boolean) && <ReferenceSupport models={models} />}
    {role && <Suspense fallback={null}><Dialog role={role} writable={scope.writable} target={target} prepare={scope.prepare} model={scope.model} close={() => setRole(undefined)} /></Suspense>}
  </div>
}

/** 画布节点：角色素材节点显示自身定型，其他节点只显示已绑定造型。 */
export function NodeIdentity({ nodeId, assetId, character = false, picker = false, model }: { nodeId: string; assetId?: unknown; character?: boolean; picker?: boolean; model?: unknown }) {
  const scope = useContext(IdentityScopeContext)
  if (!scope?.canvas) return null
  const target: Target = { kind: 'canvas', project_id: scope.canvas.projectId, node_id: nodeId, document_version: scope.canvas.version }
  const own = scope.roles.find(role => role.id === assetId)
  return <>
    {own && <RoleIdentity role={own} writable={scope.writable} target={target} prepare={scope.prepare} model={scope.model} className="ci-chip" />}
    <TargetIdentity target={target} picker={picker || character && !own} models={typeof model === 'string' ? [model] : []} />
  </>
}

/** 分镜卡片内的只读造型文字；卡片本身是按钮，因此不放交互控件。 */
export function BoundLooks({ nodeId }: { nodeId: string }) {
  const scope = useContext(IdentityScopeContext)
  const identity = useIdentityMap()
  if (!scope?.canvas) return null
  const target: Target = { kind: 'canvas', project_id: scope.canvas.projectId, node_id: nodeId, document_version: scope.canvas.version }
  const text = scope.roles.flatMap(role => {
    const state = identity(role.id)?.state
    return state ? bindingsAt(state, target).map(binding => (role.name || '角色 #' + role.id) + ' · ' + lookLabel(state, binding.look_id) + ' R' + binding.look_revision + ' · ' + bindingStatus(state, binding).text) : []
  })
  return text.length ? <small>{text.join(' / ')}</small> : null
}

/** 产线角色资产没有角色资产外键，仅以画布节点 asset:{id} 的显式绑定作为依据，不猜测同名映射。 */
export function ProductionIdentity({ asset, version }: { asset: { asset_id: string; kind: string }; version: number }) {
  const scope = useContext(IdentityScopeContext)
  if (asset.kind !== 'character' || !scope?.canvas) return null
  return <TargetIdentity target={{ kind: 'canvas', project_id: scope.canvas.projectId, node_id: 'asset:' + asset.asset_id, document_version: version }} />
}
