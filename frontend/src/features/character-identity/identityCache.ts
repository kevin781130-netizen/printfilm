import type { Identity } from './identity'

export type IdentityEntry = { state?: Identity; error?: string; status?: number }
type Options = {
  load: (id: number) => Promise<Identity>
  owner: () => string | null
  now?: () => number
  limit?: number
  ttl?: number
}

/** 可测试的身份缓存：最多 limit 个并发请求，ttl 内不重复读取，旧响应不覆盖新版本。 */
export function createIdentityCache({ load, owner, now = Date.now, limit = 4, ttl = 15000 }: Options) {
  let entries = new Map<number, IdentityEntry & { at: number }>()
  let pending = new Map<number, Promise<void>>()
  let account = owner()
  let version = 0
  let active = 0
  const queue: (() => void)[] = []
  const listeners = new Set<() => void>()

  const changed = () => { version++; listeners.forEach(notify => notify()) }
  /** 登录账号变化后丢弃全部镜像与在途结果。 */
  const checkOwner = () => {
    if (account === owner()) return
    account = owner(); entries = new Map(); pending = new Map()
  }
  const slot = async () => {
    if (active >= limit) await new Promise<void>(resolve => queue.push(resolve))
    active++
  }
  const release = () => { active--; queue.shift()?.() }

  function refresh(id: number): Promise<void> {
    checkOwner()
    const running = pending.get(id)
    if (running) return running
    const requester = account
    const work: Promise<void> = (async () => {
      await slot()
      try {
        const state = await load(id)
        const known = entries.get(id)?.state
        if (requester === owner() && !(known && known.revision > state.revision)) entries.set(id, { state, at: now() })
      } catch (cause) {
        if (requester === owner()) entries.set(id, {
          state: entries.get(id)?.state,
          error: cause instanceof Error ? cause.message : '角色身份读取失败',
          status: (cause as { status?: number })?.status, at: now(),
        })
      } finally {
        release()
      }
    })()
    pending.set(id, work)
    // 仅清除自己的登记，换账号后不误删新请求。
    return work.finally(() => { if (pending.get(id) === work) pending.delete(id); changed() })
  }

  return {
    refresh,
    ensure(id: number) {
      checkOwner()
      const known = entries.get(id)
      if (!known || now() - known.at > ttl) void refresh(id)
    },
    publish(id: number, state: Identity) {
      checkOwner()
      entries.set(id, { state, at: now() }); changed()
    },
    get(id: number): IdentityEntry | undefined { checkOwner(); return entries.get(id) },
    version: () => version,
    subscribe(listener: () => void) { listeners.add(listener); return () => { listeners.delete(listener) } },
  }
}
