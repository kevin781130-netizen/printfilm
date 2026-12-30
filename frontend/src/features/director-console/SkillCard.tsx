import { useEffect, useRef, useState } from 'react'
import { FileText, RotateCcw, Upload } from 'lucide-react'
import { fetchDirectorSkill, selectDirectorSkill, uploadDirectorSkill } from '../../api/directorWorkflow'
import { DEFAULT_SKILL_NAME, defaultSkillState, isValidSkillFile, parseSkillState, skillLabel, type SkillState } from '../../lib/directorSkill'

/** 模型自選設定頁的「導演寫稿 SKILL（.md 可替換）」卡：看目前生效的 .md、切換、上傳替換、還原預設、預覽內容。 */
export default function SkillCard() {
  const [skill, setSkill] = useState<SkillState>(defaultSkillState())
  const [offline, setOffline] = useState(false)
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState<{ text: string; error: boolean } | null>(null)
  const fileRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    let cancelled = false
    fetchDirectorSkill()
      .then((raw) => { if (!cancelled) { setSkill(parseSkillState(raw)); setOffline(false) } })
      .catch(() => { if (!cancelled) { setSkill(defaultSkillState()); setOffline(true) } })
    return () => { cancelled = true }
  }, [])

  const run = async (job: () => Promise<unknown>, okText: string) => {
    setBusy(true); setNote(null)
    try {
      await job()
      setSkill(parseSkillState(await fetchDirectorSkill()))
      setOffline(false)
      setNote({ text: okText, error: false })
    } catch {
      setNote({ text: offline ? '後端還沒提供 SKILL 功能（需重啟新版後端），目前只能使用內建預設。' : '操作失敗，已保留原本生效的 SKILL。', error: true })
    } finally { setBusy(false) }
  }
  const onFile = (file: File | undefined) => {
    if (!file) return
    const check = isValidSkillFile(file)
    if (!check.ok) { setNote({ text: check.reason ?? '檔案不合格', error: true }); return }
    void run(() => uploadDirectorSkill(file), `已上傳並改用 ${file.name}`)
    if (fileRef.current) fileRef.current.value = ''
  }

  return (
    <article className="dc-model-card dc-skill-card" data-testid="skill-card">
      <h2><FileText size={18} aria-hidden /> 導演寫稿 SKILL（.md 可替換）</h2>
      <p className="dc-skill-active" data-testid="skill-active">目前生效：<strong>{skillLabel(skill)}</strong></p>
      {offline && <p className="dc-hint" data-testid="skill-offline">後端尚未提供 SKILL 端點，先顯示內建預設；重啟新版後端後即可切換與上傳。</p>}
      <label className="dc-field">切換已存 SKILL
        <select value={skill.active} disabled={busy} data-testid="skill-select" onChange={(e) => void run(() => selectDirectorSkill(e.target.value), `已改用 ${e.target.value}`)}>
          {skill.available.map((n) => <option key={n} value={n}>{n === DEFAULT_SKILL_NAME ? `${n}（內建預設）` : n}</option>)}
        </select>
      </label>
      <div className="dc-actions">
        <label className="pf-btn pf-btn-ghost dc-skill-upload"><Upload size={14} aria-hidden /> 上傳新 .md 替換
          <input ref={fileRef} type="file" accept=".md" hidden data-testid="skill-upload" disabled={busy} onChange={(e) => onFile(e.target.files?.[0])} />
        </label>
        <button type="button" className="pf-btn pf-btn-ghost" disabled={busy || skill.active === DEFAULT_SKILL_NAME} data-testid="skill-reset" onClick={() => void run(() => selectDirectorSkill(DEFAULT_SKILL_NAME), '已還原為內建 MiniMax-H3 SKILL')}>
          <RotateCcw size={14} aria-hidden /> 還原預設 MiniMax-H3 SKILL
        </button>
      </div>
      {note && <p className={note.error ? 'dc-note is-error' : 'dc-note'} role="status" data-testid="skill-note">{note.text}</p>}
      <details className="dc-skill-preview" data-testid="skill-preview">
        <summary>預覽 SKILL 內容（唯讀）</summary>
        <pre>{skill.content || '（後端未提供內容預覽）'}</pre>
      </details>
    </article>
  )
}
