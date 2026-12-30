import { useState } from 'react'
import { Sparkles } from 'lucide-react'

type Props = { busy: boolean; canRun: boolean; note: { text: string; error: boolean } | null; onGenerate: (shotCount: number) => void }

/** V7 唯一主鈕：用本地文字模型（Strata／LM Studio／任何 OpenAI 相容）把上方構想／腳本自動拆鏡。 */
export default function StrataGenerate({ busy, canRun, note, onGenerate }: Props) {
  const [count, setCount] = useState(5)
  return (
    <div className="dc-strata" data-testid="auto-shot-row">
      <label className="dc-strata-count">鏡數 <input type="number" min={1} max={20} value={count} aria-label="鏡數" onChange={(e) => setCount(Math.min(20, Math.max(1, Math.round(Number(e.target.value) || 5))))} /></label>
      <button type="button" className="pf-btn pf-btn-lime dc-auto-shot" data-testid="auto-shot" disabled={busy || !canRun} onClick={() => onGenerate(count)}>
        <Sparkles size={16} aria-hidden /> {busy ? '拆鏡中…' : '自動拆鏡'}
      </button>
      {note && <p className={note.error ? 'dc-note is-error' : 'dc-note'} role="status" data-testid="auto-shot-note">{note.text}</p>}
    </div>
  )
}
