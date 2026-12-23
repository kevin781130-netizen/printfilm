import { useEffect, useMemo, useRef, useState } from 'react'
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

/**
 * 後端音色清單（镜像 backend/app/services/studio_generation.py:23 的 VOICES——
 * 唯讀對照，後端檔不改）。FP180-FE4-FIX1 缺口1：前端旧值
 * preset-female/preset-male/custom-emotion 不在其中，送出去必被後端拒
 * （「不支持的音色」），致 audioReady 永遠 false、匯出永遠不可啟用。
 */
import { TTS_VOICES, normalizeTtsVoice } from '../printfilm-studio/canvas/ttsVoices'

/**
 * 音色正規化（FP180-FE4-FIX1 缺口1；FIX2 修訂）：
 * - 後端三值 → 原样通過；
 * - 其餘一切值（旧前端 preset-female/preset-male/custom-emotion、未知值）→ null：
 *   **明示不支援、需選有效音色**——FIX1 曾把旧值静默映射 narrator_calm，但
 *   REQA_B 实证：narrator_calm 对应女声（ark.py:3351），「男声」选择得女声属误导；
 *   故不再静默映射，呼叫端拒绝并显示「请选取有效音色」（custom-emotion 也绝不
 *   拼进 prompt——TTS 会把它唸出来）。父层 DirectorConsolePage 预设 preset-female
 *   属 FE-1 档（本单不可改）：面板对其明示不支援并引导重选，不再假装有声音。
 */
export function normalizeVoice(voice: string): string | null {
  return normalizeTtsVoice(voice)
}

/**
 * 預覽指紋（FP180-FE4-FIX1 缺口3）：已選鏡頭（id/鏡號/時長/旁白）＋正規化音色。
 * 任一變動 → 旧預覽音訊即失效（不得再用旧預覽解鎖匯出）。
 */
export function previewFingerprint(shots: readonly DirectorShot[], voice: string): string {
  const selected = shots
    .filter((shot) => shot.selected)
    .map((shot) => `${shot.id}:${shot.shot_no}:${shot.durationSec}:${shot.narration}`)
  return `${normalizeVoice(voice) ?? '?'}|${selected.join('|')}`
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
  const [previewFor, setPreviewFor] = useState('')
  const [audioBusy, setAudioBusy] = useState(false)
  const [audioError, setAudioError] = useState('')
  const [exportState, setExportState] = useState<'idle' | 'busy' | 'done' | 'error'>('idle')
  const [exportMessage, setExportMessage] = useState('')
  const audioRef = useRef<HTMLAudioElement | null>(null)
  const duration = totalDuration(shots)
  const cues = useMemo(() => buildAsrCues(shots), [shots])
  // 缺口3：預覽音訊與鏡頭/音色綁定——指紋變動即過期，audioReady=false，匯出重新禁用。
  const fingerprint = previewFingerprint(shots, voice)
  const previewStale = Boolean(previewUrl) && previewFor !== fingerprint
  // FIX2（P3 競態）：最新指紋／預覽指紋。play() 解析前若指紋或預覽已變動
  // （含 A→B→A 仍過期），不得以舊 resolve 殘留 playing=true；refs 在 render
  // 週期內更新，事件處理與 await 之間可讀到最新值。
  const freshnessRef = useRef({ fingerprint, previewFor })
  freshnessRef.current = { fingerprint, previewFor }
  const blockers = exportBlockers(shots, {
    locked,
    audioReady: Boolean(previewUrl) && !previewStale,
    hasProject: Boolean(projectId),
  })
  const exportEnabled = blockers.length === 0 && exportState !== 'busy'

  // FIX2（P3）：預覽過期 → 音訊控制隱藏（below）＋playing 狀態重設，
  // 避免「已過期但按鈕仍顯示暫停中」的不一致。
  useEffect(() => {
    if (previewStale) {
      setPlaying(false)
      setPreviewFor('')
    }
  }, [previewStale])

  const playPreview = async () => {
    // 缺口3：已有「fresh」預覽才走播放/暫停；無預覽或已過期→重新產生
    // （否則過期預覽成为死路：匯出被鎖卻無按鈕可重新產生）。
    if (previewUrl && !previewStale) {
      if (playing) {
        audioRef.current?.pause()
        setPlaying(false)
      } else {
        // 缺口4（REQA-A 觀察）：setPlaying 只在 play() resolve 後執行；
        // 被拒分支只設錯誤、不改 playing 狀態（狀態不說謊）。
        // FIX2（P3）：play() 解析前若指紋／預覽變動，舊 resolve 禁止置
        // playing=true，否則 A→B→A 競態會讓過期預覽顯示「暫停預覽」。
        const fingerprintAtStart = fingerprint
        const previewForAtStart = previewFor
        try {
          await audioRef.current?.play()
          const fresh = freshnessRef.current
          if (fresh.fingerprint !== fingerprintAtStart || fresh.previewFor !== previewForAtStart) {
            setPlaying(false)
            return
          }
          setPlaying(true)
        } catch {
          setAudioError('預覽音訊播放失敗')
        }
      }
      return
    }
    // 缺口1：音色不在後端清單（含未知值）→ 拒绝、不送出。
    const normalized = normalizeVoice(voice)
    if (!normalized) {
      setAudioError('不支持的音色：不在後端 VOICES 清單，未送出')
      return
    }
    const text = shots.filter((shot) => shot.selected).map((shot) => shot.narration).join('\n')
    if (!text.trim()) {
      setAudioError('尚未選取任何鏡頭，無法產生配音預覽')
      return
    }
    const fingerprintAtStart = previewFingerprint(shots, voice)
    setAudioBusy(true)
    setAudioError('')
    try {
      const result = await runStudioTool({ projectId: projectId ?? undefined, toolId: 'audio', prompt: text, voice: normalized })
      const url = resolveToolMediaUrl(result.preview_url || result.urls?.[0] || '')
      if (!url) throw new Error('配音預覽未回傳音訊位址')
      setPreviewUrl(url)
      setPreviewFor(fingerprintAtStart)
      // 缺口4：生成後不自動宣稱 playing（音訊元素尚未播放）——播放由使用者點擊，
      // 狀態與實際同步。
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
        {/* FIX2（P3/REQA_A）：過期時隱藏音訊控制並重設 playing——旧音訊不得再用
            原生 controls 播放（匯出已鎖，播放也必須鎖，語意一致）。 */}
        {previewUrl && !previewStale && (
          <audio ref={audioRef} className="dc-audio-preview" src={previewUrl} controls aria-label="配音預覽音訊"
            onEnded={() => setPlaying(false)} />
        )}
        {previewStale && (
          <p className="dc-hint" role="status">預覽音訊已過期（鏡頭或音色變動），請重新產生後再匯出。</p>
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
          <p>音色＝單一來源 TTS_VOICES（打算改由後端 GET /voices 驅動，見 ttsVoices.ts TODO）；自訂情感無後端參數已移除（拼進 prompt 會被 TTS 唸出來）。</p>
        </div>
        <label className="dc-label" htmlFor="dc-voice">
          音色
        </label>
        {/* FIX1 缺口1＋FIX2 修訂：选项＝後端三值；父層旧值/未知值 → normalizeVoice
            null → **明示不支援**（空白选项＋警示），不再静默映射任何後端音色。 */}
        <select id="dc-voice" className="dc-select"
          value={normalizeVoice(voice) ?? ''}
          onChange={(event) => onVoiceChange(event.target.value)}>
          <option value="" disabled>— 請選取有效音色 —</option>
          {TTS_VOICES.map((option) => (
            <option key={option.id} value={option.id}>{option.label}</option>
          ))}
        </select>
        {normalizeVoice(voice) === null && (
          <p className="dc-hint" role="alert">
            目前音色（{voice || '空'}）不受支援，請從下拉選取有效音色後再產生預覽。
          </p>
        )}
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
