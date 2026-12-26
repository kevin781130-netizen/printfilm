/** 戲碼路由登入守衛；本機單人自用模式直接放行，不導向 /auth。 */
import { Navigate, useLocation } from 'react-router-dom'
import type { ReactNode } from 'react'
import { isLocalSoloMode } from '../../lib/solo'

export default function RequireAuth({ children }: { children: ReactNode }) {
  const location = useLocation()
  if (isLocalSoloMode()) return children
  const token = localStorage.getItem('token')
  if (!token) {
    return <Navigate to={`/auth?next=${encodeURIComponent(location.pathname + location.search)}`} replace state={{ from: location.pathname + location.search }} />
  }
  return children
}
