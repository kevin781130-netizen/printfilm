import { useRef, useState } from 'react'
import { triggerLipsync } from '../../api/lipsync'
import { projectSharingApi } from '../printfilm-studio/projectSharing'
import { runLipsyncTrigger, type LipsyncPanelOutcome } from './lipsyncTrigger'
import { useEffect } from 'react'

type Props = {
  projectId: number | null
}

/** 面板相位：状态机 outcome 相位＋UI 自身的 idle／sending。 */
type PanelPhase = LipsyncPanelOutcome['phase'] | 'idle' | 'sending'

/**
 * S-x3 Lipsync 觸發面（W4）：選 shot＋對白／音軌来源 → 送局部對嘴契約面 → 狀態回報。
 * 只有專案所有者可觸發（非擁有者 denied、零 API 呼叫）；缺對白／音軌来源或 shot 無成片
 * 一律 fail-closed 明確報錯；lipsync runner 未接線時後端誠實回 NOT AVAILABLE（不假成功）。
 * 本面板為契約／觸發面：不啟動 GPU，實際推論走既有服務入口（runner 接線屬后续）。
 */
export default function LipsyncPanel({ projectId }: Props) {
  const [shotId, setShotId] = useState('')
  const [speakerId, setSpeakerId] = useState('')
  const [text, setText] = useState('')
  const [startMs, setStartMs] = useState('0')
  const [endMs, setEndMs] = useState('2000')
  const [audioTrackId, setAudioTrackId] = useState('')
  const [phase, setPhase] = useState<PanelPhase>('idle')
  const [message, setMessage] = useState<string | null>(null)
  const [isOwner, setIsOwner] = useState<boolean | null>(null)
  const runningRef = useRef(false)

  useEffect(() => {
    setIsOwner(null)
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

  const onTrigger = async () => {
    if (!projectId || runningRef.current) return
    if (isOwner !== true) {
      setPhase('denied')
      setMessage(isOwner === false ? '僅專案所有者可觸發 Lipsync；未執行任何請求。' : '無法確認專案所有權（fail-closed）；未執行任何請求。')
      return
    }
    runningRef.current = true
    setMessage(null)
    const outcome = await runLipsyncTrigger(
      {
        isOwner: () => isOwner,
        trigger: (input) => triggerLipsync(projectId, input.shotId, {
          dialogues: [{ speaker_id: input.speakerId, text: input.text, start_ms: input.startMs, end_ms: input.endMs }],
          audio_track_id: input.audioTrackId,
        }),
      },
      {
        shotId,
        speakerId,
        text,
        startMs: Number(startMs),
        endMs: Number(endMs),
        audioTrackId,
      },
    )
    setPhase(outcome.phase)
    if (outcome.phase === 'denied') {
      setMessage(outcome.reason === 'NOT_OWNER' ? '僅專案所有者可觸發 Lipsync；未執行任何請求。' : '無法確認專案所有權（fail-closed）；未執行任何請求。')
    } else if (outcome.phase === 'rejected') {
      setMessage(`請求被拒：[${outcome.code}] ${outcome.message}`)
    } else if (outcome.phase === 'not_available') {
      setMessage(`Lipsync 服務 NOT AVAILABLE（[${outcome.reason}]）；未進行任何處理。runner 接線前属誠實狀態。`)
    } else if (outcome.phase === 'processed') {
      setMessage(`處理完成：${outcome.outputs.length} 個產物。`)
    } else if (outcome.phase === 'failed') {
      setMessage(`Lipsync 請求失敗：[${outcome.code}] ${outcome.message}`)
    }
    runningRef.current = false
  }

  const busy = phase === 'sending'
  return (
    <section className="dc-card" aria-label="Lipsync 觸發面">
      <h3>Lipsync 局部對嘴觸發</h3>
      <p className="dc-hint">
        {isOwner === true ? '已確認為專案所有者。' : isOwner === false ? '你不是專案所有者，無法觸發 Lipsync。' : '正在確認專案所有權…'}
        {' '}契約／觸發面（不啟動 GPU）：shot 須有成片；缺對白／音軌来源一律拒絕；lipsync runner 未接線時誠實顯示 NOT AVAILABLE。
      </p>
      <div className="dc-actions">
        <input type="text" value={shotId} placeholder="shot id" aria-label="shot id"
          onChange={(event) => setShotId(event.target.value)} disabled={busy} />
        <input type="text" value={speakerId} placeholder="speaker id（角色）" aria-label="speaker id"
          onChange={(event) => setSpeakerId(event.target.value)} disabled={busy} />
        <input type="text" value={text} placeholder="對白文字" aria-label="對白文字"
          onChange={(event) => setText(event.target.value)} disabled={busy} />
        <input type="text" value={startMs} placeholder="start ms" aria-label="對白起點毫秒"
          onChange={(event) => setStartMs(event.target.value)} disabled={busy} />
        <input type="text" value={endMs} placeholder="end ms" aria-label="對白訖點毫秒"
          onChange={(event) => setEndMs(event.target.value)} disabled={busy} />
        <input type="text" value={audioTrackId} placeholder="音軌来源（audio track id）" aria-label="音軌来源"
          onChange={(event) => setAudioTrackId(event.target.value)} disabled={busy} />
        <button type="button" className="pf-btn pf-btn-lime" disabled={busy || isOwner !== true} onClick={() => void onTrigger()}>
          {busy ? '觸發中…' : '觸發 Lipsync'}
        </button>
      </div>
      {message && <p role="status">{message}</p>}
    </section>
  )
}