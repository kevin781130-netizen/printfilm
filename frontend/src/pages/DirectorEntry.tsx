import { useEffect, type ReactNode } from 'react'
import { Navigate, useLocation, useParams } from 'react-router-dom'
import { isLocalSoloMode } from '../lib/solo'
import { directorEntryTarget, readLastDirectorProjectId, rememberDirectorProjectId } from '../lib/directorEntry'

/** /director 快捷路由：導向最近使用（預設 36）的導演台，保留 query。 */
export function DirectorEntryRedirect() {
  const { search } = useLocation()
  return <Navigate to={directorEntryTarget(readLastDirectorProjectId(localStorage), search)} replace />
}

/** 包住導演台路由：進入哪個專案就記住它，下次點頂欄「導演台」回到同一專案。 */
export function RememberDirectorProject({ children }: { children: ReactNode }) {
  const { projectId } = useParams()
  useEffect(() => { rememberDirectorProjectId(localStorage, projectId) }, [projectId])
  return children
}

/** 根路由：本機 Solo 模式直接進導演台（不看商業宣傳首頁）；非 Solo 才顯示原首頁。 */
export function HomeOrDirector({ home }: { home: ReactNode }) {
  return isLocalSoloMode() ? <Navigate to="/director" replace /> : home
}
