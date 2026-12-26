import { useEffect, useRef, useState } from 'react'
import {
  fetchShotHistory,
  readShotViaCommand,
  type ShotHistoryView,
} from '../../api/directorHistory'
import { projectSharingApi } from '../printfilm-studio/projectSharing'
import {
  runDirectorHistory,
  type DirectorHistoryOutcome,
  type DirectorHistoryPhase,
} from './directorHistory'

type Props = {
  projectId: number | null
}

function entryText(entry: Record<string, unknown>): string {
  const kind = typeof entry.kind === 'string' ? entry.kind : 'change'
  const revision = typeof entry.revision === 'number' ? `r${entry.revision}` : ''
  const actor = typeof entry.actor === 'string' && entry.actor ? entry.actor : 'unknown'
  const at = typeof entry.at === 'string' || typeof entry.at === 'number' ? String(entry.at) : ''
  return [kind, revision, actor, at].filter(Boolean).join(' · ')
}

/**
 * Step 3 director_core 歷史/稽核面板（G4）：shot revision history＋shot.read 現況查詢。
 * 只有專案所有者可查詢（非擁有者 denied、零 API 呼叫）；後端 IDOR 防護下「不存在」與
 * 「被拒」同 404 body——面板如實顯示失敗碼，不洩漏存在性、不假裝。store 預設記憶體：
 * 無記錄時 history 為空，面板如實顯示空態（NOT VERIFIED 語意，不假装有歷史）。
 * 唯讀面板：不新增任何寫入端點（shot.read 為既有讀指令）。
 */
export default function DirectorHistoryPanel({ projectId }: Props) {
  const [shotId, setShotId] = useState('')
  const [phase, setPhase] = useState<DirectorHistoryPhase>('idle')
  const [view, setView] = useState<ShotHistoryView | null>(null)
  const [currentShot, setCurrentShot] = useState<Record<string, unknown> | null>(null)
  const [currentShotFailed, setCurrentShotFailed] = useState<string | null>(null)
  const [message, setMessage] = useState<string | null>(null)
  const [isOwner, setIsOwner] = useState<boolean | null>(null)
  const stopRef = useRef(false)
  const runningRef = useRef(false)

  useEffect(() => {
    setIsOwner(null)
    setView(null)
    setCurrentShot(null)
    setCurrentShotFailed(null)
    setMessage(null)
    setPhase('idle')
    if (!projectId) return
    let active = true
    projectSharingApi
      .info(projectId)
      .then((info) => { if (active) setIsOwner(info.is_owner === true) })
      .catch(() => { if (active) setIsOwner(null) })
    return () => { active = false }
  }, [projectId])

  const onQuery = async () => {
    if (!projectId || runningRef.current) return
    if (isOwner !== true) {
      setPhase('denied')
      setMessage(isOwner === false ? '僅專案所有者可查詢 director_core 歷史；未執行任何查詢。' : '無法確認專案所有權（fail-closed）；未執行任何查詢。')
      return
    }
    stopRef.current = false
    runningRef.current = true
    setMessage(null)
    const outcome: DirectorHistoryOutcome = await runDirectorHistory(
      {
        isOwner: () => isOwner,
        history: (id) => fetchShotHistory(id),
        readCurrent: async (id) => {
          const result = await readShotViaCommand(id)
          return (result.result ?? {}) as Record<string, unknown>
        },
        shouldStop: () => stopRef.current,
        onPhase: setPhase,
      },
      shotId,
    )
    runningRef.current = false
    if (outcome.phase === 'loaded') {
      setView(outcome.history)
      setCurrentShot(outcome.currentShot)
      setCurrentShotFailed(outcome.currentShotFailed)
      const count = outcome.history.history?.length ?? 0
      setMessage(count === 0
        ? '查詢完成：尚無歷史記錄（store 預設記憶體；經 shot 指令建立/更新後才有記錄）。'
        : `查詢完成：${count} 筆歷史記錄。`)
    } else if (outcome.phase === 'failed') {
      setMessage(`歷史查詢失敗：[${outcome.code}] ${outcome.message}`)
    } else if (outcome.phase === 'cancelled') {
      setMessage('已停止查詢。')
    }
  }

  const busy = phase === 'loading'
  const entries = view?.history ?? []
  return (
    <section className="dc-card" aria-label="director_core 歷史稽核">
      <h3>director_core 歷史／稽核</h3>
      <p className="dc-hint">
        {isOwner === true ? '已確認為專案所有者。' : isOwner === false ? '你不是專案所有者，無法查詢歷史。' : '正在確認專案所有權…'}
        {' '}唯讀查詢（history＋shot.read 讀指令）；「不存在」與「無權限」後端回相同 404，不洩漏存在性。
      </p>
      <div className="dc-actions">
        <input
          type="text"
          value={shotId}
          placeholder="shot id（director_core store 內）"
          aria-label="shot id"
          onChange={(event) => setShotId(event.target.value)}
          disabled={busy}
        />
        <button type="button" className="pf-btn pf-btn-lime" disabled={busy || isOwner !== true} onClick={() => void onQuery()}>
          {busy ? '查詢中…' : '查詢歷史'}
        </button>
        {busy && (
          <button type="button" className="pf-btn pf-btn-ghost" onClick={() => { stopRef.current = true; setPhase('cancelled') }}>
            停止
          </button>
        )}
      </div>
      {currentShot && (
        <p className="dc-hint" role="status">
          目前狀態：revision {String(currentShot.revision ?? '未知')}・project {String(currentShot.project_id ?? '未知')}
        </p>
      )}
      {currentShotFailed && !currentShot && (
        <p className="dc-hint" role="status">目前狀態無法取得（[{currentShotFailed}]）；歷史記錄仍如实显示。</p>
      )}
      {view && entries.length > 0 && (
        <ol className="dc-history-list" aria-label="revision 歷史">
          {entries.map((entry, index) => (
            <li key={index} data-testid="history-entry">{entryText(entry)}</li>
          ))}
        </ol>
      )}
      {message && <p role="status">{message}</p>}
    </section>
  )
}