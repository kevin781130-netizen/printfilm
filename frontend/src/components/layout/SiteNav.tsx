import { Link, useLocation } from 'react-router-dom'
import { useEffect, useRef, useState } from 'react'
import { Clapperboard, ChevronRight, House, Menu, SlidersHorizontal, Video, X } from 'lucide-react'
import BrandMark from '../BrandMark'
import { LOCAL_NAV, resolveLocalNavActive, type NavActive } from '../../lib/siteNavigation'
import { useI18n } from '../../i18n'
import LanguageSwitch from './LanguageSwitch'

export type { NavActive } from '../../lib/siteNavigation'

type Props = { active?: NavActive }

const NAV_ICONS = { home: House, drama: Clapperboard, mv: Video, models: SlidersHorizontal }

/** 本機導演台精簡頂欄：品牌＋AI 短劇／AI MV／模型自選設定＋語言切換（無商業入口、無帳號選單、不發商業請求）。 */
export default function SiteNav(_props: Props) {
  const location = useLocation()
  const { t, locale } = useI18n()
  const [menuOpen, setMenuOpen] = useState(false)
  const menuRef = useRef<HTMLElement>(null)
  const menuButtonRef = useRef<HTMLButtonElement>(null)
  const closeButtonRef = useRef<HTMLButtonElement>(null)
  const current = resolveLocalNavActive(location.pathname, location.search)
  const currentLabel = t(LOCAL_NAV.find((item) => item.key === current)?.label ?? LOCAL_NAV[0].label)

  useEffect(() => { setMenuOpen(false) }, [location.pathname, location.search])

  useEffect(() => {
    const desktop = window.matchMedia('(min-width: 1024px)')
    function closeOnDesktop() { if (desktop.matches) setMenuOpen(false) }
    closeOnDesktop()
    desktop.addEventListener('change', closeOnDesktop)
    return () => desktop.removeEventListener('change', closeOnDesktop)
  }, [])

  useEffect(() => {
    if (!menuOpen) return
    const previousOverflow = document.body.style.overflow
    const menuButton = menuButtonRef.current
    document.body.style.overflow = 'hidden'
    const focusFrame = window.requestAnimationFrame(() => closeButtonRef.current?.focus())

    function keepFocusInside(event: KeyboardEvent) {
      // 独立弹窗优先接管键盘事件。
      const modal = document.querySelector<HTMLElement>('[role="dialog"][aria-modal="true"]:not(#pf-topbar-menu)')
      if (modal && !menuRef.current?.contains(modal)) return
      if (event.key === 'Escape') {
        event.preventDefault()
        setMenuOpen(false)
        return
      }
      if (event.key !== 'Tab' || !menuRef.current) return
      const focusable = Array.from(menuRef.current.querySelectorAll<HTMLElement>(
        'a[href], button:not(:disabled), summary, input:not(:disabled), select:not(:disabled), textarea:not(:disabled), [tabindex]:not([tabindex="-1"])',
      )).filter((element) => element.getClientRects().length > 0 && !element.closest('[inert]'))
      const first = focusable[0]
      const last = focusable[focusable.length - 1]
      if (!first || !last) { event.preventDefault(); return }
      const focused = document.activeElement
      if (!menuRef.current.contains(focused) || (event.shiftKey && focused === first)) {
        event.preventDefault()
        ;(event.shiftKey ? last : first).focus()
      } else if (!event.shiftKey && focused === last) {
        event.preventDefault()
        first.focus()
      }
    }

    document.addEventListener('keydown', keepFocusInside, true)
    return () => {
      window.cancelAnimationFrame(focusFrame)
      document.body.style.overflow = previousOverflow
      document.removeEventListener('keydown', keepFocusInside, true)
      if (menuButton?.getClientRects().length) menuButton.focus()
    }
  }, [menuOpen])

  /** 三個本機入口：高亮依 pathname＋view，連結保留 query。 */
  function renderLink(item: (typeof LOCAL_NAV)[number], expanded = false) {
    const Icon = NAV_ICONS[item.key]
    const selected = current === item.key
    return <Link
      key={item.key}
      to={item.path}
      className={`pf-topbar-link${expanded ? ' pf-topbar-menu-link' : ''}${selected ? ' is-active' : ''}`}
      aria-current={selected ? 'page' : undefined}
      onClick={() => setMenuOpen(false)}
    >
      {expanded && <Icon size={18} strokeWidth={1.8} aria-hidden />}
      <span>{t(item.label)}</span>
      {expanded && selected && <ChevronRight size={15} className="pf-topbar-link-arrow" aria-hidden />}
    </Link>
  }

  return <>
    <header className="pf-app-topbar" data-locale={locale}>
      <div className="pf-topbar-brand"><BrandMark /></div>
      <nav className="pf-topbar-links" aria-label={t('nav.main')}>
        {LOCAL_NAV.map((item) => renderLink(item))}
      </nav>
      <div className="pf-topbar-actions">
        <div className="pf-topbar-language"><LanguageSwitch /></div>
        <button ref={menuButtonRef} type="button" className="pf-topbar-menu-toggle" aria-label={t('nav.openMenu')} aria-controls="pf-topbar-menu" aria-expanded={menuOpen} onClick={() => setMenuOpen(true)}><Menu size={21} aria-hidden /></button>
      </div>
    </header>
    {menuOpen && <>
      <button type="button" className="pf-topbar-backdrop" aria-label={t('nav.closeMenu')} tabIndex={-1} onClick={() => setMenuOpen(false)} />
      <section ref={menuRef} id="pf-topbar-menu" className="pf-topbar-menu" role="dialog" aria-modal="true" aria-label={t('nav.mobileNav')}>
        <div className="pf-topbar-menu-heading"><div><span>{t('nav.main')}</span><strong>{currentLabel}</strong></div><button ref={closeButtonRef} type="button" className="pf-topbar-menu-close" aria-label={t('nav.closeMenu')} onClick={() => setMenuOpen(false)}><X size={20} aria-hidden /></button></div>
        <nav aria-label={t('nav.main')}>
          <div className="pf-topbar-menu-group"><div>{LOCAL_NAV.map((item) => renderLink(item, true))}</div></div>
        </nav>
        <div className="pf-topbar-menu-footer">
          <LanguageSwitch />
        </div>
      </section>
    </>}
  </>
}
