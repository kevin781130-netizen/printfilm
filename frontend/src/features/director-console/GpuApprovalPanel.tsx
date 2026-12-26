import { useEffect, useRef, useState } from 'react'
import { productionApi } from '../printfilm-studio/production/productionClient'
import { projectSharingApi } from '../printfilm-studio/projectSharing'
import type { BatchPlanSummary } from '../../lib/shotBlocking'
import { classifyTaskStatus, runGpuLoop, type GpuLoopPhase, type GpuLoopOutcome } from './gpuLoop'

type Props = {
  projectId: number | null
  batchPlan: BatchPlanSummary | null
  videoModelId: string | null
}

/**
 * Step 3 GPU 核准閉環：批次計畫已落盤（queued_awaiting_gpu_approval）後，
 * 只有專案所有者可核准；核准才會逐鏡派發並輪詢 get_task_status。
 * 非擁有者／所有權未知：顯示拒絕，不呼叫任何派發 API（後端 403 仍為最終裁決）。
 * 無 previs 綁定的鏡頭不派發，顯示 UNVERIFIED（不假裝成功）。
 */
export default function GpuApprovalPanel({ projectId, batchPlan, videoModelId }: Props) {
  const [phase, setPhase] = useState<GpuLoopPhase>('idle')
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

  useEffect(() => {
    setPhase(batchPlan ? 'awaiting_approval' : 'idle')
    setMessage(null)
  }, [batchPlan])

  const onApprove = async () => {
    if (!projectId || !batchPlan || runningRef.current) return
    if (isOwner !== true) {
      setPhase('denied')
      setMessage(isOwner === false ? '僅專案所有者可核准 GPU 派發；未執行任何派發。' : '無法確認專案所有權（fail-closed）；未執行任何派發。')
      return
    }
    if (!videoModelId) {
      setPhase('unverified')
      setMessage('尚未選定影片模型；未執行任何派發（NOT VERIFIED）。')
      return
    }
    stopRef.current = false
    runningRef.current = true
    setPhase('dispatching')
    setMessage(null)
    const outcome: GpuLoopOutcome = await runGpuLoop(
      {
        isOwner: () => isOwner,
        fetchView: () => productionApi.view(projectId),
        dispatch: (shotId, params) => productionApi.dispatch(projectId, shotId, params),
        task: (shotId) => productionApi.task(projectId, shotId),
        cancel: (shotId, taskId) => productionApi.cancel(projectId, shotId, taskId),
        shouldStop: () => stopRef.current,
        onPhase: setPhase,
      },
      videoModelId,
    )
    runningRef.current = false
    // S-x4 W5：聚合回報——逐鏡成／敗＋穩定碼如實顯示（部分失敗不吞成全成功）。
    const failedDetail = (entries: { shot_id: string; code?: string }[]) =>
      entries.map((entry) => `${entry.shot_id} [${entry.code ?? 'UNKNOWN'}]`).join('、')
    if (outcome.phase === 'completed') {
      setMessage(`GPU 派發完成：${outcome.dispatched.join('、')} 已回報完成（後端任務狀態為準）。`)
    } else if (outcome.phase === 'partial') {
      const okCount = outcome.results.filter((entry) => entry.ok).length
      const failed = outcome.results.filter((entry) => !entry.ok)
      setMessage(`GPU 派發部分成功：${okCount}/${outcome.results.length} 成功；失敗：${failedDetail(failed)}。`)
    } else if (outcome.phase === 'failed') {
      const failed = outcome.results.filter((entry) => !entry.ok)
      setMessage(`GPU 派發失敗：${outcome.error}${failed.length ? `；失敗：${failedDetail(failed)}` : ''}`)
    } else if (outcome.phase === 'cancelled') {
      setMessage('已取消：已請求取消進行中的任務，等待上游確認終止。')
    } else if (outcome.phase === 'unverified') {
      setMessage('未取得可派發的 previs 綁定（鏡頭缺 Previs／已過期／分鏡修訂不符），未派發任何任務（NOT VERIFIED）。')
    }
  }

  const onCancel = () => {
    stopRef.current = true
    setPhase('cancelled')
  }

  if (!batchPlan) {
    return (
      <section className="dc-card" aria-label="GPU 核准">
        <h3>GPU 核准</h3>
        <p className="dc-hint">建立批量計畫後，顯示 GPU 核准入口；計畫僅落盤，不會自動啟動 GPU。</p>
      </section>
    )
  }
  const polling = phase === 'dispatching' || phase === 'polling'
  return (
    <section className="dc-card" aria-label="GPU 核准">
      <h3>GPU 核准（批次 {batchPlan.batchJobId.slice(0, 8)} · {batchPlan.status}）</h3>
      <p className="dc-hint">
        {isOwner === true ? '已確認為專案所有者。' : isOwner === false ? '你不是專案所有者，無法核准派發。' : '正在確認專案所有權…'}
        {' '}核准後才會逐鏡派發並輪詢任務狀態；不核准即維持 queued_awaiting_gpu_approval。
      </p>
      <div className="dc-actions">
        <button
          type="button"
          className="pf-btn pf-btn-lime"
          disabled={polling || isOwner !== true}
          onClick={() => void onApprove()}
        >
          {polling ? '派發中…' : '核准並派發 GPU'}
        </button>
        {polling && (
          <button type="button" className="pf-btn pf-btn-ghost" onClick={onCancel}>
            取消派發
          </button>
        )}
      </div>
      {message && <p role="status">{message}</p>}
      {phase === 'polling' && <p role="status">輪詢中（get_task_status）…</p>}
    </section>
  )
}

export { classifyTaskStatus }
