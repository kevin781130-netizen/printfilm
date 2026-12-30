/** 导航入口：公开产品位于顶栏，个人资源收进头像菜单。 */
import { SHORT_VIDEO_LIST_PATH } from './shortVideoRoutes.ts'

export type NavActive = 'home' | 'director' | 'canvas' | 'drama' | 'kepu' | 'video' | 'image' | 'audio' | 'assets' | 'pricing' | 'templates' | 'studio' | 'history' | 'team' | 'tasks' | 'help' | 'settings'

/** 首页是全站总览入口，独立于具体创作产品分组。 */
export const HOME_NAV = { key: 'home', path: '/', label: 'nav.home' } as const

/** 導演台是主入口，緊接在首頁之後；/director 會導向最近使用的導演台專案。 */
export const DIRECTOR_NAV = { key: 'director', path: '/director', label: 'nav.director' } as const

/** 去商用化頂欄：首頁＋三個本機導演台入口（導演台皆指向 /director，用 view 切頁）。 */
export const LOCAL_NAV = [
  { key: 'home', path: '/', label: 'nav.home' },
  { key: 'drama', path: '/director', label: 'nav.aiDrama' },
  { key: 'mv', path: '/director?view=mv', label: 'nav.aiMv' },
  { key: 'models', path: '/director?view=models', label: 'nav.modelSettings' },
] as const
export type LocalNavKey = (typeof LOCAL_NAV)[number]['key']

/** 本機首頁（/）高亮首頁；導演台頁（/director 或各專案 director-console）依 ?view= 決定高亮；其他頁不高亮。 */
export function resolveLocalNavActive(pathname: string, search: string): LocalNavKey | undefined {
  if (pathname === '/') return 'home'
  const onDirector = pathname === '/director' || pathname.startsWith('/director/') || /^\/drama\/projects\/[^/]+\/director-console(\/|$)/.test(pathname)
  if (!onDirector) return undefined
  const view = new URLSearchParams(search).get('view')
  return view === 'mv' || view === 'models' ? view : 'drama'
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
