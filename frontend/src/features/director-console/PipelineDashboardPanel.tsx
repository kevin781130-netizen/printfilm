import { useEffect, useRef, useState } from 'react'
import { fetchPipelineStatus, type PipelineStatusView } from '../../api/pipelineStatus'
import { projectSharingApi } from '../printfilm-studio/projectSharing'
import {
  mapPipelineStages,
  runPipelineDashboard,
  type PipelineDashboardOutcome,
  type PipelineDashboardPhase,
} from './pipelineDashboard'

type Props = {
  projectId: number | null
}

const STAGE_LABELS: Record<string, string> = {
  pacing: '節奏', motion: '動態', tts: '語音', upscale: '超分',
  rife: '補幀', post: '後期', qc: 'QC', deliver: '交付',
}

const STATE_TEXT: Record<string, string> = {
  complete: '完成', pending: '未完成', unverified: '未驗證',
}

/**
 * Step 3 管線儀表（G3）：H3 交付管線 8 段狀態可視（pacing→motion→tts→upscale→rife→post→qc→deliver）。
 * 只有專案所有者可查詢（非擁有者 denied、零 API 呼叫）；報告僅成功交付才有——
 * 無報告時各段如實顯示「未驗證」（NOT VERIFIED），不假裝；watch 模式輪詢至報告出現
 * 或逾時（不假裝完成）。後端 `GET /api/projects/{id}/pipeline/status` 為最終裁決。
 */
export default function PipelineDashboardPanel({ projectId }: Props) {
  const [phase, setPhase] = useState<PipelineDashboardPhase>('idle')
  const [view, setView] = useState<PipelineStatusView | null>(null)
  const [message, setMessage] = useState<string | null>(null)
  const [isOwner, setIsOwner] = useState<boolean | null>(null)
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

  const run = async (watch: boolean) => {
    if (!projectId || runningRef.current) return
    if (isOwner !== true) {
      setPhase('denied')
      setMessage(isOwner === false ? '僅專案所有者可查詢管線狀態；未執行任何查詢。' : '無法確認專案所有權（fail-closed）；未執行任何查詢。')
      return
    }
    stopRef.current = false
    runningRef.current = true
    setMessage(null)
    const outcome: PipelineDashboardOutcome = await runPipelineDashboard(
      {
        isOwner: () => isOwner,
        status: () => fetchPipelineStatus(projectId),
        watch,
        shouldStop: () => stopRef.current,
        onPhase: setPhase,
      },
    )
    runningRef.current = false
    if (outcome.phase === 'loaded') {
      setView(outcome.view)
      if (outcome.view.status === 'no_report') {
        setMessage('尚無記錄報告——各段未驗證（NOT VERIFIED）；報告僅在成功交付後由整合方記錄。')
      } else {
        setMessage(`已載入最近交付報告（${outcome.view.report?.recorded_at ?? '時間未知'}）。`)
      }
    } else if (outcome.phase === 'failed') {
      setMessage(`管線狀態查詢失败：[${outcome.code}] ${outcome.message}`)
    } else if (outcome.phase === 'timeout') {
      setMessage('輪詢逾時：仍無交付報告，未視為完成。')
    } else if (outcome.phase === 'cancelled') {
      setMessage('已停止輪詢。')
    }
  }

  const busy = phase === 'loading'
  const stages = mapPipelineStages(view)
  const report = view?.status === 'reported' ? view.report : null
  return (
    <section className="dc-card" aria-label="管線儀表">
      <h3>管線儀表（H3 交付 8 段）</h3>
      <p className="dc-hint">
        {isOwner === true ? '已確認為專案所有者。' : isOwner === false ? '你不是專案所有者，無法查詢管線狀態。' : '正在確認專案所有權…'}
        {' '}報告僅成功交付才有；無報告時如實顯示未驗證，不假裝。
      </p>
      <ol className="dc-pipeline-stages" aria-label="管線段狀態">
        {stages.map((item) => (
          <li
            key={item.stage}
            data-stage={item.stage}
            data-state={item.state}
            className={`dc-pipeline-stage is-${item.state}`}
          >
            <strong>{STAGE_LABELS[item.stage] ?? item.stage}</strong>
            <span>{STATE_TEXT[item.state]}</span>
            {item.note && <em>{item.note}</em>}
          </li>
        ))}
      </ol>
      {report && (
        <p className="dc-hint" role="status">
          報告：QC {String(report.qc?.status ?? '未知')}・ok={String(report.ok ?? '未知')}・
          字幕{report.burn_subtitles === false ? '未燒錄（clean feed）' : '燒錄'}・
          產物 {report.dst ?? '未知'}
        </p>
      )}
      <div className="dc-actions">
        <button type="button" className="pf-btn pf-btn-lime" disabled={busy || isOwner !== true} onClick={() => void run(false)}>
          {busy ? '查詢中…' : '重新整理狀態'}
        </button>
        <button type="button" className="pf-btn pf-btn-outline" disabled={busy || isOwner !== true} onClick={() => void run(true)}>
          追蹤交付（輪詢至報告）
        </button>
        {busy && (
          <button type="button" className="pf-btn pf-btn-ghost" onClick={() => { stopRef.current = true; setPhase('cancelled') }}>
            停止
          </button>
        )}
      </div>
      {message && <p role="status">{message}</p>}
    </section>
  )
}