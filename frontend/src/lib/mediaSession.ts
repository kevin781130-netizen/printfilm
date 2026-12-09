import { API_BASE } from '../api/client'
import { USER_UPDATED_EVENT } from './userEvents'

/** 私有素材访问 Cookie 的有效期为 15 分钟；每 10 分钟刷新一次，留足余量。 */
const REFRESH_MS = 10 * 60 * 1000
let timer: ReturnType<typeof setInterval> | null = null
let inflight: Promise<void> | null = null

/**
 * 向后端申请私有素材访问 Cookie（HttpOnly，仅对素材读取有效，不是登录令牌）。
 * 浏览器的 img/video/audio 标签无法携带 Authorization 头，靠该 Cookie 通过授权；URL 中不含任何令牌。
 * 无登录令牌时不请求；失败静默（下次刷新再试），不影响页面其余功能。
 */
export function ensureMediaSession(): Promise<void> {
  const token = typeof localStorage === 'undefined' ? null : localStorage.getItem('token')
  if (!token) return Promise.resolve()
  if (inflight) return inflight
  inflight = fetch(`${API_BASE}/api/auth/media-session`, {
    method: 'POST',
    headers: { Authorization: `Bearer ${token}` },
    credentials: 'include',
  })
    .then(() => undefined)
    .catch(() => undefined)
    .finally(() => { inflight = null })
  return inflight
}

/** 退出登录或令牌被清除时撤销媒体 Cookie（幂等）。 */
export function clearMediaSession(): Promise<void> {
  return fetch(`${API_BASE}/api/auth/media-session`, { method: 'DELETE', credentials: 'include' })
    .then(() => undefined)
    .catch(() => undefined)
}

/** 同步当前登录状态：有令牌则申请并定时刷新，无令牌则清除。 */
function sync() {
  if (localStorage.getItem('token')) {
    void ensureMediaSession()
    if (!timer) timer = setInterval(() => { void ensureMediaSession() }, REFRESH_MS)
  } else {
    if (timer) { clearInterval(timer); timer = null }
    void clearMediaSession()
  }
}

/** 应用启动时调用一次：跟随登录/退出事件，页面重新可见时补刷新。 */
export function startMediaSession(): void {
  if (typeof window === 'undefined') return
  window.addEventListener(USER_UPDATED_EVENT, sync)
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') void ensureMediaSession()
  })
  sync()
}
