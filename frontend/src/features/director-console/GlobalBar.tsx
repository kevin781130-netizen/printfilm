import { useState, type ReactNode } from 'react'
import { ChevronDown, ChevronUp, Film, Music } from 'lucide-react'
import { AUDIO_MODES, OUTPUT_MODES, type AudioMode, type OutputMode } from '../../lib/directorWorkflow'

type Props = {
  mode: OutputMode
  noSubtitles: boolean
  onNoSubtitles: (v: boolean) => void
  audioMode: AudioMode
  onAudioMode: (m: AudioMode) => void
  musicUrl: string
  onMusicUrl: (v: string) => void
  voiceTrack: string
  onVoiceTrack: (v: string) => void
  onApplyRhythm: () => void
  onPlan: () => void
  planStatus: 'idle' | 'loading' | 'failed'
  onAssemble: () => void
  assembleStatus: 'idle' | 'loading' | 'failed' | 'done'
  canAssemble: boolean
  expanded: boolean
  onToggleExpanded: () => void
  /** 展開區：逐鏡進度、成片播放器、批量與 GPU 面板。 */
  children: ReactNode
}

/** 底部極簡出片列：左＝無字幕＋聲音模式；右＝音檔／乾跑（小展開）、組裝成片、成片預覽。 */
export default function GlobalBar(p: Props) {
  const [more, setMore] = useState(false)
  const spec = OUTPUT_MODES[p.mode]
  const offMusic = p.audioMode === 'original' || p.audioMode === 'mute'
  return (
    <footer className="dc-bar" aria-label="全局聲音、無字幕與出片" data-testid="global-bar" data-expanded={p.expanded}>
      {p.expanded && <div className="dc-bar-panel" data-testid="bar-panel">{p.children}</div>}
      <div className="dc-bar-more" hidden={!more} data-testid="bar-more">
        <label className="dc-bar-field"><span>配樂位址</span>
          <input value={p.musicUrl} placeholder="/static/…/bgm.wav" onChange={(e) => p.onMusicUrl(e.target.value)} disabled={offMusic} data-testid="music-url" />
        </label>
        <label className="dc-bar-field"><span>配音軌（選填）</span>
          <input value={p.voiceTrack} placeholder="/static/…/voice.wav" onChange={(e) => p.onVoiceTrack(e.target.value)} data-testid="voice-track" />
        </label>
        <button type="button" className="pf-btn pf-btn-ghost" onClick={p.onApplyRhythm} data-testid="apply-rhythm">套用 {spec.minSec}–{spec.maxSec} 秒節奏</button>
        <button type="button" className="pf-btn pf-btn-ghost" onClick={p.onPlan} disabled={p.planStatus === 'loading'} data-testid="plan-shots">{p.planStatus === 'loading' ? '規劃中…' : '乾跑預覽（不用 GPU）'}</button>
        {offMusic && <p className="dc-note dc-bar-note">「保留原聲」與「靜音」需後端新版組裝支援；舊版後端仍會混入配樂。</p>}
      </div>
      <div className="dc-bar-row">
        <label className="dc-bar-check" data-testid="no-subtitles">
          <input type="checkbox" checked={p.noSubtitles} onChange={(e) => p.onNoSubtitles(e.target.checked)} />
          <strong>鎖定無字幕</strong>
        </label>
        <div className="dc-bar-modes" role="radiogroup" aria-label="全局聲音模式">
          {AUDIO_MODES.map((m) => (
            <label key={m.key} className={p.audioMode === m.key ? 'is-active' : undefined} title={m.hint}>
              <input type="radio" name="dc-audio-mode" value={m.key} checked={p.audioMode === m.key} onChange={() => p.onAudioMode(m.key)} data-testid={`audio-${m.key}`} />
              {m.label}
            </label>
          ))}
        </div>
        <div className="dc-bar-actions">
          <button type="button" className="pf-btn pf-btn-ghost" aria-expanded={more} onClick={() => setMore((v) => !v)} data-testid="bar-more-toggle"><Music size={16} aria-hidden /> 音檔／乾跑</button>
          <button type="button" className="pf-btn pf-btn-lime" onClick={p.onAssemble} disabled={!p.canAssemble || p.assembleStatus === 'loading'} data-testid="assemble"><Film size={16} aria-hidden /> {p.assembleStatus === 'loading' ? '組裝中…' : '組裝成片'}</button>
          <button type="button" className="pf-btn pf-btn-ghost" aria-expanded={p.expanded} onClick={p.onToggleExpanded} data-testid="bar-toggle">
            {p.expanded ? <>收起 <ChevronDown size={16} aria-hidden /></> : <>成片預覽 <ChevronUp size={16} aria-hidden /></>}
          </button>
        </div>
      </div>
    </footer>
  )
}
