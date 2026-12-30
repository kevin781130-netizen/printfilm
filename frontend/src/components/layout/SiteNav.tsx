import { Link, useLocation } from 'react-router-dom'
import { House } from 'lucide-react'
import BrandMark from '../BrandMark'
import { HOME_NAV, resolveLocalNavActive, type NavActive } from '../../lib/siteNavigation'
import { useI18n } from '../../i18n'
import LanguageSwitch from './LanguageSwitch'

export type { NavActive } from '../../lib/siteNavigation'

type Props = { active?: NavActive }

/**
 * 本機極簡頂欄（W4187）：品牌＋「首頁」＋語言切換。
 * AI 短劇／AI MV／模型自選設定只留在導演台頁首，5 個創作模式只留在首頁，頂欄不再重複任何入口。
 * 只有一個入口，所以不需要漢堡選單；無帳號選單、不發商業請求。
 */
export default function SiteNav(_props: Props) {
  const location = useLocation()
  const { t, locale } = useI18n()
  const selected = resolveLocalNavActive(location.pathname, location.search) === 'home'
  return (
    <header className="pf-app-topbar pf-app-topbar--local" data-locale={locale}>
      <div className="pf-topbar-brand"><BrandMark /></div>
      <nav className="pf-topbar-links" aria-label={t('nav.main')}>
        <Link to={HOME_NAV.path} className={`pf-topbar-link pf-topbar-home${selected ? ' is-active' : ''}`} aria-current={selected ? 'page' : undefined}>
          <House size={15} strokeWidth={1.9} aria-hidden />
          <span>{t(HOME_NAV.label)}</span>
        </Link>
      </nav>
      <div className="pf-topbar-actions">
        <div className="pf-topbar-language"><LanguageSwitch /></div>
      </div>
    </header>
  )
}
