import { useMemo, useState } from 'react'
import { Download, Play, Monitor } from 'lucide-react'
import { formatDuration, totalDuration, type DirectorShot } from '../../lib/directorConsole'

type Props = {
  shots: DirectorShot[]
  locked: boolean
  voice: string
  onVoiceChange: (voice: string) => void
}

/** 第四步：鎖臉對嘴成片預覽。先呈現時間軸與播放佔位，實際生成走後端 TTS/ASR 接頭。 */
export default function LipsyncFinalPreviewPanel({ shots, locked, voice, onVoiceChange }: Props) {
  const [playing, setPlaying] = useState(false)
  const duration = totalDuration(shots)
  const timeline = useMemo(() => {
    let cursor = 0
    return shots.map((shot) => {
      const start = cursor
      cursor += shot.durationSec
      return { shot, start, end: cursor }
    })
  }, [shots])

  return (
    <section className="dc-grid" aria-label="成片預覽">
      <div className="pf-card dc-player">
        <div className="pf-section-head">
          <h2><Monitor size={18} aria-hidden /> 成片預覽</h2>
          <p>鎖臉對嘴結果的佔位播放器；實際渲染完成後會替換為真實成品。</p>
        </div>
        <div className={playing ? 'dc-stage is-playing' : 'dc-stage'}>
          <span className="dc-stage-badge">{locked ? '錨定臉型' : '自由參考'}</span>
          <button
            type="button"
            className="pf-btn pf-btn-icon dc-stage-play"
            aria-label={playing ? '暫停預覽' : '播放預覽'}
            onClick={() => setPlaying((value) => !value)}
          >
            <Play size={18} aria-hidden />
          </button>
          <span className="dc-stage-time">{formatDuration(duration)}</span>
        </div>
        <ol className="dc-timeline">
          {timeline.map(({ shot, start, end }) => (
            <li key={shot.id} style={{ flexGrow: shot.durationSec }}>
              <span className="dc-timeline-label">鏡 {String(shot.shot_no).padStart(2, '0')}</span>
              <span className="dc-timeline-range">{start}s–{end}s</span>
            </li>
          ))}
        </ol>
      </div>
      <div className="pf-card dc-export">
        <div className="pf-section-head">
          <h2>配音與輸出</h2>
          <p>音色下拉保留自訂情感欄位（與既有配音面板一致）。</p>
        </div>
        <label className="dc-label" htmlFor="dc-voice">
          音色
        </label>
        <select id="dc-voice" className="dc-select" value={voice} onChange={(event) => onVoiceChange(event.target.value)}>
          <option value="preset-female">預設女聲</option>
          <option value="preset-male">預設男聲</option>
          <option value="custom-emotion">自訂情感…</option>
        </select>
        <div className="dc-actions">
          <button type="button" className="pf-btn" disabled>
            <Download size={16} aria-hidden /> 匯出成片
          </button>
          <p className="dc-hint">後端配音／對嘴接頭就緒後啟用；此版本先以本機預覽為主。</p>
        </div>
      </div>
    </section>
  )
}