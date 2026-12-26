import { useEffect, useRef, useState } from 'react'
import {
  fetchOutputLayerStatus,
  triggerOutputLayer,
  type OutputLayerOptions,
  type OutputLayerSubtitles,
  type SidecarFormat,
  type SubtitleMode,
} from '../../api/outputLayer'
import { projectSharingApi } from '../printfilm-studio/projectSharing'
import type { BatchPlanSummary } from '../../lib/shotBlocking'
import { runOutputLayer, type OutputLayerPhase, type OutputLayerOutcome } from './outputLayer'

type Props = {
  projectId: number | null
  batchPlan: BatchPlanSummary | null
}

/**
 * Step 3 輸出層（無字幕交付）：批次計畫落盤後，只有專案所有者可觸發
 * concat 母帶＋cutpilot_handoff builder（後端 `POST/GET /api/projects/{id}/output-layer`）。
 * 非擁有者／所有權未知：顯示拒絕，不呼叫任何 API（後端 404/403 仍為最終裁決）。
 * 產物未就緒（鏡頭影片缺/過期/QC 參數不符）→ UNVERIFIED，不假裝成功；
 * 取消/逾時如實回報（後端工作可能仍在進行，不視為完成）。 burned 計畫不適用（409）。
 *
 * W7 字幕決策（none／sidecar／burn／both＋srt／vtt／both）併入請求；產物清單（master.srt／
 * master.vtt）與狀態如實顯示。無字幕軌／軌缺陷／硬燒不可用 → UNVERIFIED，不假裝成功。
 */
export default function OutputLayerPanel({ projectId, batchPlan }: Props) {
  const [phase, setPhase] = useState<OutputLayerPhase>('idle')
  const [message, setMessage] = useState<string | null>(null)
  const [isOwner, setIsOwner] = useState<boolean | null>(null)
  const [subtitleMode, setSubtitleMode] = useState<SubtitleMode>('none')
  const [sidecarFormat, setSidecarFormat] = useState<SidecarFormat>('srt')
  const [subtitles, setSubtitles] = useState<OutputLayerSubtitles | null>(null)
  const stopRef = useRef(false)
  const runningRef = useRef(false)

  useEffect(() => {
    setIsOwner(null)
    if (!projectId) return
    let active = true
    projectSharingApi
      .info(projectId)
      .then((info) => { if (active) setIsOwner(info.is_owner === true) })
      .catch(() => { if (active) setIsOwner(null) })
    return () => { active = false }
  }, [projectId])

  useEffect(() => {
    setPhase('idle')
    setMessage(null)
    setSubtitles(null)
    stopRef.current = false
  }, [batchPlan])

  const onTrigger = async () => {
    if (!projectId || !batchPlan || runningRef.current) return
    if (isOwner !== true) {
      setPhase('denied')
      setMessage(isOwner === false ? '僅專案所有者可觸發輸出層；未執行任何工作。' : '無法確認專案所有權（fail-closed）；未執行任何工作。')
      return
    }
    stopRef.current = false
    runningRef.current = true
    setPhase('triggering')
    setMessage(null)
    setSubtitles(null)
    const options: OutputLayerOptions = { subtitleMode, sidecarFormat }
    const outcome: OutputLayerOutcome = await runOutputLayer(
      {
        isOwner: () => isOwner,
        trigger: () => triggerOutputLayer(projectId, batchPlan.batchJobId, options),
        status: () => fetchOutputLayerStatus(projectId, batchPlan.batchJobId),
        shouldStop: () => stopRef.current,
        onPhase: setPhase,
      },
      batchPlan.batchJobId,
      options,
    )
    runningRef.current = false
    if (outcome.phase === 'completed') {
      setSubtitles(outcome.subtitles ?? null)
      setMessage(`輸出層完成：${outcome.handoffFile ?? 'cutpilot_handoff.json'} 已就緒（${outcome.shotCount} 鏡；母帶 master.mp4）。`)
    } else if (outcome.phase === 'failed') {
      setMessage(`輸出層失败：[${outcome.code}] ${outcome.message}`)
    } else if (outcome.phase === 'cancelled') {
      setMessage('已停止輪詢；後端工作可能仍在進行（未視為完成）。')
    } else if (outcome.phase === 'timeout') {
      setMessage('輪詢逾時：後端工作未回報終態，未視為完成。')
    } else if (outcome.phase === 'unverified') {
      setMessage(`產物未就緒或不適用（[${outcome.code}]），未執行任何工作（NOT VERIFIED）。`)
    }
  }

  const onCancel = () => {
    stopRef.current = true
    setPhase('cancelled')
  }

  if (!batchPlan) {
    return (
      <section className="dc-card" aria-label="輸出層">
        <h3>輸出層（無字幕交付）</h3>
        <p className="dc-hint">建立批量計畫後，顯示輸出層入口；觸發後才串接母帶並產生 cutpilot_handoff.json。</p>
      </section>
    )
  }
  const polling = phase === 'triggering' || phase === 'polling'
  return (
    <section className="dc-card" aria-label="輸出層">
      <h3>輸出層（批次 {batchPlan.batchJobId.slice(0, 8)} · {batchPlan.status}）</h3>
      <p className="dc-hint">
        {isOwner === true ? '已確認為專案所有者。' : isOwner === false ? '你不是專案所有者，無法觸發輸出層。' : '正在確認專案所有權…'}
        {' '}僅 clean-feed（無字幕）計畫適用； burned 計畫請走燒錄路徑。
      </p>
      <div className="dc-actions">
        <button
          type="button"
          className="pf-btn pf-btn-lime"
          disabled={polling || isOwner !== true}
          onClick={() => void onTrigger()}
        >
          {phase === 'triggering' ? '觸發中…' : phase === 'polling' ? '輸出層工作中…' : '觸發輸出層（concat＋handoff）'}
        </button>
        {polling && (
          <button type="button" className="pf-btn pf-btn-ghost" onClick={onCancel}>
            停止輪詢
          </button>
        )}
      </div>
      <div className="dc-field-row">
        <label>
          字幕模式{' '}
          <select
            value={subtitleMode}
            disabled={polling}
            onChange={(event) => setSubtitleMode(event.target.value as SubtitleMode)}
          >
            <option value="none">無字幕（純淨母帶）</option>
            <option value="sidecar">外掛字幕檔（sidecar）</option>
            <option value="burn">硬燒（輸出層不可用）</option>
            <option value="both">硬燒＋外掛（輸出層不可用）</option>
          </select>
        </label>
        <label>
          外掛格式{' '}
          <select
            value={sidecarFormat}
            disabled={polling || subtitleMode !== 'sidecar'}
            onChange={(event) => setSidecarFormat(event.target.value as SidecarFormat)}
          >
            <option value="srt">SRT</option>
            <option value="vtt">VTT</option>
            <option value="both">SRT＋VTT</option>
          </select>
        </label>
      </div>
      <p className="dc-hint">
        外掛字幕取自各鏡 cues 檔（filmprint.cues/v1）；缺字幕軌或內容缺陷時不起工作（NOT VERIFIED）。
      </p>
      {message && <p role="status">{message}</p>}
      {subtitles && (
        <p role="status">
          字幕：{subtitles.mode}；{subtitles.files.length === 0
            ? '無字幕產物'
            : subtitles.files.map((file) => `${file.name}（${file.cue_count} 句）`).join('、')}
          {subtitles.shots_without_cues > 0 ? `；${subtitles.shots_without_cues} 鏡無字幕軌` : ''}
        </p>
      )}
      {phase === 'polling' && <p role="status">輪詢中（output-layer status）…</p>}
    </section>
  )
}