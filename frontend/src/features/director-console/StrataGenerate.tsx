import { useState } from 'react'
import { Sparkles } from 'lucide-react'

type Props = { busy: boolean; note: { text: string; error: boolean } | null; onGenerate: (idea: string, shotCount: number) => void }

/** 開拍前置的一行生稿：一句劇情構想 → Strata 生成並拆鏡（畫面腳本＋台詞＋鏡位）。 */
export default function StrataGenerate({ busy, note, onGenerate }: Props) {
  const [idea, setIdea] = useState('')
  const [count, setCount] = useState(5)
  return (
    <div className="dc-strata" data-testid="strata-gen">
      <input data-testid="strata-idea" aria-label="劇情構想" placeholder="輸入一句劇情構想，例如：雨夜便利店，店員與熟客的重逢" value={idea} onChange={(e) => setIdea(e.target.value)} />
      <label className="dc-strata-count">鏡數 <input type="number" min={1} max={20} value={count} aria-label="鏡數" onChange={(e) => setCount(Math.min(20, Math.max(1, Math.round(Number(e.target.value) || 5))))} /></label>
      <button type="button" className="pf-btn pf-btn-lime" data-testid="strata-generate" disabled={busy || !idea.trim()} onClick={() => onGenerate(idea.trim(), count)}>
        <Sparkles size={15} aria-hidden /> {busy ? '生成中…' : '用 Strata 生成並拆鏡'}
      </button>
      {note && <p className={note.error ? 'dc-note is-error' : 'dc-note'} role="status" data-testid="strata-note">{note.text}</p>}
    </div>
  )
}
