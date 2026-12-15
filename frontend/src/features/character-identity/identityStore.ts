/** 角色身份的会话内只读镜像。真相始终在后端；不写 localStorage，换账号即清空。 */
import { useEffect, useSyncExternalStore } from 'react'
import { dramaApi } from '../../api/drama'
import { createIdentityCache } from './identityCache'

const cache = createIdentityCache({
  load: id => dramaApi.identity(id),
  owner: () => localStorage.getItem('token'),
})

/** 写入成功后立即同步到所有入口。 */
export const publishIdentity = cache.publish
/** 强制重新读取，供错误重试使用。 */
export const refreshIdentity = cache.refresh

/** 是否有任一角色存在生效绑定；用于决定生成前是否必须先保存画布。 */
export function hasBindings(ids: number[]) {
  return ids.some(id => cache.get(id)?.state?.bindings?.some(item => !item.stale))
}

/** 订阅缓存；返回值按角色资产编号读取，未读取时为 undefined。 */
export function useIdentityMap() {
  useSyncExternalStore(cache.subscribe, cache.version)
  return cache.get
}

/** 进入页面时读取一组角色身份，限流并合并重复请求。 */
export function useLoadIdentities(ids: number[]) {
  const key = [...new Set(ids)].sort((a, b) => a - b).join(',')
  useEffect(() => { for (const id of key.split(',').filter(Boolean)) cache.ensure(Number(id)) }, [key])
}
