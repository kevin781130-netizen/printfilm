import { Link } from 'react-router-dom'
import { ArrowRight, ArrowUpRight } from 'lucide-react'
import AppShell from '../components/layout/AppShell'
import './LocalHomePage.css'

/** 細線單色幾何圖示（currentColor，1.4px 線寬），不用色塊底。 */
const Glyph = ({ kind }: { kind: 'canvas' | 'studio' | 'drama' | 'code' }) => (
  <svg className="lh-glyph" viewBox="0 0 32 32" width="32" height="32" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
    {kind === 'canvas' && <><rect x="3.5" y="5.5" width="9" height="7" rx="1.5" /><rect x="19.5" y="5.5" width="9" height="7" rx="1.5" /><rect x="11.5" y="20.5" width="9" height="7" rx="1.5" /><path d="M8 12.5v3.5h16v-3.5M16 16v4.5" /></>}
    {kind === 'studio' && <><rect x="3.5" y="7.5" width="25" height="17" rx="2.5" /><path d="M13.5 12.5v7l6-3.5z" /><path d="M3.5 21h25" opacity=".45" /></>}
    {kind === 'drama' && <><rect x="3.5" y="4.5" width="11" height="10" rx="1.5" /><rect x="17.5" y="4.5" width="11" height="10" rx="1.5" /><rect x="3.5" y="17.5" width="25" height="10" rx="1.5" /></>}
    {kind === 'code' && <><path d="M11 10l-6 6 6 6M21 10l6 6-6 6M18 7.5l-4 17" /></>}
  </svg>
)

/** 右側 2×2 四張次卡；路徑皆為既有真實路由。導演台主卡另放左側。 */
const MODES = [
  { path: '/canvas', no: '02', title: '自由画布', en: 'Canvas', sub: '节点式多图与分镜编排', kind: 'canvas' },
  { path: '/studio', no: '03', title: 'AI 短视频', en: 'Short Video', sub: '单条短片快速生成与剪辑', kind: 'studio' },
  { path: '/drama', no: '04', title: '漫剧', en: 'Comic Drama', sub: '多集分镜与剧情制作', kind: 'drama' },
  { path: '/code-video', no: '05', title: '代码生视频', en: 'Code Video', sub: 'Remotion 程序动画工作台', kind: 'code' },
] as const

/**
 * 純淨本機首頁（W4187）：不對稱 Bento——左側深墨「導演台」主卡、右側 2×2 四模式卡。
 * 5 個模式入口各只出現一次；AI 短劇／AI MV／模型設定只在導演台頁首切換，這裡不再放次級膠囊。
 * 無定價、市集、客服、帳號或計費請求。
 */
export default function LocalHomePage() {
  return (
    <AppShell active="home" flush hideFooter>
      <section className="lh-page" data-testid="local-home" aria-label="本机创作工作台">
        <header className="lh-head">
          <p className="lh-eyebrow">LOCAL STUDIO</p>
          <h1>本机创作工作台</h1>
        </header>
        <div className="lh-bento">
          <Link to="/director" className="lh-main" data-testid="mode-card" data-primary="true">
            <span className="lh-main-film" aria-hidden />
            <span className="lh-main-timeline" aria-hidden><i /><i /><i /><i /><i /><i /><i /></span>
            <span className="lh-main-tag">01 · MAIN WORKSPACE · MiniMax-H3</span>
            <span className="lh-main-body">
              <strong>导演台</strong>
              <span>AI 短剧、AI MV、角色与场景锁定、本机模型总控</span>
            </span>
            <span className="lh-main-cta">进入导演台 <ArrowRight size={18} strokeWidth={1.8} aria-hidden /></span>
          </Link>
          <div className="lh-side">
            {MODES.map(({ path, no, title, en, sub, kind }) => (
              <Link key={path} to={path} className="lh-card" data-testid="mode-card">
                <span className="lh-card-top"><Glyph kind={kind} /><span className="lh-no">{no}</span></span>
                <span className="lh-card-body">
                  <strong>{title}</strong>
                  <em>{en}</em>
                  <span>{sub}</span>
                </span>
                <ArrowUpRight className="lh-go" size={18} strokeWidth={1.6} aria-hidden />
              </Link>
            ))}
          </div>
        </div>
      </section>
    </AppShell>
  )
}
