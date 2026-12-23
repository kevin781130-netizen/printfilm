import { useMemo, useRef, useState } from 'react'
import { useParams } from 'react-router-dom'
import { Download, Play, Monitor } from 'lucide-react'
import { formatDuration, totalDuration, type DirectorShot } from '../../lib/directorConsole'
import { resolveToolMediaUrl, runStudioTool } from '../../api/tools.ts'
import { productionApi } from '../printfilm-studio/production/productionClient.ts'

type Props = {
  shots: DirectorShot[]
  locked: boolean
  voice: string
  onVoiceChange: (voice: string) => void
}

/** ASR 時間軸線索：單鏡一條，起訖秒數由鏡頭時長累計。 */
export type AsrCue = { shotId: string; start: number; end: number; text: string }

export function buildAsrCues(shots: readonly DirectorShot[]): AsrCue[] {
  let cursor = 0
  return shots.map((shot) => {
    const cue = { shotId: shot.id, start: cursor, end: cursor + shot.durationSec, text: shot.narration }
    cursor += shot.durationSec
    return cue
  })
}

/** 指定時間點命中的 ASR 線索索引；超出範圍回 -1。 */
export function asrCueAt(cues: readonly AsrCue[], seconds: number): number {
  return cues.findIndex((cue) => seconds >= cue.start && seconds < cue.end)
}

export type ExportReadiness = { locked: boolean; audioReady: boolean; hasProject: boolean }

/** 匯出啟用條件（全部滿足才啟用）：有已選鏡頭、已選鏡頭時長皆 > 0、臉型已鎖定、已產生配音預覽、已載入專案。 */
export function exportBlockers(shots: readonly DirectorShot[], readiness: ExportReadiness): string[] {
  const blockers: string[] = []
  const selected = shots.filter((shot) => shot.selected)
  if (!selected.length) blockers.push('尚未選取任何鏡頭')
  if (selected.some((shot) => !(shot.durationSec > 0))) blockers.push('已選鏡頭含時長 ≤ 0 的鏡頭')
  if (!readiness.locked) blockers.push('臉型尚未鎖定（錨定）')
  if (!readiness.audioReady) blockers.push('尚未產生配音預覽音訊')
  if (!readiness.hasProject) blockers.push('未載入專案')
  return blockers
}

export function canExport(shots: readonly DirectorShot[], readiness: ExportReadiness): boolean {
  return exportBlockers(shots, readiness).length === 0
}

/** 第四步：鎖臉對嘴成片預覽。播放走 toolsApi audio 預覽音訊；匯出走 production assemble-episode。 */
export default function LipsyncFinalPreviewPanel({ shots, locked, voice, onVoiceChange }: Props) {
  const { id, projectId: projectIdParam } = useParams()
  const projectId = Number(id ?? projectIdParam) || null
  const [playing, setPlaying] = useState(false)
  const [previewUrl, setPreviewUrl] = useState('')
  const [audioBusy, setAudioBusy] = useState(false)
  const [audioError, setAudioError] = useState('')
  const [exportState, setExportState] = useState<'idle' | 'busy' | 'done' | 'error'>('idle')
  const [exportMessage, setExportMessage] = useState('')
  const audioRef = useRef<HTMLAudioElement | null>(null)
  const duration = totalDuration(shots)
  const cues = useMemo(() => buildAsrCues(shots), [shots])
  const blockers = exportBlockers(shots, { locked, audioReady: Boolean(previewUrl), hasProject: Boolean(projectId) })
  const exportEnabled = blockers.length === 0 && exportState !== 'busy'

  const playPreview = async () => {
    if (previewUrl) {
      if (playing) {
        audioRef.current?.pause()
        setPlaying(false)
      } else {
        await audioRef.current?.play().catch(() => setAudioError('預覽音訊播放失敗'))
        setPlaying(true)
      }
      return
    }
    const text = shots.filter((shot) => shot.selected).map((shot) => shot.narration).join('\n')
    if (!text.trim()) {
      setAudioError('尚未選取任何鏡頭，無法產生配音預覽')
      return
    }
    setAudioBusy(true)
    setAudioError('')
    try {
      const result = await runStudioTool({ projectId: projectId ?? undefined, toolId: 'audio', prompt: text, voice })
      const url = resolveToolMediaUrl(result.preview_url || result.urls?.[0] || '')
      if (!url) throw new Error('配音預覽未回傳音訊位址')
      setPreviewUrl(url)
      setPlaying(true)
    } catch {
      setAudioError('配音預覽產生失敗，請稍後重試')
    } finally {
      setAudioBusy(false)
    }
  }

  const handleExport = async () => {
    if (!projectId || !exportEnabled) return
    setExportState('busy')
    setExportMessage('')
    try {
      const result = await productionApi.assembleEpisode(projectId, { render_mp4: true })
      setExportState('done')
      setExportMessage(result.rendered ? `已渲染成片（${result.output_mp4 ?? 'output.mp4'}）` : '已建立合成計畫，尚未渲染 MP4')
    } catch {
      setExportState('error')
      setExportMessage('匯出失敗，請稍後重試')
    }
  }

  return (
    <section className="dc-grid" aria-label="成片預覽">
      <div className="pf-card dc-player">
        <div className="pf-section-head">
          <h2><Monitor size={18} aria-hidden /> 成片預覽</h2>
          <p>鎖臉對嘴結果預覽；播放使用 toolsApi 產生的配音音訊，匯出經 assemble-episode 合成。</p>
        </div>
        <div className={playing ? 'dc-stage is-playing' : 'dc-stage'}>
          <span className="dc-stage-badge">{locked ? '錨定臉型' : '自由參考'}</span>
          <button
            type="button"
            className="pf-btn pf-btn-icon dc-stage-play"
            aria-label={playing ? '暫停預覽' : '播放預覽'}
            disabled={audioBusy}
            onClick={() => void playPreview()}
          >
            <Play size={18} aria-hidden />
          </button>
          <span className="dc-stage-time">{formatDuration(duration)}</span>
        </div>
        {previewUrl && (
          <audio ref={audioRef} className="dc-audio-preview" src={previewUrl} controls aria-label="配音預覽音訊" />
        )}
        {audioError && <p className="dc-hint" role="alert">{audioError}</p>}
        <ol className="dc-timeline">
          {cues.map((cue) => (
            <li key={cue.shotId} style={{ flexGrow: Math.max(1, cue.end - cue.start) }}>
              <span className="dc-timeline-label">鏡 {String(shots.find((shot) => shot.id === cue.shotId)?.shot_no ?? 0).padStart(2, '0')}</span>
              <span className="dc-timeline-range">{cue.start}s–{cue.end}s</span>
            </li>
          ))}
        </ol>
        <ol className="dc-asr" aria-label="ASR 時間軸">
          {cues.map((cue) => (
            <li key={cue.shotId} className="dc-asr-cue">
              <span className="dc-asr-time">{cue.start}s–{cue.end}s</span> {cue.text}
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
          <button type="button" className="pf-btn" disabled={!exportEnabled} onClick={() => void handleExport()}>
            <Download size={16} aria-hidden /> 匯出成片
          </button>
          {exportState === 'done' || exportState === 'error' ? (
            <p className="dc-hint" role="status">{exportMessage}</p>
          ) : blockers.length ? (
            <p className="dc-hint">匯出未啟用：{blockers.join('；')}</p>
          ) : (
            <p className="dc-hint">匯出條件已滿足，可合成成片。</p>
          )}
        </div>
      </div>
    </section>
  )
}
