/** 导航入口：公开产品位于顶栏，个人资源收进头像菜单。 */
import { SHORT_VIDEO_LIST_PATH } from './shortVideoRoutes.ts'

export type NavActive = 'home' | 'director' | 'canvas' | 'drama' | 'kepu' | 'video' | 'image' | 'audio' | 'assets' | 'pricing' | 'templates' | 'studio' | 'history' | 'team' | 'tasks' | 'help' | 'settings'

/** 首页是全站总览入口，独立于具体创作产品分组。 */
export const HOME_NAV = { key: 'home', path: '/', label: 'nav.home' } as const

/** 導演台是主入口，緊接在首頁之後；/director 會導向最近使用的導演台專案。 */
export const DIRECTOR_NAV = { key: 'director', path: '/director', label: 'nav.director' } as const

/** 去商用化頂欄（W4187）：只留「首頁」一個返回入口。AI 短劇／AI MV／模型自選設定只放在導演台頁首，5 個創作模式只放在首頁，全站各入口只出現一次。 */
export const LOCAL_NAV = [HOME_NAV] as const
export type LocalNavKey = (typeof LOCAL_NAV)[number]['key']

/** 只有首頁（/）高亮「首頁」；其他頁（含導演台）都不高亮，讓它當一鍵返回鈕。 */
export function resolveLocalNavActive(pathname: string, _search = ''): LocalNavKey | undefined {
  return pathname === '/' ? 'home' : undefined
}

export const CREATION_NAV = [
  { key: 'drama', path: '/drama', label: 'nav.drama' },
  { key: 'canvas', path: '/canvas', label: 'nav.canvas' },
  { key: 'kepu', path: SHORT_VIDEO_LIST_PATH, label: 'nav.kepu' },
] as const

export const RESOURCE_NAV = [
  { key: 'pricing', path: '/pricing', label: 'nav.pricing' },
] as const

export const PERSONAL_NAV = [
  { key: 'tasks', path: '/tasks', label: 'nav.tasks' },
  { key: 'assets', path: '/assets', label: 'nav.myAssets' },
] as const

/** 路由段精确匹配，避免 /canvas-unknown 等非业务地址误高亮。 */
export function resolveNavActive(pathname: string, active?: NavActive): NavActive | undefined {
  if (active === 'studio' || active === 'templates' || active === 'history') return 'kepu'
  if (active && active !== 'home') return active
  const within = (base: string) => pathname === base || pathname.startsWith(`${base}/`)
  if (within('/director') || /^\/drama\/projects\/[^/]+\/director-console(\/|$)/.test(pathname)) return 'director'
  if (within('/canvas')) return 'canvas'
  if (within('/teams') || within('/team-invitations')) return 'team'
  if (within('/drama/assets') || within('/assets')) return 'assets'
  if (within('/drama')) return 'drama'
  if (['/studio', '/templates', '/history'].some(within)) return 'kepu'
  if (within('/tools/video')) return 'video'
  if (within('/tools/image')) return 'image'
  if (within('/tools/audio')) return 'audio'
  if (within('/tasks')) return 'tasks'
  if (within('/pricing')) return 'pricing'
  if (within('/help')) return 'help'
  if (within('/settings')) return 'settings'
  if (pathname === '/') return 'home'
  return undefined
}
