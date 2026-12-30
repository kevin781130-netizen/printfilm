import { Link } from 'react-router-dom'
import { ArrowRight, Clapperboard, CodeXml, Film, Video, Workflow } from 'lucide-react'
import AppShell from '../components/layout/AppShell'
import './LocalHomePage.css'

/** 4 張次要創作模式卡；導演台主力卡另外置頂。路徑皆為既有真實路由。 */
const MODES = [
  { path: '/canvas', title: '自由画布', sub: '节点式自由编排画面与分镜流程', Icon: Workflow },
  { path: '/studio', title: 'AI 短视频', sub: '快速生成单条短视频与成片剪辑', Icon: Video },
  { path: '/drama', title: '漫剧', sub: '多集漫剧分镜与剧本制作流程', Icon: Clapperboard },
  { path: '/code-video', title: '代码生视频', sub: 'Remotion 代码驱动动画工作台', Icon: CodeXml },
] as const

const QUICK = [
  { path: '/director', label: 'AI 短剧' },
  { path: '/director?view=mv', label: 'AI MV' },
  { path: '/director?view=models', label: '模型设定' },
] as const

/** 純淨本機首頁（Solo）：只放 5 個創作模式入口，無定價、市集、客服或帳號雜訊。 */
export default function LocalHomePage() {
  return (
    <AppShell active="home" hideFooter>
      <section className="lh-page" data-testid="local-home" aria-label="本机创作工作台">
        <header className="lh-head">
          <h1>本机创作工作台</h1>
          <p>选一个创作模式，点开直接开工。</p>
        </header>
        <div className="lh-primary">
          <Link to="/director" className="lh-card lh-card--primary" data-testid="mode-card" data-primary="true">
            <span className="lh-icon"><Film size={30} aria-hidden /></span>
            <span className="lh-body">
              <strong>导演台</strong>
              <span>AI 短剧・AI MV・角色与场景锁定・模型自选设定</span>
            </span>
            <ArrowRight className="lh-go" size={22} aria-hidden />
          </Link>
          <div className="lh-quick" aria-label="导演台快捷入口">
            {QUICK.map((q) => <Link key={q.label} to={q.path} data-testid="director-quick">{q.label}</Link>)}
          </div>
        </div>
        <div className="lh-grid">
          {MODES.map(({ path, title, sub, Icon }) => (
            <Link key={path} to={path} className="lh-card" data-testid="mode-card">
              <span className="lh-icon"><Icon size={24} aria-hidden /></span>
              <span className="lh-body"><strong>{title}</strong><span>{sub}</span></span>
              <ArrowRight className="lh-go" size={18} aria-hidden />
            </Link>
          ))}
        </div>
      </section>
    </AppShell>
  )
}
