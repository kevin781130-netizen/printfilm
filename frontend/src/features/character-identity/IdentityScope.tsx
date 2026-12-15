import { createContext, useCallback, useEffect, useMemo, useState, type ReactNode } from 'react'
import { dramaApi } from '../../api/drama'
import type { Role, Target } from './identity'
import { useLoadIdentities } from './identityStore'

/** 当前工作台可绑定的角色范围；三个工作台共用同一后端身份。 */
export type IdentityScopeValue = {
  roles: Role[]
  loading?: boolean
  error?: string
  retry?: () => void
  writable: boolean
  model?: string
  /** 画布需先保存，绑定才能引用服务端已有的文档版本。 */
  prepare?: (target: Target) => Promise<Target>
  /** 画布目标版本；短片不使用。 */
  canvas?: { projectId: number; version: number }
}
export const IdentityScopeContext = createContext<IdentityScopeValue | null>(null)

/** 画布范围：角色来自项目素材库，进入画布即读取身份以支持刷新后恢复。 */
export function CanvasIdentityScope({ value, children }: { value: IdentityScopeValue; children: ReactNode }) {
  useLoadIdentities(value.roles.map(role => role.id))
  return <IdentityScopeContext.Provider value={value}>{children}</IdentityScopeContext.Provider>
}

/** 漫剧分集范围：只提供本项目资产库内的角色。 */
export function DramaIdentityScope({ roles, writable, children }: { roles: Role[]; writable: boolean; children: ReactNode }) {
  useLoadIdentities(roles.map(role => role.id))
  const value = useMemo(() => ({ roles, writable }), [roles, writable])
  return <IdentityScopeContext.Provider value={value}>{children}</IdentityScopeContext.Provider>
}

/** 短片范围：可选本人个人空间漫剧项目内的角色；团队角色由后端拒绝跨范围绑定。 */
export function ShortIdentityScope({ children }: { children: ReactNode }) {
  const [roles, setRoles] = useState<Role[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    let active = true
    setLoading(true); setError('')
    dramaApi.listAssets(undefined, { libraryOnly: true }).then(items => {
      if (active) setRoles(items.filter(item => item.type === 'character').map(({ id, name, project_id }) => ({ id, name, project_id })))
    }).catch(cause => { if (active) setError(cause instanceof Error ? cause.message : '角色加载失败') })
      .finally(() => { if (active) setLoading(false) })
    return () => { active = false }
  }, [attempt])
  useLoadIdentities(roles.map(role => role.id))
  const retry = useCallback(() => setAttempt(value => value + 1), [])
  const value = useMemo(() => ({ roles, loading, error, retry, writable: true }), [roles, loading, error, retry])
  return <IdentityScopeContext.Provider value={value}>{children}</IdentityScopeContext.Provider>
}
