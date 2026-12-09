import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import App from './App'
import { I18nProvider } from './i18n'
import './index.css'
import { ensureMediaSession, startMediaSession } from './lib/mediaSession'

// 私有素材（Studio 上传）靠短时 HttpOnly Cookie 授权：先申请再渲染，避免首屏缩图 401。
startMediaSession()

const mount = () => createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <I18nProvider>
      <App />
    </I18nProvider>
  </StrictMode>,
)

void Promise.race([ensureMediaSession(), new Promise((resolve) => setTimeout(resolve, 1500))]).then(mount)
